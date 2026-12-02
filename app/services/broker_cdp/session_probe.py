# -*- coding: utf-8 -*-
"""CDP read-only session probe for broker daemons.

Inspects whether running CDP daemons (9333/9334) hold genuinely live
authenticated tabs without launching browsers, navigating, or triggering
logins/OTPs (Invariant 9 compliant).

Human-like 2-layer liveness verification:
1. Layer 1 (Passive DOM & JWT check — 0 extra network requests):
   Detects visible session-expired / duplicate-login modals, login forms,
   and expired/missing Liberator ``api-token`` JWT cookies.
2. Layer 2 (Lightweight in-tab read-only API ping — gated by Piggyback & TTL):
   Runs only when ``active_check=True`` (e.g. Watchdog) or ``force_api_check=True``
   (e.g. manual refresh) AND no real broker scrape succeeded within the last 3 min.
   - Fail-safe: only definitive auth rejections (HTTP 401/403, auth errorCode,
     expired JWT, or visible kick-out modal) mark ``SESSION_EXPIRED``.
     Transient 5xx / timeouts never cause schedule false-positives.
   - Stop-on-expired: once marked ``SESSION_EXPIRED``, API polling stops for a
     long backoff window (10 min) until re-login clears the cache or the token changes.
"""
from datetime import datetime, timezone
import asyncio
import base64
import hashlib
import inspect
import json
import logging
import os
import time
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from app.brokers.liberator.session_health import (
    expires_before_market_close,
    format_exp_hhmm_bkk,
    is_liberator_oms_auth_rejection,
    is_liberator_token_revoked,
    mark_liberator_token_revoked,
)
from app.core.config import settings
from app.services.broker_cdp.login_progress import (
    get_waf_cooldown_info,
    is_waf_cooldown_active,
)
from scripts.broker_cdp.brokers import LOGIN_MARKERS, is_authenticated_path
from scripts.broker_cdp.client import (
    BROKER_CDP_PORTS,
    cdp_url_for,
    connect_cdp,
    is_cdp_available,
    resolve_target_tab,
)

logger = logging.getLogger("broker_cdp_session_probe")

DEFAULT_PURPOSES = {
    "kss": "streaming",
    "krungsri": "streaming",
    "lib": "portfolio",
    "liberator": "portfolio",
}

PIGGYBACK_FRESH_SEC = 180.0
API_PING_CACHE_TTL_SEC = 45.0
EXPIRED_RECHECK_BACKOFF_SEC = 600.0
JWT_SAFETY_MARGIN_SEC = 30

SESSION_DROP_PHRASES = (
    "session has expired",
    "session expired",
    "your session is expired",
    "session timeout",
    "logged in from another",
    "another user logged in",
    "user is already logged in",
    "another device",
    "duplicate login",
    "multiple login",
    "concurrent login",
    "connection lost",
    "connection has been closed",
    "you have been logged out",
    "disconnected from server",
    "please login again",
    "please log in again",
    "please sign in again",
    "token expired",
    "unauthorized access",
    "unauthorized",
    "force logout",
    "เซสชันหมดอายุ",
    "หมดเวลาการเชื่อมต่อ",
    "หมดอายุการใช้งาน",
    "เข้าสู่ระบบซ้ำ",
    "ล็อกอินซ้ำ",
    "ล็อกอินซ้อน",
    "เข้าสู่ระบบจากอุปกรณ์อื่น",
    "เข้าสู่ระบบจากเครื่องอื่น",
    "มีการเข้าสู่ระบบซ้อน",
    "กรุณาเข้าสู่ระบบใหม่",
    "ถูกตัดการเชื่อมต่อ",
    "ขาดการเชื่อมต่อ",
    "ไม่สามารถเชื่อมต่อ",
    "ออกจากระบบแล้ว",
)

# Explicit auth recovery sources allowed to clear an active SESSION_EXPIRED marker
_EXPIRED_CLEAR_SOURCES = frozenset({"login", "live_api", "sso_heal"})

# Per-broker in-memory liveness cache (canonical key: "kss" | "lib")
_LIVENESS_CACHE: Dict[str, Dict[str, Any]] = {}


def _canon_broker(broker: str) -> str:
    b = (broker or "").strip().lower()
    if b in ("lib", "liberator"):
        return "lib"
    if b in ("kss", "krungsri", "trademan"):
        return "kss"
    return b


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def record_liveness_activity(
    broker: str,
    *,
    source: str = "piggyback",
    api_verified: bool = True,
) -> None:
    """Record an API-verified live broker interaction (portfolio/orders/quote/login).

    DOM-only scrapes (``api_verified=False``) are ignored so frozen SPA screens
    never mask a kicked-out session. Furthermore, once a session is marked
    ``expired=True``, background piggyback scrapes cannot clear the expired flag;
    only explicit auth recovery (``login``, ``sso_heal``, ``live_api``) can.
    """
    if not api_verified:
        return
    canon = _canon_broker(broker)
    if not canon:
        return
    now_m = time.monotonic()
    entry = _LIVENESS_CACHE.setdefault(canon, {})
    if entry.get("expired") and source not in _EXPIRED_CLEAR_SOURCES:
        return
    entry["last_activity_mono"] = now_m
    entry["last_verified_mono"] = now_m
    entry["last_verified_at"] = _now_iso()
    entry["verified_by"] = source
    entry["expired"] = False
    entry["drop_reason"] = None
    entry["expired_at_mono"] = 0.0


