"""
Liberator Securities session health — browser-free JWT expiry inspection.
========================================================================
LIB-RCA-006 / LIB-RCA-007: single source of truth for deciding whether a saved
`data/liberator_session.json` storage state still carries a usable auth token.

Pure & synchronous (stdlib only, no Playwright) so it can be reused by:
  1. LiberatorDriver (before launching a headed browser)
  2. scripts/preflight_check.py (before any test / trading operation)

Anti-Mock Guardrail (Invariant 1): never report a stale/expired session as valid.
"""

import base64
from datetime import datetime, time as dt_time
import hashlib
import json
import os
import re
import tempfile
import time
from typing import Any, Dict, Iterable, Optional, Tuple
from zoneinfo import ZoneInfo

DEFAULT_SAFETY_MARGIN_SECONDS = 60
DEFAULT_MARKET_CLOSE_HHMM: Tuple[int, int] = (17, 15)
REVOKED_TOKEN_TTL_SECONDS = 48 * 3600
MAX_REVOKED_TOKENS = 64
_BKK_TZ = ZoneInfo("Asia/Bangkok")
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
_ORIG_DEFAULT_REVOKED_TOKENS_PATH = os.path.join(_REPO_ROOT, "data", "liberator_revoked_tokens.json")
DEFAULT_REVOKED_TOKENS_PATH = _ORIG_DEFAULT_REVOKED_TOKENS_PATH
_PYTEST_REVOKED_STORE: Dict[str, Dict[str, Any]] = {}

_OMS_AUTH_REJECTION_RE = re.compile(
    r"(?:^|\b)(?:unauthori[sz]ed|token\s*expired|invalid\s*token|jwt[_\s-]*invalid"
    r"|session\s*(?:has\s*)?expired|duplicate\s*login|logged\s*in\s*from\s*another)(?:\b|$|\.)"
    r"|เซสชันหมดอายุ|ล็อกอินซ้ำ|เข้าสู่ระบบจากอุปกรณ์อื่น",
    re.IGNORECASE,
)


def decode_jwt_claims(token: str) -> Dict[str, Any]:
    """Decode JWT payload claims without signature verification (returns {} on failure)."""
    if not token or token.count(".") < 2:
        return {}
    try:
        payload_b64 = token.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        return claims if isinstance(claims, dict) else {}
    except Exception:
        return {}


def decode_jwt_exp_token(token: str) -> Optional[int]:
    """Decode Unix `exp` seconds from a JWT string without signature verification."""
    claims = decode_jwt_claims(token)
    exp = claims.get("exp")
    if isinstance(exp, (int, float)):
        return int(exp)
    return None


def decode_jwt_session_id(token: Optional[str]) -> Optional[str]:
    """Decode `session_id` claim from a Liberator JWT `api-token` if present."""
    if not token:
        return None
    claims = decode_jwt_claims(token)
    sid = claims.get("session_id") or claims.get("sessionId") or claims.get("sid")
    if sid is not None and str(sid).strip():
        return str(sid).strip()
    return None


def hash_liberator_token(token: Optional[str]) -> Optional[str]:
    """Stable 16-hex prefix of SHA-256 over a Liberator `api-token`."""
    if not token:
        return None
    clean = str(token).strip()
    if not clean:
        return None
    return hashlib.sha256(clean.encode("utf-8", errors="ignore")).hexdigest()[:16]


def extract_liberator_api_token(cookies: Optional[Iterable[Dict[str, Any]]]) -> Optional[str]:
    """Extract the `api-token` cookie value from a Playwright cookie list."""
    if not cookies:
        return None
    for c in cookies:
        if isinstance(c, dict) and str(c.get("name", "")).lower() == "api-token":
            val = str(c.get("value") or "").strip()
            if val:
                return val
    return None


def is_liberator_oms_auth_rejection(
    error_code: Any,
    message: str,
    *,
    http_status: Optional[int] = None,
) -> bool:
    """True ONLY on confirmed OMS/Auth token revocation (never bare Imperva HTTP 403 or PIN typo).

    LIB-RCA-022:
    - Bare `http_status == 403` (`error_code=None`) is Imperva WAF cold-start / rate-limit, NOT token revocation.
    - Wrong PIN (`Invalid PIN`) is user/config error, NOT session revocation.
    - OMS write revocation returns HTTP 200 `{errorCode != 0, errMsg: "Unauthorized"}` or HTTP 401.
    """
    if http_status == 401:
        return True
    if http_status in (403, 429, 500, 502, 503, 504):
        return False
    code_up = str(error_code or "").strip().upper()
    if code_up in (
        "NO_API_TOKEN",
        "E_SESSION_EXPIRED",
        "UNAUTHORIZED",
        "TOKEN_EXPIRED",
        "JWT_INVALID",
    ):
        return True
    msg = str(message or "").strip()
    if not msg:
        return False
    if re.search(r"\bpin\b", msg, re.IGNORECASE) and not re.search(r"unauthori[sz]ed|token", msg, re.IGNORECASE):
        return False
    return bool(_OMS_AUTH_REJECTION_RE.search(msg))