def mark_session_expired(
    broker: str,
    reason: str,
    *,
    token_hash: Optional[str] = None,
) -> None:
    """Mark broker session as expired in cache and stop API polling."""
    canon = _canon_broker(broker)
    if not canon:
        return
    now_m = time.monotonic()
    entry = _LIVENESS_CACHE.setdefault(canon, {})
    entry["expired"] = True
    entry["drop_reason"] = str(reason or "Session หมดอายุหรือถูกล็อกอินซ้ำจากอุปกรณ์อื่น")
    entry["expired_at_mono"] = now_m
    entry["last_api_ping_mono"] = now_m
    if token_hash is not None:
        entry["expired_token_hash"] = token_hash


def invalidate_liveness_cache(broker: Optional[str] = None) -> None:
    """Clear liveness cache for one broker or all brokers (e.g. on re-login or tests)."""
    if broker is None:
        _LIVENESS_CACHE.clear()
        return
    canon = _canon_broker(broker)
    _LIVENESS_CACHE.pop(canon, None)


def get_liveness_cache_snapshot(broker: str) -> Dict[str, Any]:
    """Read-only diagnostic snapshot of a broker's liveness cache."""
    canon = _canon_broker(broker)
    return dict(_LIVENESS_CACHE.get(canon) or {})


def _decode_jwt_exp(token: str) -> Optional[int]:
    if not token or token.count(".") < 2:
        return None
    try:
        payload_b64 = token.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        exp = claims.get("exp")
        if isinstance(exp, (int, float)):
            return int(exp)
    except Exception:
        return None
    return None