def _load_revoked_registry(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            tokens = raw.get("tokens")
            sids = raw.get("session_ids")
            return {
                "tokens": dict(tokens) if isinstance(tokens, dict) else {},
                "session_ids": dict(sids) if isinstance(sids, dict) else {},
            }
    except Exception:
        pass
    return {"tokens": {}, "session_ids": {}}


def _prune_revoked_map(mapping: Dict[str, Any], now_ts: int) -> Dict[str, Any]:
    cutoff = now_ts - REVOKED_TOKEN_TTL_SECONDS
    valid_items = []
    for k, v in mapping.items():
        if not isinstance(v, dict):
            continue
        rev_at = int(v.get("revoked_at") or 0)
        if rev_at >= cutoff:
            valid_items.append((rev_at, str(k), v))
    valid_items.sort(key=lambda item: item[0], reverse=True)
    return {k: v for _, k, v in valid_items[:MAX_REVOKED_TOKENS]}


def _resolve_revoked_store_target(registry_path: Optional[str]) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Return `(disk_path, mem_store)`. Under pytest without an explicit/monkeypatched path, isolate in RAM per test."""
    if registry_path:
        return registry_path, None
    if DEFAULT_REVOKED_TOKENS_PATH != _ORIG_DEFAULT_REVOKED_TOKENS_PATH:
        return DEFAULT_REVOKED_TOKENS_PATH, None
    pytest_id = os.environ.get("PYTEST_CURRENT_TEST")
    if pytest_id:
        store = _PYTEST_REVOKED_STORE.setdefault(pytest_id, {"tokens": {}, "session_ids": {}})
        return None, store
    return DEFAULT_REVOKED_TOKENS_PATH, None


def mark_liberator_token_revoked(
    token: Optional[str] = None,
    *,
    token_hash: Optional[str] = None,
    session_id: Optional[str] = None,
    reason: str = "",
    source: str = "",
    read_alive: bool = True,
    registry_path: Optional[str] = None,
) -> Optional[str]:
    """Persist an OMS-revoked Liberator `api-token` hash & `session_id` to disk atomically."""
    eff_hash = (token_hash or hash_liberator_token(token) or "").strip() or None
    eff_sid = (session_id or decode_jwt_session_id(token) or "").strip() or None
    if not eff_hash and not eff_sid:
        return None

    disk_path, mem_store = _resolve_revoked_store_target(registry_path)
    now_ts = int(time.time())
    reg = mem_store if mem_store is not None else _load_revoked_registry(disk_path or DEFAULT_REVOKED_TOKENS_PATH)
    tokens_map = _prune_revoked_map(reg["tokens"], now_ts)
    sids_map = _prune_revoked_map(reg["session_ids"], now_ts)

    entry = {
        "revoked_at": now_ts,
        "token_hash": eff_hash,
        "session_id": eff_sid,
        "read_alive": bool(read_alive),
        "reason": str(reason or "OMS Unauthorized (write authority revoked by another device)")[:240],
        "source": str(source or "oms")[:64],
    }
    if eff_hash:
        tokens_map[eff_hash] = entry
    if eff_sid:
        sids_map[eff_sid] = entry

    if mem_store is not None:
        mem_store["tokens"] = tokens_map
        mem_store["session_ids"] = sids_map
        mem_store["updated_at"] = now_ts
        return eff_hash

    assert disk_path is not None
    out_payload = {"tokens": tokens_map, "session_ids": sids_map, "updated_at": now_ts}
    try:
        parent = os.path.dirname(disk_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".lib_revoked_", suffix=".json", dir=parent or None)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(out_payload, fh, ensure_ascii=False, indent=2)
            os.replace(tmp_path, disk_path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except Exception:
        pass
    return eff_hash


def is_liberator_token_revoked(
    token: Optional[str] = None,
    *,
    token_hash: Optional[str] = None,
    cookies: Optional[Iterable[Dict[str, Any]]] = None,
    registry_path: Optional[str] = None,
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """Check whether a Liberator `api-token` (or cookie jar) is recorded as OMS-revoked."""
    eff_tok = token or (extract_liberator_api_token(cookies) if cookies is not None else None)
    eff_hash = (token_hash or hash_liberator_token(eff_tok) or "").strip() or None
    eff_sid = decode_jwt_session_id(eff_tok)
    if not eff_hash and not eff_sid:
        return False, None

    disk_path, mem_store = _resolve_revoked_store_target(registry_path)
    if mem_store is not None:
        reg = mem_store
    else:
        assert disk_path is not None
        if not os.path.exists(disk_path):
            return False, None
        reg = _load_revoked_registry(disk_path)

    now_ts = int(time.time())
    cutoff = now_ts - REVOKED_TOKEN_TTL_SECONDS

    if eff_hash:
        hit = reg["tokens"].get(eff_hash)
        if isinstance(hit, dict) and int(hit.get("revoked_at") or 0) >= cutoff:
            return True, hit
    if eff_sid:
        hit_sid = reg["session_ids"].get(eff_sid)
        if isinstance(hit_sid, dict) and int(hit_sid.get("revoked_at") or 0) >= cutoff:
            return True, hit_sid
    return False, None


def decode_jwt_exp_from_cookies(cookies: Optional[Iterable[Dict[str, Any]]]) -> Optional[int]:
    """Extract Unix `exp` seconds from Liberator `api-token` / `ws-token` cookie list."""
    if not cookies:
        return None
    jwt_exp: Optional[int] = None
    fallback_exp: Optional[int] = None
    for c in cookies:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name", "")).lower()
        value = str(c.get("value", ""))
        if name in ("api-token", "ws-token"):
            decoded = decode_jwt_exp_token(value)
            if decoded is not None:
                jwt_exp = decoded
                break
            exp_attr = c.get("expires")
            if isinstance(exp_attr, (int, float)) and exp_attr > 0:
                fallback_exp = int(exp_attr)
    return jwt_exp if jwt_exp is not None else fallback_exp


def format_exp_hhmm_bkk(exp_epoch: Optional[int]) -> Optional[str]:
    """Format a Unix `exp` timestamp as `HH:MM` in Bangkok time (+07:00)."""
    if exp_epoch is None or exp_epoch <= 0:
        return None
    try:
        return datetime.fromtimestamp(int(exp_epoch), _BKK_TZ).strftime("%H:%M")
    except Exception:
        return None


def expires_before_market_close(
    exp_epoch: Optional[int],
    now_dt: Optional[datetime] = None,
    close_hhmm: Tuple[int, int] = DEFAULT_MARKET_CLOSE_HHMM,
) -> bool:
    """True when `exp_epoch` expires before today's SET market close (17:15 BKK) on a trading day.

    LIB-RCA-021: Liberator issues fixed 24h JWTs. When a user logs in interactively in the
    morning (e.g. 09:02) while yesterday's 09:34 token still has ~32 min left, reusing it
    causes a guaranteed drop right before/during market open. Returns False on weekends/SET
    holidays and once today's 17:15 market close has already passed.
    """
    if exp_epoch is None or exp_epoch <= 0:
        return False

    if now_dt is not None:
        cur_bkk = now_dt.astimezone(_BKK_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=_BKK_TZ)
    else:
        cur_bkk = datetime.now(_BKK_TZ)

    try:
        from app.services.set_calendar import is_trading_day

        trading_today = bool(is_trading_day(cur_bkk))
    except Exception:
        trading_today = cur_bkk.weekday() < 5

    if not trading_today:
        return False

    close_t = dt_time(int(close_hhmm[0]), int(close_hhmm[1]))
    if cur_bkk.time() >= close_t:
        return False

    close_dt = cur_bkk.replace(
        hour=close_t.hour,
        minute=close_t.minute,
        second=0,
        microsecond=0,
    )
    return int(exp_epoch) < int(close_dt.timestamp())


def read_session_token_expiry(session_path: str) -> Optional[int]:
    """
    Returns the saved Liberator auth-token expiry as Unix seconds, or None when it
    cannot be determined (so the live DOM verification path is still exercised).

    Reads the `api-token` / `ws-token` JWT cookies first, then falls back to any
    non-session cookie `expires` field (Playwright writes session cookies as -1).
    """
    try:
        with open(session_path, "r", encoding="utf-8") as f:
            state_data = json.load(f)
    except Exception:
        return None

    return decode_jwt_exp_from_cookies(state_data.get("cookies", []))


def session_expired(
    session_path: str,
    safety_margin_seconds: int = DEFAULT_SAFETY_MARGIN_SECONDS,
) -> bool:
    """
    Returns True when the saved Liberator session token is already expired, or will
    expire within ``safety_margin_seconds``.

    Returns False when the expiry cannot be determined, so that the online DOM check
    in ``LiberatorDriver.verify_saved_session()`` still runs. This prevents treating
    a remembered-but-stale (~24h) JWT cookie as a valid session (LIB-RCA-006).
    """
    exp = read_session_token_expiry(session_path)
    if exp is None:
        return False
    return exp <= int(time.time()) + safety_margin_seconds


def session_health(
    session_path: str,
    safety_margin_seconds: int = DEFAULT_SAFETY_MARGIN_SECONDS,
) -> Dict[str, Any]:
    """
    Aggregated, render-friendly view of the saved session (used by preflight).

    Shape:
        {
            "exists": bool,                  # storage-state file present on disk
            "exp": int | None,               # token expiry (Unix s); None if undeterminable
            "expired": bool,                 # True ONLY when an expiry is known & passed (within margin)
            "remaining_seconds": int | None, # exp - now (can be negative); None if undeterminable
        }
    """
    exists = os.path.exists(session_path)
    exp = read_session_token_expiry(session_path) if exists else None
    if exp is None:
        return {
            "exists": exists,
            "exp": None,
            "expired": False,
            "remaining_seconds": None,
        }

    remaining = exp - int(time.time())
    return {
        "exists": True,
        "exp": exp,
        "expired": remaining <= safety_margin_seconds,
        "remaining_seconds": remaining,
    }