def _hash_token(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    return hashlib.sha256(token.encode("utf-8", errors="ignore")).hexdigest()[:16]


_PASSIVE_DOM_LIVENESS_JS = """(cfg) => {
  const clean = (s) => (s == null ? '' : String(s).replace(/\\s+/g, ' ').trim());
  const isVisible = (el) => {
    if (!el) return false;
    try {
      const style = window.getComputedStyle(el);
      if (!style || style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') === 0) {
        return false;
      }
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    } catch (_) {
      return false;
    }
  };

  const phrases = Array.isArray(cfg?.phrases) ? cfg.phrases : [];
  const broker = String(cfg?.broker || '');
  const purpose = String(cfg?.purpose || '');

  // 1. Scan visible modals/dialogs/overlays for session-expired or duplicate-login warnings
  const modalSelectors = [
    '[role="dialog"]',
    '[role="alertdialog"]',
    '[aria-modal="true"]',
    '.modal',
    '.ant-modal',
    '.MuiDialog-root',
    '.swal2-popup',
    '.popup',
    '.dialog',
    '.overlay',
    '[class*="modal" i]',
    '[class*="dialog" i]',
    '[class*="popup" i]',
    '[class*="alert" i]',
    '[class*="overlay" i]',
  ];
  let matchedPhrase = null;
  let modalExcerpt = '';
  let hasErrorModal = false;
  const errModalRe = /something went wrong|please try again|เกิดข้อผิดพลาด|กรุณาลองใหม่อีกครั้ง/i;
  const actionBtnRe = /^(ok|close|login|sign in|logout|log out|ตกลง|ปิด|เข้าสู่ระบบ|ออกจากระบบ)$/i;
  const seen = new Set();
  for (const sel of modalSelectors) {
    let nodes = [];
    try { nodes = document.querySelectorAll(sel); } catch (_) { nodes = []; }
    for (const el of nodes) {
      if (seen.has(el) || !isVisible(el)) continue;
      seen.add(el);
      const txt = clean(el.innerText || el.textContent || '');
      if (!txt || txt.length > 2500) continue;
      if (errModalRe.test(txt)) hasErrorModal = true;
      const low = txt.toLowerCase();
      for (const p of phrases) {
        if (low.includes(p)) {
          matchedPhrase = p;
          modalExcerpt = txt.slice(0, 160);
          break;
        }
      }
      if (matchedPhrase) break;
    }
    if (matchedPhrase) break;
  }

  // Streaming7 / custom React overlay divs lack role="dialog" or .modal classes
  if (!matchedPhrase && document.body) {
    try {
      const divs = document.querySelectorAll('div');
      for (const el of divs) {
        if (seen.has(el)) continue;
        const txt = clean(el.innerText || '');
        if (!txt || txt.length > 550) continue;
        const low = txt.toLowerCase();
        const maybeErr = errModalRe.test(txt);
        let phraseHit = null;
        for (const p of phrases) {
          if (low.includes(p)) {
            phraseHit = p;
            break;
          }
        }
        if (!phraseHit && !maybeErr) continue;
        if (!isVisible(el)) continue;
        const btns = el.querySelectorAll('button, a, [role="button"], input[type="button"], div.cursor-pointer, span.cursor-pointer');
        let hasDialogBtn = false;
        for (const b of btns) {
          if (actionBtnRe.test(clean(b.innerText || b.value || ''))) {
            hasDialogBtn = true;
            break;
          }
        }
        if (!hasDialogBtn) continue;
        if (maybeErr) hasErrorModal = true;
        if (phraseHit) {
          matchedPhrase = phraseHit;
          modalExcerpt = txt.slice(0, 160);
          break;
        }
      }
    } catch (_) {}
  }

  // Fallback for full-page session-expired splash pages (short body text or SBL portal)
  if (!matchedPhrase && document.body) {
    const bodyTxt = clean(document.body.innerText || '');
    const maxBodyLen = (broker === 'kss' && purpose === 'sbl') ? 4000 : 1200;
    if (bodyTxt && bodyTxt.length <= maxBodyLen) {
      const low = bodyTxt.toLowerCase();
      for (const p of phrases) {
        if (low.includes(p)) {
          matchedPhrase = p;
          modalExcerpt = bodyTxt.slice(0, 160);
          break;
        }
      }
    }
  }

  // 2. Check visible password input (indicates redirected/embedded login form)
  let hasLoginForm = false;
  try {
    for (const inp of document.querySelectorAll('input[type="password"]')) {
      if (isVisible(inp)) {
        const nameHint = `${inp.name || ''} ${inp.id || ''} ${inp.placeholder || ''}`.toLowerCase();
        // Exclude trading PIN inputs inside an authenticated Streaming/WebTrade order ticket
        if (!nameHint.includes('pin')) {
          hasLoginForm = true;
          break;
        }
      }
    }
  } catch (_) {}

  // 3. Liberator api-token cookie presence (decoded in Python)
  let apiToken = null;
  if (broker === 'lib') {
    try {
      const m = (document.cookie || '').match(/(?:^|;\\s*)api-token=([^;]+)/);
      apiToken = m ? decodeURIComponent(m[1]) : null;
    } catch (_) {}
  }

  // 4. KSS Streaming account header hint
  let kssAccountNo = null;
  if (broker === 'kss' && purpose === 'streaming') {
    try {
      const m = (document.body?.innerText || '').match(/\\b(\\d{7})\\b/);
      if (m) kssAccountNo = m[1];
    } catch (_) {}
  }

  return {
    ok: true,
    matched_phrase: matchedPhrase,
    modal_excerpt: modalExcerpt,
    has_error_modal: hasErrorModal,
    has_login_form: hasLoginForm,
    api_token: apiToken,
    kss_account_no: kssAccountNo,
  };
}"""


_KSS_API_PING_JS = """async (acctNo) => {
  const cleanAcct = String(acctNo || '').trim();
  if (!cleanAcct) return { ok: false, status: 0, error: 'NO_ACCOUNT_NO' };
  const url = `https://apigw.settrade.com/api/dgw/v3/029/accounts/${encodeURIComponent(cleanAcct)}`;
  const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
  const timer = ctrl ? setTimeout(() => ctrl.abort(), 3000) : null;
  try {
    const resp = await fetch(url, {
      method: 'GET',
      credentials: 'include',
      signal: ctrl ? ctrl.signal : undefined,
    });
    const status = Number(resp.status || 0);
    let code = null;
    let msg = '';
    let authInvalid = false;
    const respUrl = String(resp.url || '').toLowerCase();
    if (resp.redirected && (respUrl.includes('login') || respUrl.includes('unauth'))) {
      authInvalid = true;
      msg = 'Redirected to login';
    } else if (status === 401 || status === 403) {
      authInvalid = true;
      try {
        const body = await resp.text();
        msg = String(body || '').slice(0, 140);
      } catch (_) {}
    } else if (status === 200) {
      try {
        const ct = String(resp.headers.get('content-type') || '').toLowerCase();
        const rawTxt = await resp.text();
        if (ct && !ct.includes('json') && rawTxt.trim().startsWith('<')) {
          authInvalid = true;
          msg = 'Non-JSON HTML response on Settrade DGW';
        } else {
          const data = JSON.parse(rawTxt);
          if (data && typeof data === 'object') {
            code = data.errorCode ?? data.code ?? null;
            msg = String(data.message || data.error || '').slice(0, 140);
            const hasAcct = Boolean(data.accountNo || data.brokerId);
            if (!hasAcct && code != null && code !== 0 && code !== '0') {
              authInvalid = true;
            }
          }
        }
      } catch (_) {}
    }
    return { ok: true, http_status: status, error_code: code, message: msg, auth_invalid: authInvalid };
  } catch (err) {
    return { ok: false, error: String(err) };
  } finally {
    if (timer) clearTimeout(timer);
  }
}"""


_LIB_API_PING_JS = """async () => {
  const m = (document.cookie || '').match(/(?:^|;\\s*)api-token=([^;]+)/);
  const tok = m ? decodeURIComponent(m[1]) : null;
  if (!tok) return { ok: true, http_status: 401, error_code: 'NO_API_TOKEN', message: 'Missing api-token cookie' };
  const doPing = async () => {
    const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = ctrl ? setTimeout(() => ctrl.abort(), 3000) : null;
    try {
      return await fetch('https://webtrade.liberator.co.th/va/profile', {
        method: 'GET',
        headers: {
          'content-type': 'application/json',
          'authorization': 'Bearer ' + tok,
        },
        signal: ctrl ? ctrl.signal : undefined,
      });
    } finally {
      if (timer) clearTimeout(timer);
    }
  };
  try {
    let resp = await doPing();
    if (Number(resp.status || 0) === 403) {
      await new Promise(r => setTimeout(r, 1500));
      resp = await doPing();
    }
    const status = Number(resp.status || 0);
    let errorCode = null;
    let msg = '';
    if (status === 200) {
      try {
        const data = await resp.json();
        if (data && typeof data === 'object') {
          errorCode = data.errorCode;
          msg = String(data.message || data.errorMessage || data.errMsg || '').slice(0, 140);
        }
      } catch (_) {}
    }
    return { ok: true, http_status: status, error_code: errorCode, message: msg };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}"""


def get_cdp_daemon_pid(port: int) -> Optional[int]:
    """Find the main Chrome process PID listening on the remote debugging port.

    Scans /proc on Linux without spawning subprocesses.
    Filters out renderers, zygotes, and crashpad handlers.
    """
    if not port:
        return None
    try:
        proc_dir = "/proc"
        if not os.path.exists(proc_dir):
            return None
        port_arg = f"--remote-debugging-port={port}"
        for entry in os.listdir(proc_dir):
            if not entry.isdigit():
                continue
            pid = int(entry)
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as fh:
                    raw = fh.read().decode(errors="replace")
                if port_arg in raw and "--type=" not in raw and ("chrome" in raw or "chromium" in raw):
                    return pid
            except (OSError, IOError):
                continue
    except Exception:
        pass
    return None


def _resolve_purpose(broker: str, purpose: Optional[str]) -> str:
    if purpose:
        return purpose.strip().lower()
    b_clean = (broker or "").strip().lower()
    return DEFAULT_PURPOSES.get(b_clean, "streaming")


async def _safe_page_evaluate(page: Any, script: str, arg: Any = None, timeout_s: float = 2.5) -> Optional[Dict[str, Any]]:
    """Safely invoke ``page.evaluate`` returning a dict, or None on dummy mocks/errors."""
    eval_fn = getattr(page, "evaluate", None)
    if not callable(eval_fn):
        return None
    try:
        coro = eval_fn(script, arg) if arg is not None else eval_fn(script)
        if not inspect.isawaitable(coro):
            return coro if isinstance(coro, dict) else None
        res = await asyncio.wait_for(coro, timeout=timeout_s)
        return res if isinstance(res, dict) else None
    except Exception as exc:
        logger.debug("page.evaluate liveness helper skipped: %s", exc)
        return None


def _default_kss_probe_account(dom_acct: Optional[str] = None) -> str:
    if dom_acct and str(dom_acct).strip().isdigit():
        return str(dom_acct).strip()
    try:
        from app.services.broker_cdp.sync_service import get_active_kss_account
        active = get_active_kss_account()
        if active:
            return str(active).strip()
    except Exception:
        pass
    return str(getattr(settings, "STREAMING_ACCOUNT_NO_MARGIN", "") or "").strip()


def _is_liberator_auth_error_code(error_code: Any, message: str) -> bool:
    if error_code is None or error_code == 0:
        return False
    if str(error_code).upper() == "NO_API_TOKEN":
        return True
    msg_low = (message or "").lower()
    if any(k in msg_low for k in ("unauth", "expired", "invalid token", "session", "login", "duplicate")):
        return True
    try:
        code_int = int(error_code)
        # Liberator returns non-zero errorCode (e.g. 401/403/1001/1002/-1) when JWT/session is revoked
        return code_int != 0
    except (TypeError, ValueError):
        return False


async def _verify_tab_liveness(
    page: Any,
    canon: str,
    purpose: str,
    *,
    active_check: bool = False,
    force_api_check: bool = False,
    max_piggyback_sec: Optional[float] = None,
) -> Dict[str, Any]:
    """Run Layer 1 (Passive DOM/JWT) and optional Layer 2 (Read-Only API ping).

    Returns:
        {
            "state": "AUTHENTICATED" | "SESSION_EXPIRED",
            "reason": str,
            "drop_reason": Optional[str],
            "verified_by": str,
            "last_verified_at": Optional[str],
        }
    """
    cache = _LIVENESS_CACHE.setdefault(canon, {})
    now_m = time.monotonic()

    # ── Layer 1: Passive DOM & JWT check (0 extra network requests) ─────────
    dom_res = await _safe_page_evaluate(
        page,
        _PASSIVE_DOM_LIVENESS_JS,
        {"broker": canon, "purpose": purpose, "phrases": list(SESSION_DROP_PHRASES)},
        timeout_s=2.0,
    )

    if dom_res is None or not dom_res.get("ok"):
        # Mocked/unreadable DOM: respect cached expiry if set and not forced, else URL-only
        if cache.get("expired") and not force_api_check:
            return {
                "state": "SESSION_EXPIRED",
                "reason": cache.get("drop_reason") or "Session expired (cached)",
                "drop_reason": cache.get("drop_reason"),
                "verified_by": "cached_expired",
                "last_verified_at": cache.get("last_verified_at"),
            }
        return {
            "state": "AUTHENTICATED",
            "reason": "Target tab matches authenticated path (URL check)",
            "drop_reason": None,
            "verified_by": "url_only",
            "last_verified_at": cache.get("last_verified_at"),
        }

    api_token = dom_res.get("api_token") if canon == "lib" else None
    lib_token_hash: Optional[str] = _hash_token(api_token) if canon == "lib" else None
    lib_token_meta: Dict[str, Any] = {"token_hash": lib_token_hash} if lib_token_hash else {}
    dom_split_brain_hit = False

    matched_phrase = dom_res.get("matched_phrase")
    if matched_phrase:
        excerpt = dom_res.get("modal_excerpt") or matched_phrase
        drop_reason = f"พบหน้าต่างแจ้งเซสชันหมดอายุ/ล็อกอินซ้ำ ({excerpt[:80]})"
        combined_low = f"{matched_phrase} {excerpt}".lower()
        lib_exp_chk = _decode_jwt_exp(api_token) if (canon == "lib" and api_token) else None
        lib_jwt_unexpired = bool(
            canon == "lib"
            and api_token
            and (lib_exp_chk is None or lib_exp_chk > int(time.time()) + JWT_SAFETY_MARGIN_SEC)
        )
        is_dom_split_brain = bool(
            lib_jwt_unexpired
            and "unauthorized" in combined_low
            and not any(k in combined_low for k in ("expired", "logged out", "ออกจากระบบ", "หมดอายุ"))
        )
        mark_session_expired(canon, drop_reason, token_hash=lib_token_hash)
        if is_dom_split_brain:
            dom_split_brain_hit = True
            mark_liberator_token_revoked(
                api_token,
                token_hash=lib_token_hash,
                reason=drop_reason,
                source="passive_dom",
                read_alive=True,
            )
        else:
            if canon == "lib" and api_token and is_liberator_oms_auth_rejection(None, f"{matched_phrase} {excerpt}"):
                mark_liberator_token_revoked(
                    api_token,
                    token_hash=lib_token_hash,
                    reason=drop_reason,
                    source="passive_dom",
                    read_alive=False,
                )
            out_dom: Dict[str, Any] = {
                "state": "SESSION_EXPIRED",
                "reason": drop_reason,
                "drop_reason": drop_reason,
                "verified_by": "passive_dom",
                "last_verified_at": cache.get("last_verified_at"),
            }
            if canon == "lib":
                out_dom.update({"read_alive": False, "write_revoked": False, "can_trade": False})
                if lib_token_hash:
                    out_dom["token_hash"] = lib_token_hash
            return out_dom

    if dom_res.get("has_login_form"):
        drop_reason = "แท็บแสดงฟอร์มเข้าสู่ระบบใหม่ (เซสชันหลุดแล้ว)"
        mark_session_expired(canon, drop_reason, token_hash=lib_token_hash)
        return {
            "state": "SESSION_EXPIRED",
            "reason": drop_reason,
            "drop_reason": drop_reason,
            "verified_by": "passive_dom",
            "last_verified_at": cache.get("last_verified_at"),
        }

    # Liberator JWT cookie + persistent OMS revoked-token check (0 network requests)
    if canon == "lib":
        if not api_token:
            drop_reason = "ไม่พบ Liberator api-token cookie (เซสชันหมดอายุ)"
            mark_session_expired(canon, drop_reason, token_hash=None)
            return {
                "state": "SESSION_EXPIRED",
                "reason": drop_reason,
                "drop_reason": drop_reason,
                "read_alive": False,
                "write_revoked": False,
                "can_trade": False,
                "verified_by": "passive_jwt",
                "last_verified_at": cache.get("last_verified_at"),
            }
        exp = _decode_jwt_exp(api_token)
        now_epoch = int(time.time())
        if exp is not None and exp <= now_epoch + JWT_SAFETY_MARGIN_SEC:
            drop_reason = "Liberator JWT token หมดอายุแล้ว กรุณาเข้าสู่ระบบใหม่"
            mark_session_expired(canon, drop_reason, token_hash=lib_token_hash)
            out_exp_jwt: Dict[str, Any] = {
                "state": "SESSION_EXPIRED",
                "reason": drop_reason,
                "drop_reason": drop_reason,
                "read_alive": False,
                "write_revoked": False,
                "can_trade": False,
                "verified_by": "passive_jwt",
                "last_verified_at": cache.get("last_verified_at"),
            }
            if lib_token_hash:
                out_exp_jwt["token_hash"] = lib_token_hash
            return out_exp_jwt
        if exp is not None:
            lib_token_meta.update(
                {
                    "token_exp": int(exp),
                    "token_expires_hhmm": format_exp_hhmm_bkk(int(exp)),
                    "token_remaining_seconds": max(0, int(exp) - now_epoch),
                    "expires_before_market_close": bool(expires_before_market_close(int(exp))),
                }
            )

        is_revoked, rev_entry = is_liberator_token_revoked(api_token, token_hash=lib_token_hash)
        rev_read_alive = bool((rev_entry or {}).get("read_alive", True)) if is_revoked else True
        if is_revoked and purpose == "read" and rev_read_alive:
            rev_reason = (
                "อ่านพอร์ตได้ / ส่งคำสั่งไม่ได้ — เซสชันส่งคำสั่งถูกยึดจากมือถือ (รอยืนยัน OTP ใหม่)"
            )
            out_read: Dict[str, Any] = {
                "state": "AUTHENTICATED",
                "reason": rev_reason,
                "drop_reason": rev_reason,
                "read_alive": True,
                "write_revoked": True,
                "can_trade": False,
                "revoked_source": (rev_entry or {}).get("source"),
                "verified_by": "revoked_token_registry",
                "last_verified_at": cache.get("last_verified_at"),
            }
            if lib_token_meta:
                out_read.update(lib_token_meta)
            return out_read

        if not is_revoked:
            lib_token_meta.update(
                {
                    "read_alive": True,
                    "write_revoked": False,
                    "can_trade": True,
                }
            )
            # Auto-recover if operator manually re-logged in on desktop and got a brand-new unrevoked token
            if cache.get("expired") and lib_token_hash and cache.get("expired_token_hash") and lib_token_hash != cache.get("expired_token_hash"):
                cache["expired"] = False
                cache["drop_reason"] = None
                cache["expired_at_mono"] = 0.0
    else:
        is_revoked = False
        rev_entry = None
        rev_read_alive = False

    def _auth_verdict(reason_txt: str, verified_by_txt: str) -> Dict[str, Any]:
        out_v: Dict[str, Any] = {
            "state": "AUTHENTICATED",
            "reason": reason_txt,
            "drop_reason": None,
            "verified_by": verified_by_txt,
            "last_verified_at": cache.get("last_verified_at"),
        }
        if lib_token_meta:
            out_v.update(lib_token_meta)
        return out_v

    # Stop-on-expired guard: do NOT keep polling broker API after a confirmed drop
    if cache.get("expired") and not force_api_check and not dom_split_brain_hit:
        expired_age = now_m - float(cache.get("expired_at_mono") or 0.0)
        if expired_age < EXPIRED_RECHECK_BACKOFF_SEC:
            out_cached: Dict[str, Any] = {
                "state": "SESSION_EXPIRED",
                "reason": cache.get("drop_reason") or "Session หมดอายุหรือถูกล็อกอินซ้ำ",
                "drop_reason": cache.get("drop_reason"),
                "verified_by": "cached_expired",
                "last_verified_at": cache.get("last_verified_at"),
            }
            if canon == "lib":
                if lib_token_meta:
                    out_cached.update(lib_token_meta)
                if is_revoked:
                    out_cached.update(
                        {
                            "read_alive": rev_read_alive,
                            "write_revoked": True,
                            "can_trade": False,
                            "revoked_source": (rev_entry or {}).get("source"),
                        }
                    )
            return out_cached

    if canon == "lib" and is_revoked:
        rev_reason = (
            "อ่านพอร์ตได้ / ส่งคำสั่งไม่ได้ — เซสชันส่งคำสั่งถูกยึดจากมือถือ (รอยืนยัน OTP ใหม่)"
            if rev_read_alive
            else str((rev_entry or {}).get("reason") or "Liberator เซสชันหมดอายุหรือถูกเพิกถอน")
        )
        mark_session_expired(canon, rev_reason, token_hash=lib_token_hash)
        out_rev: Dict[str, Any] = {
            "state": "SESSION_EXPIRED",
            "reason": rev_reason,
            "drop_reason": rev_reason,
            "read_alive": rev_read_alive,
            "write_revoked": True,
            "can_trade": False,
            "revoked_source": (rev_entry or {}).get("source"),
            "verified_by": "passive_dom" if dom_split_brain_hit else "revoked_token_registry",
            "last_verified_at": cache.get("last_verified_at"),
        }
        if lib_token_meta:
            out_rev.update(lib_token_meta)
        return out_rev

    # SBL tab uses passive DOM/URL check, EXCEPT when main KSS session was already confirmed expired
    if canon == "kss" and purpose != "streaming":
        if cache.get("expired"):
            return {
                "state": "SESSION_EXPIRED",
                "reason": cache.get("drop_reason") or "KSS เซสชันหมดอายุหรือถูกล็อกอินซ้ำ",
                "drop_reason": cache.get("drop_reason"),
                "verified_by": "cached_expired",
                "last_verified_at": cache.get("last_verified_at"),
            }
        return {
            "state": "AUTHENTICATED",
            "reason": "KSS SBL tab matches authenticated path & passive DOM check",
            "drop_reason": None,
            "verified_by": "passive_dom",
            "last_verified_at": cache.get("last_verified_at"),
        }

    # If Streaming7 popped a generic "Something went wrong" modal, escalate immediately to live API check
    if canon == "kss" and dom_res.get("has_error_modal"):
        force_api_check = True

    # ── Layer 2: Lightweight Read-Only In-Tab API Ping (Piggyback + TTL gated) ──
    last_activity = float(cache.get("last_activity_mono") or 0.0)
    last_api_ping = float(cache.get("last_api_ping_mono") or 0.0)
    effective_piggyback_ttl = (
        float(max_piggyback_sec)
        if max_piggyback_sec is not None
        else PIGGYBACK_FRESH_SEC
    )
    piggyback_fresh = last_activity > 0 and (now_m - last_activity) < effective_piggyback_ttl
    api_cache_fresh = last_api_ping > 0 and (now_m - last_api_ping) < API_PING_CACHE_TTL_SEC

    if not force_api_check:
        if not active_check:
            return _auth_verdict(
                "Authenticated (passive DOM + piggyback/cache)",
                "piggyback" if piggyback_fresh else "passive_dom",
            )
        if piggyback_fresh:
            return _auth_verdict("Authenticated (verified via recent real activity)", "piggyback")
        if api_cache_fresh and not cache.get("expired"):
            return _auth_verdict(
                f"Authenticated (within {int(API_PING_CACHE_TTL_SEC)}s API liveness cache)",
                "live_api_cache",
            )

    # Perform single read-only in-tab fetch
    if canon == "kss":
        acct = _default_kss_probe_account(dom_res.get("kss_account_no"))
        api_res = await _safe_page_evaluate(page, _KSS_API_PING_JS, acct, timeout_s=3.5)
    elif canon == "lib":
        api_res = await _safe_page_evaluate(page, _LIB_API_PING_JS, None, timeout_s=6.0)
    else:
        api_res = None

    cache["last_api_ping_mono"] = time.monotonic()

    if not api_res or not api_res.get("ok"):
        # Fail-safe: transient timeout / network error never falsely marks expired
        logger.debug("Live API liveness ping transient error for %s: %s", canon, api_res)
        return _auth_verdict("Authenticated (API ping transient error — fail-safe keep)", "passive_dom_failsafe")

    status = int(api_res.get("http_status") or 0)
    err_code = api_res.get("error_code")
    msg = str(api_res.get("message") or "")
    auth_invalid = bool(api_res.get("auth_invalid"))

    if canon == "lib" and status == 403 and err_code is None:
        # LIB-RCA-022: Bare HTTP 403 from Imperva WAF is transient rate-limit / cold-start,
        # NEVER permanent OMS token revocation. Do NOT blacklist token_hash on disk.
        logger.info("Liberator /va/profile hit transient Imperva WAF HTTP 403; preserving token")
        return _auth_verdict("Authenticated (transient WAF HTTP 403 — fail-safe keep)", "passive_dom_failsafe")

    if status in (401, 403) or (canon == "kss" and auth_invalid):
        broker_label = "Krungsri (KSS)" if canon == "kss" else "Liberator"
        detail = f"HTTP {status}" if status in (401, 403) else (msg or f"code {err_code}")
        drop_reason = f"{broker_label} เซสชันหมดอายุหรือถูกล็อกอินซ้ำจากอุปกรณ์อื่น ({detail})"
        mark_session_expired(canon, drop_reason, token_hash=lib_token_hash)
        if canon == "lib" and status == 401 and api_token:
            mark_liberator_token_revoked(
                api_token,
                token_hash=lib_token_hash,
                reason=drop_reason,
                source="live_api_401",
                read_alive=False,
            )
        return {
            "state": "SESSION_EXPIRED",
            "reason": drop_reason,
            "drop_reason": drop_reason,
            "verified_by": "live_api",
            "last_verified_at": cache.get("last_verified_at"),
        }

    if canon == "lib" and status == 200 and _is_liberator_auth_error_code(err_code, msg):
        drop_reason = f"Liberator เซสชันถูกยกเลิกหรือหมดอายุ (code {err_code})"
        mark_session_expired(canon, drop_reason, token_hash=lib_token_hash)
        if api_token:
            mark_liberator_token_revoked(
                api_token,
                token_hash=lib_token_hash,
                reason=drop_reason,
                source="live_api_code",
                read_alive=False,
            )
        return {
            "state": "SESSION_EXPIRED",
            "reason": drop_reason,
            "drop_reason": drop_reason,
            "verified_by": "live_api",
            "last_verified_at": cache.get("last_verified_at"),
        }

    if status == 200:
        record_liveness_activity(canon, source="live_api")
        return _auth_verdict("Live read-only API verified (HTTP 200)", "live_api")

    # Any other non-auth status (e.g. 500/502/503/504/429) -> fail-safe keep AUTHENTICATED
    logger.debug("Live API liveness ping non-auth HTTP %s for %s; keeping AUTHENTICATED (fail-safe)", status, canon)
    return _auth_verdict(f"Authenticated (non-auth HTTP {status} — fail-safe keep)", "passive_dom_failsafe")


async def cdp_session_status(
    broker: str,
    purpose: Optional[str] = None,
    *,
    active_check: bool = False,
    force_api_check: bool = False,
) -> Dict[str, Any]:
    """Inspect the live Chrome CDP session for a broker tab without modifying state.

    Enforces:
    - Strictly read-only: no browser launches, no page navigations, no logins/OTPs.
    - Timeout per step; daemon down returns DAEMON_DOWN (never raises).
    - State in: AUTHENTICATED | SESSION_EXPIRED | LOGIN_PAGE | NO_TARGET_TAB | DAEMON_DOWN | UNKNOWN
    """
    b_raw = (broker or "").strip().lower()
    canon = _canon_broker(b_raw)
    resolved_purpose = _resolve_purpose(b_raw, purpose)
    port = BROKER_CDP_PORTS.get(b_raw, 0)
    checked_at = _now_iso()
    pid = get_cdp_daemon_pid(port)

    result: Dict[str, Any] = {
        "broker": broker,
        "purpose": resolved_purpose,
        "state": "UNKNOWN",
        "daemon_up": False,
        "port": port,
        "pid": pid,
        "target_found": False,
        "url": None,
        "url_path": None,
        "checked_at": checked_at,
        "reason": "",
        "drop_reason": None,
        "verified_by": "url_only",
        "last_verified_at": (_LIVENESS_CACHE.get(canon) or {}).get("last_verified_at"),
    }

    if canon == "lib":
        cd_info = get_waf_cooldown_info("lib")
        result["waf_cooldown"] = cd_info
        if cd_info.get("active"):
            result["state"] = "DAEMON_DOWN"
            result["daemon_up"] = False
            result["pid"] = None
            result["reason"] = f"Liberator อยู่ในช่วงพักทราฟฟิกแก้ HTTP 403 (เหลือ {cd_info['remaining_seconds']} วินาที)"
            return result

    try:
        cdp_url = cdp_url_for(b_raw)
    except Exception as e:
        result["state"] = "UNKNOWN"
        result["reason"] = f"Invalid broker configuration: {e}"
        return result

    # 1. Daemon availability check (timeout 3s)
    try:
        daemon_ok = await asyncio.wait_for(
            asyncio.to_thread(is_cdp_available, cdp_url, 3.0),
            timeout=3.5,
        )
    except Exception:
        daemon_ok = False

    if not daemon_ok:
        result["state"] = "DAEMON_DOWN"
        result["daemon_up"] = False
        result["reason"] = f"CDP daemon on port {port} not reachable (timeout 3s)"
        return result

    result["daemon_up"] = True

    # 2. Attach over CDP (timeout 5s)
    pw = None
    try:
        pw, _browser, ctx = await asyncio.wait_for(
            connect_cdp(cdp_url, broker=b_raw),
            timeout=5.0,
        )
    except Exception as e:
        result["state"] = "DAEMON_DOWN"
        result["daemon_up"] = False
        result["reason"] = f"Failed to attach over CDP to port {port}: {e}"
        return result

    try:
        # 3. Resolve target tab (timeout 2s)
        client_broker = "liberator" if b_raw in ("lib", "liberator") else b_raw
        tab_purpose = "portfolio" if (canon == "lib" and resolved_purpose in ("read", "trade")) else resolved_purpose
        try:
            page = await asyncio.wait_for(
                resolve_target_tab(ctx, tab_purpose, client_broker),
                timeout=2.0,
            )
        except Exception as e:
            page = None
            logger.debug("resolve_target_tab error: %s", e)

        if page is None:
            result["state"] = "NO_TARGET_TAB"
            result["target_found"] = False
            result["reason"] = f"No tab matching purpose '{resolved_purpose}' found on daemon"
            return result

        raw_url = page.url or ""
        parsed = urlparse(raw_url if "://" in raw_url else ("//" + raw_url))
        url_path = parsed.path or ""

        if raw_url in ("", "about:blank", "chrome://newtab/"):
            result["state"] = "NO_TARGET_TAB"
            result["target_found"] = False
            result["url"] = raw_url
            result["url_path"] = url_path
            result["reason"] = f"Target tab is empty ({raw_url})"
            return result

        result["target_found"] = True
        result["url"] = raw_url
        result["url_path"] = url_path

        # 4. Guard LOGIN_MARKERS first
        url_lower = raw_url.lower()
        path_lower = url_path.lower()
        if any(marker.lower() in path_lower or marker.lower() in url_lower for marker in LOGIN_MARKERS):
            result["state"] = "LOGIN_PAGE"
            result["reason"] = f"Target tab is at login/otp marker ({url_path})"
            return result

        # 5. Check AUTH_PATHS contract + 2-layer liveness verification
        if is_authenticated_path(b_raw, tab_purpose, raw_url):
            verdict = await _verify_tab_liveness(
                page,
                canon,
                resolved_purpose,
                active_check=active_check,
                force_api_check=force_api_check,
            )
            result["state"] = verdict["state"]
            result["reason"] = verdict["reason"]
            result["drop_reason"] = verdict.get("drop_reason")
            result["verified_by"] = verdict.get("verified_by", "url_only")
            if verdict.get("last_verified_at"):
                result["last_verified_at"] = verdict["last_verified_at"]
            for k in (
                "token_exp",
                "token_expires_hhmm",
                "token_remaining_seconds",
                "expires_before_market_close",
                "read_alive",
                "write_revoked",
                "can_trade",
                "revoked_source",
                "token_hash",
            ):
                if k in verdict:
                    result[k] = verdict[k]
            return result

        # 6. Fallback
        result["state"] = "UNKNOWN"
        result["reason"] = f"Target tab URL unrecognized ({url_path})"
        return result

    except Exception as e:
        result["state"] = "UNKNOWN"
        result["reason"] = f"Unexpected probe error: {e}"
        return result
    finally:
        if pw is not None:
            try:
                await pw.stop()
            except Exception:
                pass
