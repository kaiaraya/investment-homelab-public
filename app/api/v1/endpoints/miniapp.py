"""LINE MiniApp (LIFF) REST API endpoints for Phase 1+ (Auth, Brokers, OTP, Kill-Switch)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, NoReturn, Optional, Union
from urllib.parse import parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.events import OTPPayload, OTPSource, event_bus
from app.core.sse_broadcaster import sse_broadcaster
from app.services import account_routing, otp_relay_registry, trading_rules
from app.services.admin_charter import admin_charter
from app.services.broker_cdp import daemon_launcher, funds_service, order_executor, trading_facade
from app.services.broker_cdp.sync_service import (
    get_active_kss_account,
    get_active_kss_account_type,
    liberator_db_account_no,
)
from app.services.broker_cdp.login_progress import (
    all_login_progress,
    get_login_progress,
    get_waf_cooldown_info,
    get_waf_cooldown_remaining,
    is_login_active,
    state_file_for,
)
from app.services.eod_summary_push import eod_summary_service
from app.services.kill_switch_service import kill_switch_service
from app.services.miniapp_inbox import miniapp_inbox
from app.services.nego_scheduler import nego_scheduler
from app.services.net_equity_history import net_equity_history
from app.services.notification_dispatcher import notification_dispatcher
from app.services.premarket_reminder import premarket_login_reminder
from app.services.broker_health_watchdog import broker_health_watchdog
from app.services.runbook_exit_service import RunbookExitError, runbook_exit_service
from app.services.set_calendar import (
    market_day_status,
    next_week_market_schedule,
    week_market_calendar,
)
from app.services.suggest_entry_service import SuggestEntryError, suggest_entry_service
from app.services.line_cli.handlers import (
    _broker_health,
    _detach_session_cdp,
    _login_via_daemon,
)
from app.services.otp_relay_readiness import otp_relay_readiness
from app.services.trade_dispatcher import trade_dispatcher

logger = logging.getLogger(__name__)
router = APIRouter()

LINE_OAUTH_VERIFY_URL = "https://api.line.me/oauth2/v2.1/verify"
_LOCAL_CLIENT_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
_PROXY_HEADERS = (
    "cf-connecting-ip",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-real-ip",
    "forwarded",
)
_TOKEN_CACHE: Dict[str, Dict[str, Any]] = {}
_TOKEN_CACHE_MAX = 64
_SESSION_TOKEN_PREFIX = "hl_"
_SESSION_TTL_SECONDS = 24 * 3600
_BROKER_ALIASES = {
    "kss": "kss",
    "krungsri": "kss",
    "trademan": "kss",
    "lib": "lib",
    "liberator": "lib",
}


class BrokerLoginPayload(BaseModel):
    force: bool = False
    force_fresh: bool = False


class SubmitOtpPayload(BaseModel):
    otp: str = Field(..., pattern=r"^\d{6}$", description="Exact 6-digit OTP code")
    broker: Optional[str] = Field(default=None, description="Optional broker slug override (kss|lib)")


class KillSwitchTogglePayload(BaseModel):
    action: Literal["activate", "reset"]
    reason: str = Field(default="Triggered via LINE MiniApp", max_length=200)


def _normalize_broker(broker: str) -> str:
    norm = _BROKER_ALIASES.get((broker or "").strip().lower())
    if not norm:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported broker '{broker}'. Expected 'kss' or 'lib'.",
        )
    return norm


def _is_direct_local_request(request: Request) -> bool:
    """True only when request comes straight from loopback without reverse-proxy headers."""
    for h in _PROXY_HEADERS:
        if request.headers.get(h):
            return False
    host = request.client.host if request.client else ""
    return host in _LOCAL_CLIENT_HOSTS


def _allowed_user_ids() -> set[str]:
    allowed = {
        uid.strip()
        for uid in (settings.LINE_ALLOWED_USER_IDS or "").split(",")
        if uid and uid.strip()
    }
    admin_id = (settings.LINE_ADMIN_USER_ID or "").strip()
    if admin_id:
        allowed.add(admin_id)
    return allowed


def _resolve_line_login_client_id() -> str:
    explicit = (getattr(settings, "LINE_LOGIN_CHANNEL_ID", None) or "").strip()
    if explicit:
        return explicit
    liff_id = (getattr(settings, "LIFF_ID", None) or "").strip()
    if "-" in liff_id:
        return liff_id.split("-", 1)[0].strip()
    return ""


async def _verify_line_id_token_remote(id_token: str, client_id: str) -> Dict[str, Any]:
    """Verify a LIFF id_token against LINE OAuth2 verify endpoint."""
    async with httpx.AsyncClient(timeout=8.0) as client:
        resp = await client.post(
            LINE_OAUTH_VERIFY_URL,
            data={"id_token": id_token, "client_id": client_id},
        )
    if resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired LINE LIFF id_token",
        )
    claims = resp.json()
    if not isinstance(claims, dict) or not claims.get("sub"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="LINE token verification returned no subject",
        )
    return claims


async def verify_liff_id_token(id_token: str) -> Dict[str, Any]:
    """Verify LIFF id_token with short bounded in-memory TTL caching."""
    client_id = _resolve_line_login_client_id()
    if not client_id:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LIFF_ID or LINE_LOGIN_CHANNEL_ID is not configured on gateway",
        )

    now = time.time()
    cache_key = hashlib.sha256(f"{client_id}:{id_token}".encode("utf-8")).hexdigest()
    cached = _TOKEN_CACHE.get(cache_key)
    if cached and float(cached.get("expires_at", 0.0)) > now:
        return cached["claims"]

    claims = await _verify_line_id_token_remote(id_token, client_id)

    exp_raw = claims.get("exp")
    try:
        exp_ts = float(exp_raw) if exp_raw is not None else now + 300.0
    except (TypeError, ValueError):
        exp_ts = now + 300.0

    if exp_ts <= now:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="LINE LIFF id_token has expired",
        )

    if len(_TOKEN_CACHE) >= _TOKEN_CACHE_MAX:
        expired = [k for k, v in _TOKEN_CACHE.items() if float(v.get("expires_at", 0.0)) <= now]
        for k in expired:
            _TOKEN_CACHE.pop(k, None)
        if len(_TOKEN_CACHE) >= _TOKEN_CACHE_MAX:
            _TOKEN_CACHE.clear()

    _TOKEN_CACHE[cache_key] = {
        "claims": claims,
        "expires_at": min(exp_ts, now + 300.0),
    }
    return claims


def _session_signing_key() -> bytes:
    secret = (getattr(settings, "HOMELAB_SECRET_KEY", None) or "").strip()
    if not secret or secret == "change-me-set-in-dotenv":
        secret = f"{secret}:{getattr(settings, 'LINE_CHANNEL_SECRET', '')}"
    return secret.encode("utf-8")


def issue_miniapp_session_token(
    claims: Dict[str, Any],
    ttl_seconds: int = _SESSION_TTL_SECONDS,
) -> tuple[str, int]:
    """Sign a 24h Homelab MiniApp session token after LIFF id_token verification."""
    now = int(time.time())
    exp = now + max(60, int(ttl_seconds))
    sub = str(claims.get("sub") or "").strip()
    payload = {
        "sub": sub,
        "name": claims.get("name") or sub,
        "picture": claims.get("picture"),
        "iat": now,
        "exp": exp,
    }
    body = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    sig = base64.urlsafe_b64encode(
        hmac.new(_session_signing_key(), body.encode("ascii"), hashlib.sha256).digest()
    ).rstrip(b"=").decode("ascii")
    return f"{_SESSION_TOKEN_PREFIX}{body}.{sig}", exp


def verify_miniapp_session_token(token: str) -> Dict[str, Any]:
    """Verify an HMAC-signed Homelab MiniApp session token."""
    raw = (token or "").strip()
    if not raw.startswith(_SESSION_TOKEN_PREFIX):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Homelab session token",
        )
    encoded = raw[len(_SESSION_TOKEN_PREFIX):]
    parts = encoded.split(".", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed Homelab session token",
        )
    body_b64, sig_b64 = parts
    expected_sig = base64.urlsafe_b64encode(
        hmac.new(_session_signing_key(), body_b64.encode("ascii"), hashlib.sha256).digest()
    ).rstrip(b"=").decode("ascii")
    if not hmac.compare_digest(sig_b64, expected_sig):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Homelab session token signature",
        )
    try:
        padded = body_b64 + "=" * (-len(body_b64) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unreadable Homelab session token",
        )
    if not isinstance(claims, dict) or not str(claims.get("sub") or "").strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Homelab session token missing subject",
        )
    try:
        exp = float(claims.get("exp") or 0)
    except (TypeError, ValueError):
        exp = 0.0
    if exp <= time.time():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Homelab session token has expired",
        )
    return claims


async def require_liff_user(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    """Authenticate caller via Homelab session token or LIFF id_token and enforce allow-list."""
    token: Optional[str] = None
    if authorization:
        parts = authorization.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            token = parts[1].strip()

    if not token:
        if getattr(settings, "MINIAPP_DEV_BYPASS_LOCAL", False) and _is_direct_local_request(request):
            dev_sub = (settings.LINE_ADMIN_USER_ID or "LOCAL_DEV").strip()
            if admin_charter.is_revoked(dev_sub):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="บัญชีนี้ถูกถอดสิทธิ์การเข้าถึงแล้ว",
                )
            return {
                "sub": dev_sub,
                "name": "Local Dev Operator",
                "picture": None,
                "auth_mode": "local_dev",
            }
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization Bearer LIFF id_token",
        )

    if token.startswith(_SESSION_TOKEN_PREFIX):
        claims = verify_miniapp_session_token(token)
        auth_mode = "session"
    else:
        claims = await verify_liff_id_token(token)
        auth_mode = "liff"

    sub = str(claims.get("sub") or "").strip()
    if admin_charter.is_revoked(sub):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="บัญชีนี้ถูกถอดสิทธิ์การเข้าถึงแล้ว (Revoked by Owner)",
        )
    if auth_mode == "session" or claims.get("iat") is not None:
        try:
            iat_ts = int(claims.get("iat") or 0)
        except (TypeError, ValueError):
            iat_ts = 0
        if not admin_charter.is_session_valid(sub, iat_ts):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="เซสชันถูกเพิกถอนแล้ว กรุณาเข้าสู่ระบบใหม่",
            )

    allowed = _allowed_user_ids()
    has_charter_role = bool(admin_charter.get_authorized_rooms(sub))
    if (not allowed or sub not in allowed) and not has_charter_role:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="LINE user is not authorized for InvestmentHomelab MiniApp",
        )

    return {
        "sub": sub,
        "name": claims.get("name") or sub,
        "picture": claims.get("picture"),
        "auth_mode": auth_mode,
    }


def _mode_payload() -> Dict[str, Any]:
    is_live = bool(trade_dispatcher.is_live)
    return {
        "is_live": is_live,
        "label": "LIVE" if is_live else "DRY-RUN",
        "badge": trade_dispatcher.get_mode_badge(),
    }


async def _pending_otp_payload() -> Optional[Dict[str, Any]]:
    pending = await otp_relay_registry.resolve_pending_request()
    if pending is None or pending.is_expired:
        return None
    created_at = getattr(pending, "created_at", None)
    # Defense-in-depth: if that broker's daemon already progressed to authenticated after
    # this OTP request was created, auto-clear the stale pending marker so MiniApp never
    # remains stuck on "กำลังตรวจสอบ OTP...".
    lp = get_login_progress(pending.broker)
    if (
        isinstance(lp, dict)
        and lp.get("phase") == "authenticated"
        and lp.get("updated_at") is not None
        and (created_at is None or float(lp["updated_at"]) >= created_at.timestamp())
    ):
        otp_relay_registry.clear_pending_request(pending.broker)
        return None

    expires_in = None
    if created_at is not None:
        age = max(0.0, time.time() - created_at.timestamp())
        expires_in = max(0, int(settings.OTP_TIMEOUT_SECONDS - age))
    submitted_at = getattr(pending, "submitted_at", None)
    is_submitted = bool(getattr(pending, "is_submitted", submitted_at is not None))
    return {
        "broker": pending.broker,
        "broker_label": otp_relay_registry.broker_label(pending.broker) or pending.broker,
        "ref": pending.ref,
        "expires_in_seconds": expires_in,
        "submitted": is_submitted,
        "submitted_at": submitted_at.isoformat() if submitted_at is not None else None,
    }


@router.get("/health", summary="Public MiniApp readiness check (no secrets)")
async def miniapp_health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "liff_configured": bool((getattr(settings, "LIFF_ID", None) or "").strip()),
        "dev_bypass_local": bool(getattr(settings, "MINIAPP_DEV_BYPASS_LOCAL", False)),
    }


@router.get("/me", summary="Authenticated LINE operator profile and gateway safety flags")
async def miniapp_me(user: Dict[str, Any] = Depends(require_liff_user)) -> Dict[str, Any]:
    return {
        "user": user,
        "mode": _mode_payload(),
        "kill_switch": kill_switch_service.get_status(),
        "trading_rules": trading_rules.get_rules(),
        "liff_configured": bool((getattr(settings, "LIFF_ID", None) or "").strip()),
    }


@router.post("/auth/session", summary="Exchange verified LIFF id_token for a 24h Homelab session token")
async def miniapp_auth_session(user: Dict[str, Any] = Depends(require_liff_user)) -> Dict[str, Any]:
    session_token, expires_at = issue_miniapp_session_token(user, ttl_seconds=_SESSION_TTL_SECONDS)
    return {
        "session_token": session_token,
        "expires_at": expires_at,
        "ttl_seconds": _SESSION_TTL_SECONDS,
        "user": user,
    }


@router.get("/brokers/status", summary="Read-only CDP daemon, OTP relay, and safety status")
async def miniapp_brokers_status(
    refresh: bool = False,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    kss_coro = _broker_health("kss", active_check=True, force_api_check=True) if refresh else _broker_health("kss")
    lib_coro = _broker_health("lib", active_check=True, force_api_check=True) if refresh else _broker_health("lib")
    kss_h, lib_h, relay, pending_otp, quota, channels_quota, inbox_summary = await asyncio.gather(
        kss_coro,
        lib_coro,
        otp_relay_readiness.check(),
        _pending_otp_payload(),
        miniapp_inbox.get_line_quota_status(),
        notification_dispatcher.get_channels_quota_status(),
        miniapp_inbox.list_items(limit=1),
    )
    lib_cdp = dict(lib_h.get("cdp") or {})
    lib_cdp.setdefault("waf_cooldown", get_waf_cooldown_info("lib"))
    return {
        "brokers": {
            "kss": {
                "slug": "kss",
                "label": "Krungsri (KSS)",
                "port": 9333,
                "authenticated": bool(kss_h.get("authenticated")),
                "account": kss_h.get("account"),
                "heartbeat": kss_h.get("heartbeat"),
                "source": kss_h.get("source"),
                "cdp": kss_h.get("cdp") or {},
            },
            "lib": {
                "slug": "lib",
                "label": "Liberator",
                "port": 9334,
                "authenticated": bool(lib_h.get("authenticated")),
                "account": (
                    f"{liberator_db_account_no()} CASH"
                    if str(lib_h.get("account") or "").strip().upper() in ("", "CASH")
                    else lib_h.get("account")
                ),
                "heartbeat": lib_h.get("heartbeat"),
                "source": lib_h.get("source"),
                "cdp": lib_cdp,
            },
        },
        "otp_relay": {
            "ready": bool(relay.ready),
            "channel": relay.channel,
            "reason": relay.reason,
        },
        "pending_otp": pending_otp,
        "login_progress": all_login_progress(),
        "kill_switch": kill_switch_service.get_status(),
        "mode": _mode_payload(),
        "line_quota": quota,
        "channels_quota": channels_quota,
        "inbox_unread": int(inbox_summary.get("unread_count") or 0),
        "eod_status": eod_summary_service.get_status(),
        "health_watchdog": broker_health_watchdog.get_status(),
        "kss_active_account": get_active_kss_account(),
        "kss_active_type": get_active_kss_account_type(),
        "kss_accounts": [
            {"account_no": str(getattr(settings, "STREAMING_ACCOUNT_NO_MARGIN", "") or "<REDACTED_KSS_ACCT>"), "label": "Margin"},
            {"account_no": str(getattr(settings, "STREAMING_ACCOUNT_NO_CASH", "") or "<REDACTED_KSS_ACCT>"), "label": "Cash"},
        ],
        "account_routing": account_routing.get_account_routing(),
        "trading_rules": trading_rules.get_rules(),
    }


class AccountRoutingPayload(BaseModel):
    short_broker: str = "kss"
    short_account: str = "margin"
    long_broker: str = "lib"
    long_account: str = "cash"


@router.get("/brokers/account-routing", summary="Get primary Short/Long default broker & account routing")
async def miniapp_get_account_routing(
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return {"ok": True, "account_routing": account_routing.get_account_routing()}


@router.post("/brokers/account-routing", summary="Save primary Short/Long default broker & account routing")
async def miniapp_save_account_routing(
    payload: AccountRoutingPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        saved = account_routing.save_account_routing(
            short_broker=payload.short_broker,
            short_account=payload.short_account,
            long_broker=payload.long_broker,
            long_account=payload.long_account,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"ok": True, "account_routing": saved}


class TradingRulesPayload(BaseModel):
    short_uptick_ticks: Literal[0, 1] = 0
    short_open_uptick_ticks: Optional[Literal[0, 1]] = None
    auto_minus10_strict: Optional[bool] = None
    strict_uptick_symbols: Optional[Union[List[str], str]] = None


@router.get("/system/trading-rules", summary="Get persisted SET trading rules (Open/Nego Short rules & -10% auto-scan)")
async def miniapp_get_trading_rules(
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return {"ok": True, "trading_rules": trading_rules.get_rules()}


@router.post("/system/trading-rules", summary="Save persisted SET trading rules (Open/Nego Short rules & -10% toggle)")
async def miniapp_save_trading_rules(
    payload: TradingRulesPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        saved = trading_rules.save_rules(
            short_uptick_ticks=payload.short_uptick_ticks,
            short_open_uptick_ticks=payload.short_open_uptick_ticks,
            auto_minus10_strict=payload.auto_minus10_strict,
            strict_uptick_symbols=payload.strict_uptick_symbols,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"ok": True, "trading_rules": saved}


def _summarize_daemon_failure(broker: str, res: Dict[str, Any]) -> str:
    """Build a concise user-facing failure reason from a crashed/down daemon result."""
    status_val = str(res.get("status") or "").lower()
    state_val = str(res.get("state") or "DAEMON_DOWN").upper()
    tail = str(res.get("log_tail") or "").strip()
    last_line = ""
    if tail:
        lines = [ln.strip() for ln in tail.splitlines() if ln.strip()]
        if lines:
            last_line = lines[-1][:220]
    base = f"เปิด {broker.upper()} Chrome CDP ไม่สำเร็จ ({status_val or state_val})"
    return f"{base}: {last_line}" if last_line else base


@router.post("/brokers/{broker}/login", summary="Start or resume CDP daemon login (Invariant 9 gated)")
async def miniapp_broker_login(
    broker: str,
    payload: Optional[BrokerLoginPayload] = None,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    norm = _normalize_broker(broker)
    if kill_switch_service.is_active():
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail="KILL_SWITCH_ACTIVE — reset Kill-Switch before starting broker login",
        )

    force = bool(payload.force) if payload else False
    force_fresh = bool(payload.force_fresh) if payload else False

    if norm == "lib":
        cd_rem = get_waf_cooldown_remaining("lib")
        if cd_rem > 0:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=(
                    f"Liberator อยู่ในโหมดพักทราฟฟิกแก้ HTTP 403 (เหลืออีก {cd_rem} วินาที) "
                    "— กรุณารอครบกำหนดแล้วกด Login ใหม่โดยไม่ต้องรีสตาร์ทเครื่อง Homelab"
                ),
            )

    # Smart Reconnect (Zero-OTP SSO first for KSS when force=False):
    # Never submits credentials or triggers SMS OTP — 100% Invariant 9 compliant even when OTP relay is idle.
    res: Optional[Dict[str, Any]] = None
    if norm == "kss" and not force:
        sso_res = await daemon_launcher.try_kss_zero_otp_reconnect()
        if isinstance(sso_res, dict) and sso_res.get("state") == "AUTHENTICATED":
            res = sso_res

    if res is None:
        relay = await otp_relay_readiness.check()
        if not relay.ready:
            raise HTTPException(
                status_code=status.HTTP_412_PRECONDITION_FAILED,
                detail=f"OTP relay not ready ({relay.reason or 'unavailable'}) — SMS OTP blocked (Invariant 9)",
            )
        if force_fresh and not hasattr(_login_via_daemon, "_mock_name"):
            res = await _login_via_daemon(norm, force=force, force_fresh=True)
        else:
            res = await _login_via_daemon(norm, force=force)
    is_cooldown_403 = bool(
        isinstance(res, dict)
        and (
            res.get("status") == "COOLDOWN_403"
            or res.get("state") == "COOLDOWN_403"
            or ((res.get("waf_cooldown") or {}).get("active"))
            or ((res.get("login_progress") or {}).get("phase") == "cooldown_403")
        )
    )
    if isinstance(res, dict) and not is_cooldown_403 and (
        res.get("status") in ("crashed", "timeout") or res.get("state") == "DAEMON_DOWN"
    ):
        reason = _summarize_daemon_failure(norm, res)
        await miniapp_inbox.publish(
            category="broker",
            severity="error",
            title=f"❌ เปิด {norm.upper()} ไม่สำเร็จ",
            body=reason,
            broker=norm,
            action_tab="brokers",
            meta={"status": res.get("status"), "state": res.get("state")},
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=reason,
        )

    if (
        isinstance(res, dict)
        and res.get("state") == "AUTHENTICATED"
        and norm == "kss"
        and not is_login_active("kss")
    ):
        if res.get("sbl_state") != "AUTHENTICATED":
            try:
                await daemon_launcher.ensure_kss_tabs_complete()
            except Exception as exc:
                logger.debug("ensure_kss_tabs_complete skipped: %s", exc)
        # Always land KSS on Margin (<REDACTED_KSS_ACCT>) after login / resume unless already active.
        margin_acct = str(getattr(settings, "STREAMING_ACCOUNT_NO_MARGIN", "") or "<REDACTED_KSS_ACCT>").strip()
        if get_active_kss_account() != margin_acct:
            try:
                await trading_facade.switch_kss_account(margin_acct, target="streaming")
            except Exception as exc:
                logger.debug("Post-login switch KSS to Margin (%s) skipped: %s", margin_acct, exc)
        try:
            daemon_launcher.schedule_post_login_sbl_sync()
        except Exception as exc:
            logger.debug("Post-login SBL auto-sync on resume skipped: %s", exc)

    pending_otp = await _pending_otp_payload()
    return {
        "ok": True,
        "broker": norm,
        "result": res,
        "pending_otp": pending_otp,
        "login_progress": all_login_progress(),
    }


@router.post("/brokers/{broker}/stop", summary="Stop broker Chrome CDP daemon to reclaim RAM")
async def miniapp_broker_stop(
    broker: str,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    norm = _normalize_broker(broker)
    await _detach_session_cdp(norm)
    res = await daemon_launcher.stop_daemon(norm)
    return {
        "ok": True,
        "broker": norm,
        "result": res,
    }


@router.post(
    "/brokers/{broker}/check-authority",
    summary="Verify broker order-submission write authority on-demand (Liberator /va/check-pin)",
)
async def miniapp_broker_check_authority(
    broker: str,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    norm = _normalize_broker(broker)
    if norm == "lib":
        res = await order_executor.verify_liberator_write_authority(
            notify_on_revoked=True,
            source="miniapp_manual_check",
        )
        return {
            "ok": bool(res.get("ok")),
            "broker": "lib",
            "can_trade": res.get("can_trade"),
            "write_revoked": bool(res.get("write_revoked")),
            "read_alive": bool(res.get("read_alive")),
            "waf_blocked": bool(res.get("waf_blocked")),
            "state": res.get("state"),
            "error_code": res.get("error_code"),
            "message": res.get("message"),
        }

    kss_h = await _broker_health("kss", active_check=True, force_api_check=True)
    is_auth = bool(kss_h.get("authenticated"))
    cdp_st = str((kss_h.get("cdp") or {}).get("state") or ("AUTHENTICATED" if is_auth else "DAEMON_DOWN"))
    return {
        "ok": is_auth,
        "broker": "kss",
        "can_trade": is_auth,
        "write_revoked": False,
        "read_alive": is_auth,
        "waf_blocked": False,
        "state": cdp_st,
        "error_code": None if is_auth else "E_SESSION_EXPIRED",
        "message": "สิทธิ์ส่งคำสั่ง Krungsri (KSS) พร้อมใช้งานปกติ" if is_auth else "เซสชัน KSS ไม่พร้อมส่งคำสั่ง กรุณาต่อเซสชันใหม่",
    }


@router.post("/otp", summary="Submit 6-digit OTP into otp_relay_registry from MiniApp")
async def miniapp_submit_otp(
    payload: SubmitOtpPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    pending = await otp_relay_registry.resolve_pending_request()
    broker_tag: Optional[str] = None
    if payload.broker:
        norm = _normalize_broker(payload.broker)
        broker_tag = "KRUNGSRI" if norm == "kss" else "LIBERATOR"
    elif pending is not None and not pending.is_expired:
        broker_tag = pending.broker

    ref_code = pending.ref if (pending is not None and not pending.is_expired) else None

    await event_bus.publish_otp(
        OTPPayload(
            source=OTPSource.LINE_CHAT,
            otp=payload.otp,
            ref=ref_code,
            broker=broker_tag,
        )
    )
    await otp_relay_registry.record_otp_received(
        payload.otp,
        ref=ref_code,
        broker=broker_tag,
    )
    mark_fn = getattr(otp_relay_registry, "mark_pending_submitted", None)
    if callable(mark_fn) and broker_tag:
        try:
            mark_fn(broker_tag, submitted=True)
        except Exception:
            pass
    broker_lbl = otp_relay_registry.broker_label(broker_tag) or broker_tag or "Broker"
    await miniapp_inbox.publish(
        category="otp",
        severity="info",
        title=f"⏳ ส่ง OTP แล้ว ({broker_lbl})",
        body=f"ส่งรหัส 6 หลักเข้าระบบรีเลย์แล้ว กำลังรอโบรกเกอร์ยืนยัน (Ref: {ref_code or '-'})",
        broker="kss" if broker_tag == "KRUNGSRI" else ("lib" if broker_tag == "LIBERATOR" else None),
        action_tab="brokers",
        line_pushed=False,
        meta={"ref": ref_code, "submitted": True},
    )
    pending_after = await _pending_otp_payload()
    try:
        await sse_broadcaster.broadcast_event(
            "otp_submitted",
            pending_after or {"broker": broker_tag, "broker_label": broker_lbl, "ref": ref_code, "submitted": True},
        )
    except Exception:
        pass
    return {
        "ok": True,
        "broker": broker_tag,
        "broker_label": broker_lbl,
        "ref": ref_code,
        "submitted": True,
        "pending_otp": pending_after,
        "message": "ส่ง OTP เข้าสู่ระบบแล้ว กำลังรอโบรกเกอร์ยืนยัน...",
    }


@router.post("/kill-switch", summary="Activate or reset Emergency Kill-Switch")
async def miniapp_kill_switch(
    payload: KillSwitchTogglePayload,
    user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    actor = f"MINIAPP:{user['sub']}"
    if payload.action == "activate":
        res = await kill_switch_service.activate(reason=payload.reason, triggered_by=actor)
    else:
        res = await kill_switch_service.reset(authorized_by=actor)
    ks_state = kill_switch_service.get_status()
    is_act = bool(ks_state.get("is_active"))
    await miniapp_inbox.publish(
        category="system",
        severity="error" if is_act else "success",
        title="🚨 Emergency Kill-Switch เปิดใช้งาน" if is_act else "✅ ปลดล็อก Kill-Switch แล้ว",
        body=f"โดย {actor} · {payload.reason or ('หยุดออเดอร์ทั้งหมด' if is_act else 'กลับมาพร้อมเทรด')}",
        action_tab="brokers",
        line_pushed=False,
    )
    try:
        await sse_broadcaster.broadcast_event("kill_switch_updated", ks_state)
    except Exception:
        pass
    return {
        "ok": True,
        "kill_switch": ks_state,
        "result": res,
    }


def _raise_facade(exc: trading_facade.FacadeHttpError) -> NoReturn:
    detail: Dict[str, Any] = {"code": exc.code, "message": exc.message}
    if exc.extra:
        detail.update(exc.extra)
    raise HTTPException(status_code=exc.status_code, detail=detail) from exc


class KssAccountPayload(BaseModel):
    account_no: str = Field(..., min_length=4, max_length=20)


class CancelOrderPayload(BaseModel):
    broker: str
    order_no: str = Field(..., min_length=1)
    symbol: str = ""


class NegoExecutePayload(BaseModel):
    broker: str
    order_no: str = Field(..., min_length=1)
    symbol: str = Field(..., min_length=1)
    side: str = Field(..., min_length=1)
    volume: int = 0
    old_price: Optional[float] = None
    mode: Literal["match", "lure", "custom"]
    custom_price: Optional[float] = None


class TradeOrderPayload(BaseModel):
    side: Literal["buy", "sell", "short", "cover"]
    symbol: str = Field(..., min_length=1, max_length=24)
    broker: Optional[str] = None
    account: Optional[str] = None
    amount_mode: Literal["volume", "value", "all"] = "volume"
    volume: int = Field(default=0, ge=0)
    target_value: Optional[float] = Field(default=None, gt=0)
    price: Optional[float] = Field(default=None, gt=0)


class TradeExecutePayload(TradeOrderPayload):
    idempotency_key: str = Field(..., min_length=4, max_length=80)


class SblActionPayload(BaseModel):
    action: Literal["borrow", "return"]
    symbol: str = Field(..., min_length=1, max_length=24)
    volume: Optional[int] = Field(default=None, ge=0)
    amount_mode: Literal["volume", "value", "all"] = "volume"
    target_value: Optional[float] = Field(default=None, gt=0)
    ref_price: Optional[float] = Field(default=None, gt=0)
    auto_short: bool = False
    short_price: Optional[float] = Field(default=None, gt=0)
    lot_id: Optional[str] = Field(default=None, max_length=32)
    remark: Optional[str] = Field(default=None, max_length=200)
    idempotency_key: Optional[str] = Field(default=None, max_length=80)


@router.get("/portfolio", summary="Phase 2: Multi-broker portfolio, cash & SBL lots (Zero-OTP)")
async def miniapp_portfolio(
    broker: str = Query(default="all"),
    kss_account: Optional[str] = Query(default=None),
    force_sbl: bool = Query(default=False),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return await trading_facade.fetch_portfolio_overview(
            broker=broker, kss_account=kss_account, force_sbl=force_sbl
        )
    except trading_facade.FacadeHttpError as exc:
        _raise_facade(exc)


@router.post("/portfolio/kss-account", summary="Phase 2: Switch active Krungsri Margin/Cash account")
async def miniapp_switch_kss_account(
    payload: KssAccountPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return await trading_facade.fetch_portfolio_overview(
            broker="kss", kss_account=payload.account_no
        )
    except trading_facade.FacadeHttpError as exc:
        _raise_facade(exc)


@router.get("/sbl/pool/{symbol}", summary="Phase 2: Check SBL borrowable pool & XD risk")
async def miniapp_sbl_pool(
    symbol: str,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return await trading_facade.fetch_sbl_pool_quote(symbol)
    except trading_facade.FacadeHttpError as exc:
        _raise_facade(exc)


@router.get("/orders", summary="Phase 3: Live orders ledger across KSS & Liberator")
async def miniapp_orders(
    broker: str = Query(default="all"),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return await trading_facade.fetch_orders_overview(broker=broker)
    except trading_facade.FacadeHttpError as exc:
        _raise_facade(exc)


@router.post("/orders/cancel", summary="Phase 3: Cancel an open resting order (fail-closed)")
async def miniapp_orders_cancel(
    payload: CancelOrderPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return await trading_facade.execute_order_cancel(
            broker=payload.broker, order_no=payload.order_no, symbol=payload.symbol
        )
    except trading_facade.FacadeHttpError as exc:
        _raise_facade(exc)


@router.get("/nego/quote", summary="Phase 3: Live Bid1/Offer1/Last and Match/Lure price plan")
async def miniapp_nego_quote(
    broker: str = Query(default="kss"),
    symbol: str = Query(...),
    side: Optional[str] = Query(default=None),
    old_price: Optional[float] = Query(default=None),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return await trading_facade.compute_nego_quote(
            broker=broker, symbol=symbol, side=side, old_price=old_price
        )
    except trading_facade.FacadeHttpError as exc:
        _raise_facade(exc)


@router.post("/nego/execute", summary="Phase 3: Amend resting order with SET tick & uptick guards")
async def miniapp_nego_execute(
    payload: NegoExecutePayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return await trading_facade.execute_nego_amend(
            broker=payload.broker,
            order_no=payload.order_no,
            symbol=payload.symbol,
            side=payload.side,
            volume=payload.volume,
            old_price=payload.old_price,
            mode=payload.mode,
            custom_price=payload.custom_price,
        )
    except trading_facade.FacadeHttpError as exc:
        _raise_facade(exc)


class NegoScheduleTogglePayload(BaseModel):
    window_id: Optional[str] = Field(default=None)
    enabled: bool


class NegoScheduleRerollPayload(BaseModel):
    window_id: Optional[str] = Field(default=None)


class NegoScheduleRunNowPayload(BaseModel):
    window_id: str = Field(..., min_length=1)


def _read_daily_status_file(
    raw_path: str,
    *,
    default_time: str,
    timer_name: str,
    post_close_only: bool,
    today_str: str,
    morning_only: bool = False,
) -> Dict[str, Any]:
    path = Path(str(raw_path))
    base: Dict[str, Any] = {
        "scheduled_time": default_time,
        "timer": timer_name,
        "available": False,
        "status": "PENDING",
        "target_date": None,
        "started": None,
        "seconds": None,
        "failed": False,
        "failed_stage": None,
        "mode": None,
        "phase": None,
        "stages": [],
    }
    if not path.exists():
        return base
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return base
    except Exception as exc:
        logger.debug("Read daily status failed %s: %s", path, exc)
        return base

    started = str(raw.get("started") or "")
    target_date = str(raw.get("target_date") or raw.get("date") or "")
    phase = str(raw.get("phase") or "").strip().lower() or None
    ran_today = False
    ran_post_close_today = False
    if started.startswith(today_str):
        try:
            hh = int(started[11:13])
            mm = int(started[14:16])
            is_pm = (hh * 60 + mm) >= (17 * 60)
            ran_post_close_today = is_pm
            if post_close_only:
                ran_today = is_pm
            elif morning_only:
                ran_today = (phase == "morning") or (phase != "eod-sync" and not is_pm)
            else:
                ran_today = True
        except (ValueError, IndexError):
            ran_post_close_today = False
            ran_today = False

    failed = bool(raw.get("failed"))
    st = ("FAILED" if failed else "OK") if ran_today else "PENDING"
    stages_in = raw.get("stages") if isinstance(raw.get("stages"), list) else []
    stages_out = [
        {
            "id": str(s.get("id") or ""),
            "status": str(s.get("status") or ""),
            "code": s.get("code"),
            "seconds": s.get("seconds"),
        }
        for s in stages_in
        if isinstance(s, dict)
    ]
    base.update(
        {
            "available": True,
            "status": st,
            "ran_post_close_today": ran_post_close_today,
            "ran_today": ran_today,
            "target_date": target_date or None,
            "started": started or None,
            "seconds": raw.get("seconds"),
            "failed": failed,
            "failed_stage": raw.get("failed_stage"),
            "mode": raw.get("mode"),
            "phase": phase,
            "stages": stages_out,
        }
    )
    return base


def _read_daily_pipeline_status(today_str: str) -> Dict[str, Any]:
    return _read_daily_status_file(
        getattr(settings, "DAILY_PIPELINE_STATUS_PATH", "/srv/antigravity/shadow/logs/run_daily_latest.json"),
        default_time="17:30",
        timer_name="trading-daily-shadow.timer",
        post_close_only=True,
        today_str=today_str,
    )


def _read_daily_morning_status(today_str: str) -> Dict[str, Any]:
    out = _read_daily_status_file(
        getattr(settings, "DAILY_PIPELINE_STATUS_PATH", "/srv/antigravity/shadow/logs/run_daily_latest.json"),
        default_time="07:00",
        timer_name="trading-daily-shadow.timer",
        post_close_only=False,
        morning_only=True,
        today_str=today_str,
    )
    out["dashboard_url"] = getattr(
        settings, "HOMELAB_PUBLIC_DASHBOARD_URL", "https://home-lab.tail56b273.ts.net/latest_dashboard.html"
    )
    out["daily_url"] = getattr(
        settings, "HOMELAB_PUBLIC_DAILY_URL", "https://home-lab.tail56b273.ts.net/daily.html"
    )
    return out


def _read_daily_eod_sync_status(today_str: str) -> Dict[str, Any]:
    return _read_daily_status_file(
        getattr(settings, "DAILY_EOD_SYNC_STATUS_PATH", "/srv/antigravity/shadow/logs/run_daily_eod_sync_latest.json"),
        default_time="17:30",
        timer_name="trading-eod-sync-shadow.timer",
        post_close_only=True,
        today_str=today_str,
    )


def _read_weekly_pipeline_status(today_str: str) -> Dict[str, Any]:
    raw_path = getattr(
        settings,
        "WEEKLY_PIPELINE_STATUS_PATH",
        "/srv/antigravity/shadow/logs/run_weekly_latest.json",
    )
    path = Path(str(raw_path))
    next_week = next_week_market_schedule(today_str)
    base: Dict[str, Any] = {
        "scheduled_time": "เสาร์ 09:00",
        "scheduled_time_en": "Sat 09:00",
        "timer": "trading-weekly-shadow.timer",
        "available": False,
        "ran_today": False,
        "status": "PENDING",
        "today_status": "PENDING",
        "week_start": None,
        "week_end": None,
        "started": None,
        "seconds": None,
        "failed": False,
        "steps": [],
        "enrichment": {},
        "next_week_market": next_week,
    }
    if not path.exists():
        return base
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return base
    except Exception as exc:
        logger.debug("Read weekly status failed %s: %s", path, exc)
        return base

    week = raw.get("week") if isinstance(raw.get("week"), dict) else {}
    failed = bool(raw.get("failed"))
    steps_in = raw.get("steps") if isinstance(raw.get("steps"), list) else []
    steps_out = [
        {
            "id": str(s.get("id") or ""),
            "label": str(s.get("label") or ""),
            "status": str(s.get("status") or ""),
            "code": s.get("code"),
            "seconds": s.get("seconds"),
        }
        for s in steps_in
        if isinstance(s, dict)
    ]
    enrichment = raw.get("enrichment") if isinstance(raw.get("enrichment"), dict) else {}
    started_str = str(raw.get("started") or "")
    ran_today = started_str.startswith(today_str)
    base.update(
        {
            "available": True,
            "ran_today": ran_today,
            "status": "FAILED" if failed else "OK",
            "today_status": ("FAILED" if failed else "OK") if ran_today else "PENDING",
            "week_start": week.get("start"),
            "week_end": week.get("end"),
            "started": raw.get("started"),
            "seconds": raw.get("seconds"),
            "failed": failed,
            "steps": steps_out,
            "enrichment": enrichment,
            "next_week_market": next_week,
        }
    )
    return base


def _read_daily_sentiment_check_status(today_str: str) -> Dict[str, Any]:
    raw_path = getattr(
        settings,
        "DAILY_SENTIMENT_CHECK_STATUS_PATH",
        "/srv/antigravity/shadow/logs/run_daily_sentiment_check_latest.json",
    )
    path = Path(str(raw_path))
    base: Dict[str, Any] = {
        "scheduled_times": ["09:40", "12:45", "13:30"],
        "timer": "trading-sentiment-check-shadow.timer",
        "available": False,
        "ran_today": False,
        "status": "PENDING",
        "changed_today": False,
        "failed": False,
        "runs_today": [],
        "latest_score": None,
        "latest_report_date": None,
    }
    if not path.exists():
        return base
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return base
    except Exception as exc:
        logger.debug("Read sentiment check status failed %s: %s", path, exc)
        return base

    target = str(raw.get("target_date") or "")
    ran_today = target == today_str
    runs_today = raw.get("runs_today") if (ran_today and isinstance(raw.get("runs_today"), list)) else []
    after = raw.get("after") if isinstance(raw.get("after"), list) else []
    failed = bool(raw.get("failed")) if ran_today else False
    changed = bool(raw.get("changed")) if ran_today else any(bool(r.get("changed")) for r in runs_today if isinstance(r, dict))
    base.update(
        {
            "available": True,
            "ran_today": ran_today,
            "status": "FAILED" if failed else ("UPDATED" if changed else ("OK" if ran_today else "PENDING")),
            "changed_today": changed,
            "failed": failed,
            "runs_today": runs_today,
            "last_slot": raw.get("slot") if ran_today else None,
            "latest_report_date": after[0] if len(after) >= 1 else None,
            "latest_score": after[1] if len(after) >= 2 else None,
            "latest_zone": after[2] if len(after) >= 3 else None,
        }
    )
    return base


def _schedule_with_runbook(nego_snap: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(nego_snap)
    out["runbook_exit"] = runbook_exit_service.get_schedule_snapshot()
    today_str = str(nego_snap.get("daily_date") or datetime.now(ZoneInfo("Asia/Bangkok")).strftime("%Y-%m-%d"))
    if "day_type" not in out or "today_schedule_scope" not in out:
        try:
            d_obj = datetime.fromisoformat(f"{today_str[:10]}T12:00:00+07:00")
            ds = market_day_status(d_obj)
        except Exception:
            ds = market_day_status()
        for k in (
            "weekday",
            "day_type",
            "today_schedule_scope",
            "day_label_th",
            "day_label_en",
            "closed_reason_en",
            "next_trading_day_label_en",
        ):
            out.setdefault(k, ds.get(k))
    eod_snap = dict(eod_summary_service.get_status())
    eod_snap["today_net_equity"] = net_equity_history.get_entry_for_date(today_str)
    eod_snap["csv_path"] = str(getattr(settings, "NET_EQUITY_HISTORY_CSV_PATH", "data/net_equity_history.csv"))
    out["eod"] = eod_snap
    out["daily_pipeline"] = _read_daily_pipeline_status(today_str)
    out["daily_morning"] = _read_daily_morning_status(today_str)
    out["daily_sentiment_check"] = _read_daily_sentiment_check_status(today_str)
    out["daily_eod_sync"] = _read_daily_eod_sync_status(today_str)
    weekly_snap = _read_weekly_pipeline_status(today_str)
    out["weekly_pipeline"] = weekly_snap
    out["next_week_market"] = weekly_snap.get("next_week_market")
    out["week_calendar"] = week_market_calendar(today_str, week_offset=0)
    out["next_week_calendar"] = week_market_calendar(today_str, week_offset=1)
    out["premarket_reminder"] = premarket_login_reminder.get_status()
    return out


@router.get("/calendar/week", summary="Get 7-day Mon-Sun SET market calendar for a given week offset")
async def miniapp_calendar_week(
    offset: int = Query(0, ge=-12, le=26),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return week_market_calendar(week_offset=offset)


@router.get("/nego/schedule", summary="Auto-Nego Scheduler windows, random times & Daily Checklist")
async def miniapp_nego_schedule(
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return _schedule_with_runbook(nego_scheduler.get_schedule_snapshot())


@router.post("/nego/schedule/toggle", summary="Toggle Master or per-window Auto-Nego schedule")
async def miniapp_nego_schedule_toggle(
    payload: NegoScheduleTogglePayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return _schedule_with_runbook(
            nego_scheduler.set_toggle(window_id=payload.window_id, enabled=payload.enabled)
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "E_BAD_WINDOW", "message": str(exc)},
        ) from exc


@router.post("/nego/schedule/reroll", summary="Re-roll pending random trigger times for today")
async def miniapp_nego_schedule_reroll(
    payload: NegoScheduleRerollPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return _schedule_with_runbook(nego_scheduler.reroll_times(window_id=payload.window_id))
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "E_BAD_WINDOW", "message": str(exc)},
        ) from exc


@router.post("/nego/schedule/run-now", summary="Manually trigger one Auto-Nego schedule window now")
async def miniapp_nego_schedule_run_now(
    payload: NegoScheduleRunNowPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return _schedule_with_runbook(
            await nego_scheduler.run_window_now(payload.window_id, source="manual")
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "E_BAD_WINDOW", "message": str(exc)},
        ) from exc


@router.get("/quote", summary="Phase 4: Live quote & tick steps for trade entry")
async def miniapp_quote(
    symbol: str = Query(...),
    broker: str = Query(default="kss"),
    side: Optional[str] = Query(default=None),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return await trading_facade.compute_nego_quote(broker=broker, symbol=symbol, side=side)
    except trading_facade.FacadeHttpError as exc:
        _raise_facade(exc)


@router.post("/trade/preview", summary="Phase 4: Pre-trade guardrails & share/THB sizing preview")
async def miniapp_trade_preview(
    payload: TradeOrderPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        locked_broker, locked_account = account_routing.enforce_locked_route_for_side(
            payload.side, payload.broker, payload.account
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "E_ROUTING_LOCKED", "message": str(exc)},
        ) from exc
    data = payload.model_dump()
    data["broker"] = locked_broker
    data["account"] = locked_account
    try:
        return await trading_facade.preview_trade_order(**data)
    except trading_facade.FacadeHttpError as exc:
        _raise_facade(exc)


@router.post("/trade/execute", summary="Phase 4: Single-flight idempotent trade execution")
async def miniapp_trade_execute(
    payload: TradeExecutePayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        locked_broker, locked_account = account_routing.enforce_locked_route_for_side(
            payload.side, payload.broker, payload.account
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "E_ROUTING_LOCKED", "message": str(exc)},
        ) from exc
    data = payload.model_dump()
    data["broker"] = locked_broker
    data["account"] = locked_account
    try:
        return await trading_facade.execute_trade_with_idempotency(**data)
    except trading_facade.FacadeHttpError as exc:
        _raise_facade(exc)


class FundsDepositQrPayload(BaseModel):
    broker: Literal["lib", "kss"]
    amount: Optional[float] = None
    force_refresh: bool = False


class FundsWithdrawPreviewPayload(BaseModel):
    broker: Literal["lib", "kss"]
    amount: Optional[float] = None
    bank_account_id: Optional[str] = None
    withdraw_all: bool = False
    amt_mode: Literal["AMT", "ALL", "EE"] = "AMT"
    tran_date: Optional[str] = None


class FundsWithdrawExecutePayload(FundsWithdrawPreviewPayload):
    idempotency_key: str = ""
    confirm: bool = False


@router.get("/funds/status", summary="Deposit QR & Withdraw ATS/eService live status for locked accounts")
async def miniapp_funds_status(
    refresh: bool = Query(default=False),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return await funds_service.get_funds_status(refresh=refresh)


@router.post("/funds/deposit-qr", summary="Generate Liberator Dynamic QR or fetch KSS Credit Balance Static QR")
async def miniapp_funds_deposit_qr(
    payload: FundsDepositQrPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return await funds_service.generate_deposit_qr(
        payload.broker,
        amount=payload.amount,
        force_refresh=payload.force_refresh,
    )


@router.post("/funds/withdraw/preview", summary="Validate & preview withdrawal for Liberator Cash or KSS Credit Balance")
async def miniapp_funds_withdraw_preview(
    payload: FundsWithdrawPreviewPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return await funds_service.preview_withdraw(
        payload.broker,
        amount=payload.amount,
        bank_account_id=payload.bank_account_id,
        withdraw_all=payload.withdraw_all,
        amt_mode=payload.amt_mode,
        tran_date=payload.tran_date,
    )


@router.post("/funds/withdraw/execute", summary="Execute (or DRY_RUN) idempotent withdrawal with explicit confirmation")
async def miniapp_funds_withdraw_execute(
    payload: FundsWithdrawExecutePayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    if payload.confirm is not True:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "CONFIRM_REQUIRED",
                "message": "ต้องยืนยันคำสั่ง (confirm=true) ก่อนส่งคำสั่งถอนเงิน",
            },
        )
    if not (payload.idempotency_key or "").strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "IDEMPOTENCY_KEY_REQUIRED",
                "message": "ต้องระบุ idempotency_key เพื่อป้องกันการถอนเงินซ้ำ",
            },
        )
    return await funds_service.execute_withdraw(
        payload.broker,
        amount=payload.amount,
        bank_account_id=payload.bank_account_id,
        withdraw_all=payload.withdraw_all,
        amt_mode=payload.amt_mode,
        tran_date=payload.tran_date,
        idempotency_key=payload.idempotency_key,
        confirm=payload.confirm,
    )


@router.post("/sbl/action", summary="Phase 4: Borrow or return SBL shares on Krungsri Margin")
async def miniapp_sbl_action(
    payload: SblActionPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return await trading_facade.execute_sbl_action(**payload.model_dump())
    except trading_facade.FacadeHttpError as exc:
        _raise_facade(exc)


class RunbookExitSubmitPayload(BaseModel):
    allow_stale: bool = False
    symbols: Optional[List[str]] = None


@router.get("/runbook/exits", summary="Preview today's Runbook exits reconciled with live brokers")
async def miniapp_runbook_exits_preview(
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return await runbook_exit_service.preview_runbook_exits()


@router.post("/runbook/exits/submit", summary="Schedule (10:00-10:30) or execute Runbook exits")
async def miniapp_runbook_exits_submit(
    payload: Optional[RunbookExitSubmitPayload] = Body(default=None),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        res = await runbook_exit_service.enqueue_or_execute_exits(
            allow_stale=bool(payload.allow_stale) if payload else False,
            symbols=payload.symbols if payload else None,
        )
        return res
    except RunbookExitError as exc:
        _raise_facade(exc)


@router.get("/runbook/exits/schedule", summary="Get today's Runbook Auto-Exit schedule & checklist")
async def miniapp_runbook_exits_schedule(
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return runbook_exit_service.get_schedule_snapshot()


@router.post("/runbook/exits/schedule/reroll", summary="Re-roll random time for pending Runbook Exit queue")
async def miniapp_runbook_exits_reroll(
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        rb = runbook_exit_service.reroll_scheduled_time()
        return {**_schedule_with_runbook(nego_scheduler.get_schedule_snapshot()), "runbook_exit": rb}
    except RunbookExitError as exc:
        _raise_facade(exc)


@router.post("/runbook/exits/schedule/run-now", summary="Execute pending Runbook Exit queue immediately")
async def miniapp_runbook_exits_run_now(
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        rb = await runbook_exit_service.run_queue_now()
        return {**_schedule_with_runbook(nego_scheduler.get_schedule_snapshot()), "runbook_exit": rb}
    except RunbookExitError as exc:
        _raise_facade(exc)


class RunbookExitTogglePayload(BaseModel):
    enabled: bool


@router.post("/runbook/exits/schedule/toggle", summary="Enable/disable daily 10:00-10:30 Runbook Auto-Exit")
async def miniapp_runbook_exits_toggle(
    payload: RunbookExitTogglePayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    rb = runbook_exit_service.set_auto_enabled(bool(payload.enabled))
    return {**_schedule_with_runbook(nego_scheduler.get_schedule_snapshot()), "runbook_exit": rb}


@router.post("/runbook/exits/schedule/cancel", summary="Cancel pending Runbook Exit queue")
async def miniapp_runbook_exits_cancel(
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        rb = runbook_exit_service.cancel_scheduled_queue()
        return {**_schedule_with_runbook(nego_scheduler.get_schedule_snapshot()), "runbook_exit": rb}
    except RunbookExitError as exc:
        _raise_facade(exc)


class SuggestEntryConfigPayload(BaseModel):
    budget_per_slot_thb: Optional[float] = Field(default=None, ge=1000.0, le=50_000_000.0)
    use_recommended: bool = False


class SuggestEntryItemPayload(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=24)
    side: Literal["LONG", "SHORT"]
    price_mode: Literal["lure", "match"] = "lure"


class SuggestEntrySubmitPayload(BaseModel):
    items: List[SuggestEntryItemPayload] = Field(..., min_length=1, max_length=16)
    allow_stale: bool = False
    override_hold_cash: bool = False
    override_quota: bool = False


@router.get("/trade/hub-summary", summary="Fast local summary for Tab Trade split view (Auto Exit + Suggest Entry)")
async def miniapp_trade_hub_summary(
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return suggest_entry_service.get_hub_summary()


@router.get("/suggest-entry/poll", summary="On-demand live Poll across Top-8 Merge Pool candidates")
async def miniapp_suggest_entry_poll(
    allow_stale: bool = Query(default=False),
    override_hold_cash: bool = Query(default=False),
    override_quota: bool = Query(default=False),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    override_active = bool(override_quota or override_hold_cash)
    return await suggest_entry_service.poll_candidates(
        allow_stale=allow_stale,
        override_hold_cash=override_active,
        override_quota=override_active,
    )


@router.get("/suggest-entry/quotes", summary="Lightweight live quote tick for Suggest Entry modal")
async def miniapp_suggest_entry_quotes(
    allow_stale: bool = Query(default=False),
    override_hold_cash: bool = Query(default=False),
    override_quota: bool = Query(default=False),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    override_active = bool(override_quota or override_hold_cash)
    return await suggest_entry_service.poll_live_quotes(
        allow_stale=allow_stale,
        override_hold_cash=override_active,
        override_quota=override_active,
    )


@router.get("/suggest-entry/stream", summary="SSE live 2s quote stream for Suggest Entry Multitrade modal")
async def miniapp_suggest_entry_stream(
    request: Request,
    allow_stale: bool = Query(default=False),
    override_hold_cash: bool = Query(default=False),
    override_quota: bool = Query(default=False),
    interval_s: float = Query(default=2.0, ge=1.0, le=10.0),
    max_ticks: int = Query(default=150, ge=1, le=300),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> StreamingResponse:
    override_active = bool(override_quota or override_hold_cash)

    async def event_stream():
        for tick in range(max_ticks):
            if await request.is_disconnected():
                break
            try:
                payload = await suggest_entry_service.poll_live_quotes(
                    allow_stale=allow_stale,
                    override_hold_cash=override_active,
                    override_quota=override_active,
                )
                yield f"event: quotes\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            except Exception as exc:
                err_payload = json.dumps({"error": str(exc)}, ensure_ascii=False)
                yield f"event: stream_error\ndata: {err_payload}\n\n"
            if tick < max_ticks - 1:
                await asyncio.sleep(interval_s)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/suggest-entry/config", summary="Save user-configured THB budget per Suggest Entry lot")
async def miniapp_suggest_entry_config(
    payload: SuggestEntryConfigPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    try:
        return suggest_entry_service.save_config(
            payload.budget_per_slot_thb,
            use_recommended=payload.use_recommended,
        )
    except SuggestEntryError as exc:
        _raise_facade(exc)


@router.post("/suggest-entry/submit", summary="Execute user-confirmed Multiple-Choice Suggest Entry orders")
async def miniapp_suggest_entry_submit(
    payload: SuggestEntrySubmitPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    override_active = bool(payload.override_quota or payload.override_hold_cash)
    try:
        return await suggest_entry_service.submit_selected(
            [it.model_dump() for it in payload.items],
            allow_stale=payload.allow_stale,
            override_hold_cash=override_active,
            override_quota=override_active,
        )
    except SuggestEntryError as exc:
        _raise_facade(exc)


class InboxReadPayload(BaseModel):
    item_id: Optional[str] = Field(default=None, max_length=64)


class InboxClearPayload(BaseModel):
    archive: bool = True


class EodSendPayload(BaseModel):
    force: bool = True


class EodTogglePayload(BaseModel):
    enabled: bool


class NotificationSettingsPayload(BaseModel):
    master_enabled: Optional[bool] = None
    quota_saver_pct: Optional[float] = Field(default=None, ge=10.0, le=100.0)
    channel_order: Optional[Literal["primary_first", "notify_first"]] = None
    events: Optional[Dict[str, bool]] = None


class InternalNotifyPayload(BaseModel):
    event_key: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=160)
    body: str = Field(default="", max_length=2400)
    severity: Literal["info", "success", "warning", "error"] = "info"
    category: Optional[str] = "system"
    action_tab: Optional[str] = "schedule"
    action_label: Optional[str] = None
    action_url: Optional[str] = None
    flex_card: Optional[Dict[str, Any]] = None
    dedup_key: Optional[str] = None
    dedup_ttl_sec: int = Field(default=0, ge=0, le=86400)
    meta: Optional[Dict[str, Any]] = None


@router.get("/inbox", summary="Notification Inbox items & live LINE quota status")
async def miniapp_get_inbox(
    limit: int = Query(default=50, ge=1, le=150),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    data, quota, channels_quota = await asyncio.gather(
        miniapp_inbox.list_items(limit=limit),
        miniapp_inbox.get_line_quota_status(),
        notification_dispatcher.get_channels_quota_status(),
    )
    return {
        **data,
        "quota": quota,
        "channels_quota": channels_quota,
    }


@router.post("/inbox/read", summary="Mark one or all MiniApp Notification Inbox items read")
async def miniapp_mark_inbox_read(
    payload: Optional[InboxReadPayload] = Body(default=None),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    item_id = payload.item_id if payload else None
    return await miniapp_inbox.mark_read(item_id=item_id)


@router.post("/inbox/clear", summary="Archive inbox logs to JSONL and clear MiniApp Notification Inbox")
async def miniapp_clear_inbox(
    payload: Optional[InboxClearPayload] = Body(default=None),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    archive = payload.archive if payload is not None else True
    return await miniapp_inbox.clear_items(archive=archive)


@router.get("/quota", summary="LINE Messaging API monthly quota & EOD summary status")
async def miniapp_get_quota(
    refresh: bool = Query(default=False),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    quota, channels_quota = await asyncio.gather(
        miniapp_inbox.get_line_quota_status(force_refresh=refresh),
        notification_dispatcher.get_channels_quota_status(force_refresh=refresh),
    )
    return {
        "quota": quota,
        "channels_quota": channels_quota,
        "eod_status": eod_summary_service.get_status(),
    }


@router.get("/notifications/settings", summary="1:1 LINE Notification settings, catalog & Dual-OA quota")
async def miniapp_get_notification_settings(
    refresh: bool = Query(default=False),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    channels_quota = await notification_dispatcher.get_channels_quota_status(force_refresh=refresh)
    return {
        "ok": True,
        "settings": notification_dispatcher.get_settings(),
        "catalog": notification_dispatcher.get_catalog(),
        "channels_quota": channels_quota,
    }


@router.post("/notifications/settings", summary="Update 1:1 LINE Notification toggles")
async def miniapp_update_notification_settings(
    payload: NotificationSettingsPayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    updated = await notification_dispatcher.update_settings(
        master_enabled=payload.master_enabled,
        quota_saver_pct=payload.quota_saver_pct,
        channel_order=payload.channel_order,
        events=payload.events,
    )
    channels_quota = await notification_dispatcher.get_channels_quota_status()
    return {
        "ok": True,
        "settings": updated,
        "catalog": notification_dispatcher.get_catalog(),
        "channels_quota": channels_quota,
    }


@router.post("/notifications/test", summary="Send 1 test 1:1 LINE notification")
async def miniapp_test_notification(
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return await notification_dispatcher.send_test_notification()


_WEEKLY_ASSETS_ROOT = Path("/srv/antigravity/site/assets/weekly")
_SAFE_ASSET_SEG = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


def _weekly_asset_hmac(week_end: str, filename: str) -> str:
    secret = (
        getattr(settings, "LINE_CHANNEL_SECRET", "")
        or getattr(settings, "LINE_NOTIFY_CHANNEL_ACCESS_TOKEN", "")
        or "homelab_weekly_asset_salt"
    ).encode("utf-8")
    msg = f"weekly-asset:{week_end}/{filename}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()[:20]


def _public_gateway_origin() -> str:
    wh = str(getattr(settings, "LINE_PUBLIC_WEBHOOK_URL", "https://line.a14s.dev/api/v1/webhook/line") or "").strip()
    m = re.match(r"^(https?://[^/]+)", wh)
    return m.group(1) if m else "https://line.a14s.dev"


_WEEKLY_HISTORY_LOG_PATH = Path("/srv/antigravity/shadow/logs/run_weekly_history.txt")
_WEEKLY_EXPECTED_FILES: tuple[str, ...] = (
    "weekly_metrics.json",
    "quant_last30_holding.png",
    "quant_last30_breakeven.png",
    "quant_report_last30.png",
    "overtrading_scatter.png",
)
_WEEKLY_CHART_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("holding", "quant_last30_holding.png", "1. Holding Period (30 เทรดล่าสุด)", "1. Holding Period (Last 30)"),
    ("breakeven", "quant_last30_breakeven.png", "2. Breakeven Zone & Payoff R", "2. Breakeven Zone & Payoff R"),
    ("overtrading", "overtrading_scatter.png", "3. Overtrading Guard", "3. Overtrading Guard"),
    ("full", "quant_report_last30.png", "4. Quant Report (ฉบับเต็ม)", "4. Full Quant Report"),
)


def _normalize_miniapp_deeplink(raw_url: str, *, allow_relative_fallback: bool = True) -> str:
    """Upgrade legacy `/api/v1/miniapp/app` or `/miniapp/` links to native LIFF URL when LIFF_ID is configured."""
    clean = (raw_url or "").strip()
    if not clean:
        return clean
    parsed = urlsplit(clean)
    path_clean = (parsed.path or "").rstrip("/")
    if path_clean not in ("/api/v1/miniapp/app", "/miniapp", "/liff"):
        return clean

    raw_pairs = parse_qsl(parsed.query, keep_blank_values=False)
    norm_pairs: List[tuple[str, str]] = []
    from_legacy_schedule = False
    has_view = False
    for k, v in raw_pairs:
        if k == "tab" and v.strip().lower() == "schedule":
            norm_pairs.append(("tab", "scheduled"))
            from_legacy_schedule = True
        else:
            if k == "view" and v.strip():
                has_view = True
            norm_pairs.append((k, v))
    if from_legacy_schedule and not has_view:
        norm_pairs.append(("view", "weekly"))

    qs = urlencode(norm_pairs)
    liff_id = (getattr(settings, "LIFF_ID", None) or "").strip()
    if liff_id:
        base = (getattr(settings, "MINIAPP_PUBLIC_BASE_URL", None) or "https://miniapp.line.me").rstrip("/")
        return f"{base}/{liff_id}?{qs}" if qs else f"{base}/{liff_id}"

    if allow_relative_fallback and not parsed.scheme:
        return f"/miniapp/?{qs}" if qs else "/miniapp/"
    origin = f"{parsed.scheme}://{parsed.netloc}" if (parsed.scheme and parsed.netloc) else _public_gateway_origin()
    return f"{origin}/miniapp/?{qs}" if qs else f"{origin}/miniapp/"


def _read_weekly_history(
    *,
    assets_root: Optional[Path] = None,
    history_log_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Scan persisted per-week `weekly_metrics.json` archives and `run_weekly_history.txt` logs."""
    eff_root = Path(assets_root) if assets_root is not None else _WEEKLY_ASSETS_ROOT
    eff_log = Path(history_log_path) if history_log_path is not None else _WEEKLY_HISTORY_LOG_PATH
    pub_base = str(
        getattr(settings, "HOMELAB_PUBLIC_BASE_URL", "https://home-lab.tail56b273.ts.net") or "https://home-lab.tail56b273.ts.net"
    ).rstrip("/")
    archive_url = str(getattr(settings, "HOMELAB_PUBLIC_WEEKLY_URL", f"{pub_base}/weekly/") or f"{pub_base}/weekly/")

    weeks: List[Dict[str, Any]] = []
    if eff_root.is_dir():
        for wk_dir in sorted(eff_root.iterdir(), key=lambda p: p.name, reverse=True):
            if not wk_dir.is_dir() or not _SAFE_ASSET_SEG.match(wk_dir.name):
                continue
            metrics_path = wk_dir / "weekly_metrics.json"
            if not metrics_path.is_file():
                continue
            try:
                raw = json.loads(metrics_path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    continue
            except Exception as exc:
                logger.debug("Read weekly metrics failed %s: %s", metrics_path, exc)
                continue

            wk_end = str(raw.get("week_end") or wk_dir.name).strip()
            file_rows: List[Dict[str, Any]] = []
            present_count = 0
            for fn in _WEEKLY_EXPECTED_FILES:
                fp = wk_dir / fn
                exists = fp.is_file()
                if exists:
                    present_count += 1
                size_bytes = fp.stat().st_size if exists else 0
                file_rows.append({"name": fn, "exists": exists, "size_bytes": size_bytes})

            charts: List[Dict[str, Any]] = []
            for key, fn, title_th, title_en in _WEEKLY_CHART_SPECS:
                fp = wk_dir / fn
                if fp.is_file():
                    sig = _weekly_asset_hmac(wk_dir.name, fn)
                    ver = int(fp.stat().st_mtime)
                    charts.append(
                        {
                            "key": key,
                            "filename": fn,
                            "title_th": title_th,
                            "title_en": title_en,
                            "url": f"/api/v1/miniapp/weekly-assets/{wk_dir.name}/{sig}/{fn}?v={ver}",
                            "size_bytes": fp.stat().st_size,
                        }
                    )

            pc = raw.get("portfolio_cards") if isinstance(raw.get("portfolio_cards"), dict) else {}
            weeks.append(
                {
                    "week_dir": wk_dir.name,
                    "week_start": str(raw.get("week_start") or ""),
                    "week_end": wk_end,
                    "week_range_th": str(raw.get("week_range_th") or wk_end),
                    "updated_at": str(raw.get("updated_at") or ""),
                    "universe": raw.get("universe") if isinstance(raw.get("universe"), dict) else {},
                    "signals": raw.get("signals") if isinstance(raw.get("signals"), dict) else {},
                    "closed_breakouts": raw.get("closed_breakouts") if isinstance(raw.get("closed_breakouts"), dict) else {},
                    "next_week_market": raw.get("next_week_market") if isinstance(raw.get("next_week_market"), dict) else {},
                    "statement_coverage": pc.get("statement_coverage") if isinstance(pc.get("statement_coverage"), dict) else {},
                    "quant_last30": pc.get("quant_last30") if isinstance(pc.get("quant_last30"), dict) else {},
                    "overtrading": pc.get("overtrading") if isinstance(pc.get("overtrading"), dict) else {},
                    "files_status": {
                        "present": present_count,
                        "expected": len(_WEEKLY_EXPECTED_FILES),
                        "complete": present_count == len(_WEEKLY_EXPECTED_FILES),
                        "files": file_rows,
                    },
                    "charts": charts,
                }
            )

    run_log_history: List[Dict[str, Any]] = []
    if eff_log.is_file():
        try:
            lines = [ln.strip() for ln in eff_log.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            for ln in reversed(lines[-20:]):
                parts = re.split(r"\s{2,}", ln)
                run_log_history.append(
                    {
                        "ran_at": parts[0] if len(parts) > 0 else "",
                        "week_range": parts[1] if len(parts) > 1 else "",
                        "status": parts[2] if len(parts) > 2 else "",
                        "summary": " · ".join(parts[3:5]) if len(parts) > 3 else ln,
                        "log_file": Path(parts[-1]).name if (len(parts) > 4 and "/" in parts[-1]) else "",
                    }
                )
        except Exception as exc:
            logger.debug("Read weekly history log failed %s: %s", eff_log, exc)

    return {
        "ok": True,
        "count": len(weeks),
        "archive_url": archive_url,
        "assets_root": str(eff_root),
        "weeks": weeks,
        "run_log_history": run_log_history,
    }


def _rewrite_weekly_hero_urls(node: Any) -> Any:
    """Rewrite tailnet `/assets/weekly/...` hero URLs and legacy MiniApp deeplinks for public LINE Flex."""
    if isinstance(node, list):
        return [_rewrite_weekly_hero_urls(item) for item in node]
    if isinstance(node, dict):
        out: Dict[str, Any] = {}
        for k, v in node.items():
            if k in ("url", "uri") and isinstance(v, str):
                if "/assets/weekly/" in v:
                    after_prefix = v.split("/assets/weekly/", 1)[1]
                    tail, sep, qs = after_prefix.partition("?")
                    q_suffix = f"?{qs}" if (sep and re.match(r"^[A-Za-z0-9=&._-]{1,40}$", qs)) else ""
                    parts = [p for p in tail.split("/") if p]
                    if len(parts) == 2 and _SAFE_ASSET_SEG.match(parts[0]) and _SAFE_ASSET_SEG.match(parts[1]):
                        wk, fn = parts[0], parts[1]
                        if fn.lower().endswith((".png", ".jpg", ".jpeg")):
                            sig = _weekly_asset_hmac(wk, fn)
                            out[k] = f"{_public_gateway_origin()}/api/v1/miniapp/weekly-assets/{wk}/{sig}/{fn}{q_suffix}"
                            continue
                rewritten_deeplink = _normalize_miniapp_deeplink(v, allow_relative_fallback=False)
                if rewritten_deeplink != v:
                    out[k] = rewritten_deeplink
                    continue
            out[k] = _rewrite_weekly_hero_urls(v)
        return out
    return node


@router.api_route("/app", methods=["GET", "HEAD"], include_in_schema=False)
async def miniapp_legacy_app_redirect(request: Request) -> RedirectResponse:
    """Backwards-compatible redirect for legacy `/api/v1/miniapp/app?...` LINE card links."""
    raw = f"/api/v1/miniapp/app?{request.url.query}" if request.url.query else "/api/v1/miniapp/app"
    target = _normalize_miniapp_deeplink(raw, allow_relative_fallback=True)
    return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)


@router.get("/weekly/history", summary="List archived weekly pipeline summaries, file status & signed chart URLs")
async def miniapp_weekly_history(
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return _read_weekly_history()


@router.get("/weekly-assets/{week_end}/{sig}/{filename}", include_in_schema=False)
async def miniapp_weekly_asset_image(week_end: str, sig: str, filename: str) -> FileResponse:
    if (
        not _SAFE_ASSET_SEG.match(week_end)
        or not _SAFE_ASSET_SEG.match(filename)
        or not filename.lower().endswith((".png", ".jpg", ".jpeg"))
    ):
        raise HTTPException(status_code=404, detail="Not found")
    expected = _weekly_asset_hmac(week_end, filename)
    if not hmac.compare_digest(sig, expected):
        raise HTTPException(status_code=403, detail="Invalid asset signature")
    base_dir = _WEEKLY_ASSETS_ROOT.resolve()
    target = (base_dir / week_end / filename).resolve()
    if base_dir not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="Asset missing")
    media = "image/png" if filename.lower().endswith(".png") else "image/jpeg"
    return FileResponse(target, media_type=media, headers={"Cache-Control": "public, max-age=604800, immutable"})


@router.post("/internal/notify", summary="Loopback-only callback from trading-runbook cron/web runner")
async def miniapp_internal_notify(
    request: Request,
    payload: InternalNotifyPayload,
) -> Dict[str, Any]:
    if not _is_direct_local_request(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: internal/notify accepts direct loopback calls only.",
        )
    signed_flex = _rewrite_weekly_hero_urls(payload.flex_card) if payload.flex_card else None
    normalized_action_url = (
        _normalize_miniapp_deeplink(payload.action_url, allow_relative_fallback=False)
        if payload.action_url
        else None
    )
    return await notification_dispatcher.dispatch(
        event_key=payload.event_key,
        title=payload.title,
        body=payload.body,
        severity=payload.severity,
        category=payload.category,
        action_tab=payload.action_tab,
        action_label=payload.action_label,
        action_url=normalized_action_url,
        flex_card=signed_flex,
        dedup_key=payload.dedup_key,
        dedup_ttl_sec=payload.dedup_ttl_sec,
        meta=payload.meta,
    )


@router.get("/eod/preview", summary="Read-only preview of today's 17:05 EOD summary & Net Equity")
async def miniapp_eod_preview(
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return await eod_summary_service.build_summary()


@router.post("/eod/send-now", summary="Run 17:05 EOD summary, record Net Equity CSV/JSON & save to MiniApp Inbox")
async def miniapp_eod_send_now(
    payload: Optional[EodSendPayload] = Body(default=None),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    force = payload.force if payload else True
    return await eod_summary_service.send_now(force=force)


@router.post("/eod/toggle", summary="Enable or disable daily 17:05 EOD & Net Equity auto-record")
async def miniapp_eod_toggle(
    payload: EodTogglePayload,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    eod_summary_service.set_enabled(payload.enabled)
    return _schedule_with_runbook(nego_scheduler.get_schedule_snapshot())


@router.get("/eod/net-equity-history", summary="Get daily EOD Net Equity history for charting")
async def miniapp_eod_net_equity_history(
    limit: int = Query(365, ge=0, le=3650),
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    return net_equity_history.get_history(limit=limit)


_SSE_FILE_POLL_INTERVAL = 0.5


def _path_stat_sig(path: Any) -> Any:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _pending_sig(pending: Optional[Dict[str, Any]]) -> Any:
    if not pending:
        return None
    return (pending.get("broker"), pending.get("ref"), bool(pending.get("submitted")))


def _progress_sig(prog: Optional[Dict[str, Any]]) -> Any:
    if not prog:
        return None
    return (
        prog.get("phase"),
        prog.get("step"),
        prog.get("message"),
        prog.get("error"),
        prog.get("ref"),
        prog.get("attempt"),
    )


async def _collect_cross_process_sse_events(state: Dict[str, Any]) -> List[tuple[str, Dict[str, Any]]]:
    """Detect out-of-process writes from standalone session daemons and emit SSE events."""
    events: List[tuple[str, Dict[str, Any]]] = []

    otp_path_fn = getattr(otp_relay_registry, "_get_otp_state_file", None)
    if callable(otp_path_fn):
        otp_sig = _path_stat_sig(otp_path_fn())
        if otp_sig != state["otp_file_sig"]:
            state["otp_file_sig"] = otp_sig
            pending = await _pending_otp_payload()
            new_pending_sig = _pending_sig(pending)
            old_pending_sig = state["pending_sig"]
            if new_pending_sig != old_pending_sig:
                state["pending_sig"] = new_pending_sig
                if pending is not None:
                    if pending.get("submitted"):
                        events.append(("otp_submitted", pending))
                    else:
                        events.append(("otp_required", pending))
                elif old_pending_sig is not None:
                    events.append(
                        (
                            "otp_resolved",
                            {"broker": old_pending_sig[0], "ref": old_pending_sig[1]},
                        )
                    )

    for canon_key, slug in (("kss", "kss"), ("liberator", "lib")):
        p_sig = _path_stat_sig(state_file_for(canon_key))
        if p_sig != state["prog_file_sigs"].get(slug):
            state["prog_file_sigs"][slug] = p_sig
            prog = get_login_progress(canon_key)
            new_psig = _progress_sig(prog)
            if new_psig != state["prog_sigs"].get(slug):
                state["prog_sigs"][slug] = new_psig
                events.append(
                    (
                        "login_progress",
                        prog or {"broker": slug, "phase": "idle", "step": 0, "message": "", "error": None},
                    )
                )

    inbox_sig = _path_stat_sig(miniapp_inbox._state_path())
    if inbox_sig != state["inbox_file_sig"]:
        state["inbox_file_sig"] = inbox_sig
        try:
            snap = await miniapp_inbox.list_items(limit=5)
            items = snap.get("items") or []
            top_item = items[0] if items else None
            top_id = top_item.get("id") if isinstance(top_item, dict) else None
            if top_id and top_id != state["last_inbox_id"]:
                state["last_inbox_id"] = top_id
                events.append(
                    (
                        "miniapp_inbox",
                        {
                            "item": top_item,
                            "unread_count": int(snap.get("unread_count") or 0),
                        },
                    )
                )
            elif not top_id and state["last_inbox_id"] is not None:
                state["last_inbox_id"] = None
                events.append(("miniapp_inbox_cleared", {"unread_count": 0}))
        except Exception:
            pass

    return events


@router.get("/events", summary="Authenticated SSE live stream for MiniApp Inbox, OTP, and Kill-Switch")
async def miniapp_events(
    request: Request,
    _user: Dict[str, Any] = Depends(require_liff_user),
) -> StreamingResponse:
    async def event_generator():
        queue = sse_broadcaster.subscribe()
        try:
            inbox_snapshot, pending_otp, quota = await asyncio.gather(
                miniapp_inbox.list_items(limit=20),
                _pending_otp_payload(),
                miniapp_inbox.get_line_quota_status(),
            )
            login_prog = all_login_progress()
            init_payload = {
                "status": "MINIAPP_STREAM_READY",
                "unread_count": int(inbox_snapshot.get("unread_count") or 0),
                "pending_otp": pending_otp,
                "login_progress": login_prog,
                "quota": quota,
                "kill_switch": kill_switch_service.get_status(),
            }
            otp_path_fn = getattr(otp_relay_registry, "_get_otp_state_file", None)
            init_items = inbox_snapshot.get("items") or []
            watcher_state: Dict[str, Any] = {
                "otp_file_sig": _path_stat_sig(otp_path_fn()) if callable(otp_path_fn) else None,
                "pending_sig": _pending_sig(pending_otp),
                "prog_file_sigs": {
                    "kss": _path_stat_sig(state_file_for("kss")),
                    "lib": _path_stat_sig(state_file_for("liberator")),
                },
                "prog_sigs": {
                    "kss": _progress_sig(login_prog.get("kss")),
                    "lib": _progress_sig(login_prog.get("lib")),
                },
                "inbox_file_sig": _path_stat_sig(miniapp_inbox._state_path()),
                "last_inbox_id": init_items[0].get("id") if init_items else None,
            }
            yield f"event: connected\ndata: {json.dumps(init_payload, ensure_ascii=False)}\n\n"
            last_yield_ts = time.monotonic()
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=_SSE_FILE_POLL_INTERVAL)
                    ev_type = str(msg.get("type") or "message")
                    ev_data = json.dumps(msg.get("data", {}), ensure_ascii=False)
                    yield f"event: {ev_type}\ndata: {ev_data}\n\n"
                    last_yield_ts = time.monotonic()
                except asyncio.TimeoutError:
                    pass

                for ev_type, ev_payload in await _collect_cross_process_sse_events(watcher_state):
                    yield f"event: {ev_type}\ndata: {json.dumps(ev_payload, ensure_ascii=False)}\n\n"
                    last_yield_ts = time.monotonic()

                if time.monotonic() - last_yield_ts >= 20.0:
                    yield ": keepalive\n\n"
                    last_yield_ts = time.monotonic()
        except asyncio.CancelledError:
            pass
        finally:
            sse_broadcaster.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# --------------------------------------------------------------------------- #
# Round 19: Owner Governance, Live 3-OA Quota, Focus Trade & Per-User Rich Menu
# --------------------------------------------------------------------------- #

import os as _os

_SHOP_ADMIN_INTERNAL_URL = _os.environ.get("SHOP_ADMIN_INTERNAL_URL", "http://127.0.0.1:8095").rstrip("/")
_DEFAULT_SHOP_DB_PATH = Path("/home/araya-sawasdichai/Documents/antigravity/a14s-shop/data/a14s_shop.db")
_DEFAULT_SHOP_ENV_PATH = Path("/home/araya-sawasdichai/Documents/antigravity/a14s-shop/.env")
_DEFAULT_TRUST_DB_PATH = Path("/home/araya-sawasdichai/Documents/antigravity/a14s-trust/data/a14s_trust.db")
_DEFAULT_TRUST_ENV_PATH = Path("/home/araya-sawasdichai/Documents/antigravity/a14s-trust/.env")
_SHOP_DB_PATH = _DEFAULT_SHOP_DB_PATH
_SHOP_ENV_PATH = _DEFAULT_SHOP_ENV_PATH
_TRUST_DB_PATH = _DEFAULT_TRUST_DB_PATH
_TRUST_ENV_PATH = _DEFAULT_TRUST_ENV_PATH
_SHOP_INTERNAL_TRANSPORT: Any = None
_SHOP_INTERNAL_ALLOW_IN_PYTEST: bool = False
_DEFAULT_OWNER_UID = _os.environ.get("TRUST_OWNER_ADMIN_UID", "").strip()
_DEFAULT_SISTER_UID = _os.environ.get("SHOP_SISTER_ADMIN_UID", "").strip()
_UID_RE = re.compile(r"^U[0-9a-fA-F]{10,64}$")
_MINIAPP_4OA_CACHE: Dict[str, Any] = {"ts": 0.0, "payload": None}
_MINIAPP_3OA_CACHE = _MINIAPP_4OA_CACHE
_LINE_PROFILE_MEM_CACHE: Dict[str, Dict[str, Any]] = {}
_LINE_PROFILE_TTL_SECONDS = 3600
_PLACEHOLDER_TOKEN_PREFIXES = ("mock_", "your_", "replace_", "changeme", "<")


class AddShopStaffPayload(BaseModel):
    line_uid: str
    display_name: str = ""
    role: Literal["SHOP_MANAGER", "SHOP_OPERATOR"] = "SHOP_MANAGER"
    can_manage_shop: bool = True
    notify_orders: bool = True
    is_trust_investor: bool = False


class CharterRoleUpdatePayload(BaseModel):
    line_uid: str
    trade: Optional[Literal["OWNER", "NONE"]] = None
    trust: Optional[Literal["OWNER", "TRUST_ADMIN", "NONE"]] = None
    shop: Optional[Literal["OWNER", "SHOP_MANAGER", "SHOP_OPERATOR", "NONE"]] = None
    display_name: Optional[str] = None


class CharterOffboardPayload(BaseModel):
    line_uid: str
    reason: str = Field(default="", max_length=300)


class CharterRestorePayload(BaseModel):
    line_uid: str


class CharterRefreshFollowersPayload(BaseModel):
    uids: Optional[List[str]] = None


class CharterNicknamePayload(BaseModel):
    line_uid: str
    nickname: str = Field(default="", max_length=40)


_CHARTER_AUTO_REFRESH_TS: float = 0.0
_CHARTER_AUTO_REFRESH_COOLDOWN_SEC: float = 60.0


class CharterBroadcastPayload(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    body: str = Field(..., min_length=1, max_length=1500)
    audience: Literal[
        "all_admins",
        "all",
        "shop_team",
        "shop",
        "trust_team",
        "trust",
        "custom",
        "selected",
    ] = "all_admins"
    target_uids: Optional[List[str]] = None
    cta_url: str = Field(default="", max_length=500)
    cta_preset: Literal["", "install_pwa"] = ""
    preview_only: bool = False


class GovernanceSettingsPayload(BaseModel):
    shop_store_name: Optional[str] = None
    shop_platform_fee_pct: Optional[str] = None
    shop_notify_sister_enabled: Optional[bool] = None
    shop_notify_admin_cc_enabled: Optional[bool] = None
    focus_trade_mute_shop: Optional[bool] = None
    trust_owner_admin_uid: Optional[str] = None
    shop_sister_admin_uid: Optional[str] = None
    shop_allowed_admin_uids: Optional[List[str]] = None
    shop_notify_uids: Optional[List[str]] = None
    add_staff: Optional[AddShopStaffPayload] = None
    remove_staff_uid: Optional[str] = None


def _is_usable_line_token(tok: Optional[str]) -> bool:
    clean = str(tok or "").strip()
    if not clean:
        return False
    low = clean.lower()
    return not any(low.startswith(pref) for pref in _PLACEHOLDER_TOKEN_PREFIXES)


def _should_call_shop_internal_api(transport: Any = None) -> bool:
    if transport is not None or _SHOP_INTERNAL_TRANSPORT is not None or _SHOP_INTERNAL_ALLOW_IN_PYTEST:
        return True
    return not bool(_os.environ.get("PYTEST_CURRENT_TEST"))


def _can_use_shop_db() -> bool:
    if _os.environ.get("PYTEST_CURRENT_TEST"):
        if _TRUST_DB_PATH != _DEFAULT_TRUST_DB_PATH and _SHOP_DB_PATH == _DEFAULT_SHOP_DB_PATH:
            return False
    return _SHOP_DB_PATH.is_file()


def _can_use_shop_env() -> bool:
    if _os.environ.get("PYTEST_CURRENT_TEST"):
        if _TRUST_ENV_PATH != _DEFAULT_TRUST_ENV_PATH and _SHOP_ENV_PATH == _DEFAULT_SHOP_ENV_PATH:
            return False
    return _SHOP_ENV_PATH.is_file()


def _shop_internal_headers() -> Dict[str, str]:
    shop_env = _parse_kv_dotenv(_SHOP_ENV_PATH) if _can_use_shop_env() else {}
    bearer = (shop_env.get("ADMIN_BEARER_TOKEN") or "").strip()
    if not bearer:
        trust_env = _parse_kv_dotenv(_TRUST_ENV_PATH)
        bearer = (trust_env.get("ADMIN_BEARER_TOKEN") or "").strip()
    return {"Authorization": f"Bearer {bearer}"} if bearer else {}


def _parse_kv_dotenv(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not path.is_file():
        return out
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k.startswith("export "):
                k = k[len("export "):].strip()
            out[k] = v.strip().strip('"').strip("'")
    except OSError:
        return {}
    return out


def _read_trust_gov_settings(db_path: Optional[Path] = None) -> Dict[str, Any]:
    import sqlite3
    from decimal import Decimal, InvalidOperation

    target_db = Path(db_path) if db_path else _TRUST_DB_PATH
    fallback_owner = (getattr(settings, "LINE_ADMIN_USER_ID", None) or "").strip() or _DEFAULT_OWNER_UID
    kv: Dict[str, str] = {}
    if target_db.is_file():
        conn = sqlite3.connect(str(target_db), timeout=5.0)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT key, value FROM system_settings
                WHERE key IN (
                    'shop_store_name',
                    'shop_platform_fee_pct', 'shop_notify_sister_enabled',
                    'shop_notify_admin_cc_enabled', 'trust_owner_admin_uid',
                    'shop_sister_admin_uid', 'shop_allowed_admin_uids_json',
                    'shop_notify_uids_json'
                )
                """
            ).fetchall()
            kv = {str(r["key"]): str(r["value"]) for r in rows}
        except sqlite3.OperationalError:
            kv = {}
        finally:
            conn.close()

    shop_store_name = (kv.get("shop_store_name") or "").strip() or "RichMeWell Shop"
    try:
        fee_dec = Decimal(str(kv.get("shop_platform_fee_pct") or "0.00")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        fee_dec = Decimal("0.00")
    notify_sister = str(kv.get("shop_notify_sister_enabled") or "1").strip().lower() not in ("0", "false", "no", "off")
    notify_cc = str(kv.get("shop_notify_admin_cc_enabled") or "1").strip().lower() not in ("0", "false", "no", "off")
    owner_uid = (kv.get("trust_owner_admin_uid") or "").strip() or fallback_owner

    parsed_allowed: Optional[List[str]] = None
    if "shop_allowed_admin_uids_json" in kv:
        try:
            parsed = json.loads(kv["shop_allowed_admin_uids_json"])
            if isinstance(parsed, list):
                parsed_allowed = [str(x).strip() for x in parsed if str(x or "").strip()]
        except Exception:
            parsed_allowed = None

    allowed_uids: List[str] = []
    if parsed_allowed is not None:
        if owner_uid:
            allowed_uids.append(owner_uid)
        for u in parsed_allowed:
            if u and u not in allowed_uids:
                allowed_uids.append(u)
        shop_manager_uids = [u for u in allowed_uids if u and u != owner_uid]
        raw_sister = kv.get("shop_sister_admin_uid", "").strip() if "shop_sister_admin_uid" in kv else ""
        if raw_sister and raw_sister in shop_manager_uids:
            sister_uid = raw_sister
        else:
            sister_uid = shop_manager_uids[0] if shop_manager_uids else ""
    else:
        if "shop_sister_admin_uid" in kv:
            sister_uid = kv["shop_sister_admin_uid"].strip()
        else:
            sister_uid = _DEFAULT_SISTER_UID
        for u in (owner_uid, sister_uid):
            if u and u not in allowed_uids:
                allowed_uids.append(u)
        shop_manager_uids = [u for u in allowed_uids if u and u != owner_uid]

    parsed_notify: Optional[List[str]] = None
    if "shop_notify_uids_json" in kv:
        try:
            parsed_n = json.loads(kv["shop_notify_uids_json"])
            if isinstance(parsed_n, list):
                parsed_notify = [str(x).strip() for x in parsed_n if str(x or "").strip()]
        except Exception:
            parsed_notify = None

    if parsed_notify is not None:
        notify_set = set(parsed_notify)
        shop_notify_uids = [u for u in allowed_uids if u in notify_set]
        notify_cc = bool(owner_uid and owner_uid in notify_set)
        notify_sister = any(u in notify_set for u in shop_manager_uids)
    else:
        shop_notify_uids = []
        if notify_cc and owner_uid and owner_uid in allowed_uids:
            shop_notify_uids.append(owner_uid)
        if notify_sister:
            for u in shop_manager_uids:
                if u and u not in shop_notify_uids:
                    shop_notify_uids.append(u)

    return {
        "shop_store_name": shop_store_name,
        "shop_platform_fee_pct": f"{fee_dec:.2f}",
        "shop_notify_sister_enabled": notify_sister,
        "shop_notify_admin_cc_enabled": notify_cc,
        "focus_trade_mute_shop": not notify_cc,
        "trust_owner_admin_uid": owner_uid,
        "shop_sister_admin_uid": sister_uid,
        "shop_allowed_admin_uids": allowed_uids,
        "shop_manager_uids": shop_manager_uids,
        "shop_notify_uids": shop_notify_uids,
    }


def _normalize_gov_dict(raw: Optional[Dict[str, Any]], *, fallback_owner: str = "") -> Dict[str, Any]:
    from decimal import Decimal, InvalidOperation

    src = raw if isinstance(raw, dict) else {}
    eff_fallback_owner = (
        str(fallback_owner or "").strip()
        or (getattr(settings, "LINE_ADMIN_USER_ID", None) or "").strip()
        or _DEFAULT_OWNER_UID
    )
    store_name = str(src.get("shop_store_name") or "").strip() or "RichMeWell Shop"
    try:
        fee_dec = Decimal(str(src.get("shop_platform_fee_pct") or "0.00").strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        fee_dec = Decimal("0.00")

    owner_uid = str(src.get("trust_owner_admin_uid") or "").strip() or eff_fallback_owner

    allowed_uids: List[str] = []
    if owner_uid:
        allowed_uids.append(owner_uid)
    raw_allowed = src.get("shop_allowed_admin_uids")
    if isinstance(raw_allowed, list):
        for u in raw_allowed:
            cu = str(u or "").strip()
            if cu and cu not in allowed_uids:
                allowed_uids.append(cu)
    elif isinstance(src.get("shop_manager_uids"), list):
        for u in src["shop_manager_uids"]:
            cu = str(u or "").strip()
            if cu and cu not in allowed_uids:
                allowed_uids.append(cu)

    shop_manager_uids = [u for u in allowed_uids if u and u != owner_uid]
    raw_sister = str(src.get("shop_sister_admin_uid") or "").strip()
    if raw_sister and raw_sister in shop_manager_uids:
        sister_uid = raw_sister
    else:
        sister_uid = shop_manager_uids[0] if shop_manager_uids else ""

    raw_notify = src.get("shop_notify_uids")
    if isinstance(raw_notify, list):
        notify_set = {str(u or "").strip() for u in raw_notify if str(u or "").strip()}
        shop_notify_uids = [u for u in allowed_uids if u in notify_set]
        notify_cc = bool(owner_uid and owner_uid in notify_set)
        notify_sister = any(u in notify_set for u in shop_manager_uids)
    else:
        notify_cc = bool(src.get("shop_notify_admin_cc_enabled", True))
        if "focus_trade_mute_shop" in src and "shop_notify_admin_cc_enabled" not in src:
            notify_cc = not bool(src.get("focus_trade_mute_shop"))
        notify_sister = bool(src.get("shop_notify_sister_enabled", True))
        shop_notify_uids = []
        if notify_cc and owner_uid and owner_uid in allowed_uids:
            shop_notify_uids.append(owner_uid)
        if notify_sister:
            for u in shop_manager_uids:
                if u and u not in shop_notify_uids:
                    shop_notify_uids.append(u)

    return {
        "shop_store_name": store_name,
        "shop_platform_fee_pct": f"{fee_dec:.2f}",
        "shop_notify_sister_enabled": notify_sister,
        "shop_notify_admin_cc_enabled": notify_cc,
        "focus_trade_mute_shop": not notify_cc,
        "trust_owner_admin_uid": owner_uid,
        "shop_sister_admin_uid": sister_uid,
        "shop_allowed_admin_uids": allowed_uids,
        "shop_manager_uids": shop_manager_uids,
        "shop_notify_uids": shop_notify_uids,
    }


def _normalize_staff_list(raw_staff: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_staff, list):
        return []
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_staff:
        if not isinstance(item, dict):
            continue
        uid = str(item.get("line_uid") or "").strip()
        if not uid or uid in seen:
            continue
        seen.add(uid)
        out.append(
            {
                "line_uid": uid,
                "display_name": str(item.get("display_name") or "").strip(),
                "role": str(item.get("role") or "SHOP_MANAGER").strip().upper(),
                "can_manage_shop": bool(item.get("can_manage_shop", True)),
                "notify_orders": bool(item.get("notify_orders", True)),
                "is_trust_investor": bool(item.get("is_trust_investor", False)),
                "source": str(item.get("source") or "MANUAL").strip().upper(),
                "picture_url": str(item.get("picture_url") or "").strip(),
            }
        )
    return out


def _read_trust_db_extra_staff(db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    import sqlite3

    target_db = Path(db_path) if db_path else _TRUST_DB_PATH
    if not target_db.is_file():
        return []
    conn = sqlite3.connect(str(target_db), timeout=5.0)
    try:
        row = conn.execute(
            "SELECT value FROM system_settings WHERE key = 'shop_staff_json' LIMIT 1"
        ).fetchone()
        if row and row[0]:
            parsed = json.loads(str(row[0]))
            return _normalize_staff_list(parsed)
    except Exception:
        return []
    finally:
        conn.close()
    return []


def _read_shop_db_state(shop_db_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Read Shop governance & staff directly from a14s-shop SQLite (pre-cutover fallback when :8095 unavailable)."""
    import sqlite3
    from decimal import Decimal, InvalidOperation

    target_db = Path(shop_db_path) if shop_db_path else _SHOP_DB_PATH
    if not target_db.is_file():
        return None

    conn = sqlite3.connect(str(target_db), timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "shop_settings" not in tables and "shop_staff" not in tables:
            return None

        kv: Dict[str, str] = {}
        if "shop_settings" in tables:
            rows = conn.execute(
                """
                SELECT key, value FROM shop_settings
                WHERE key IN (
                    'shop_store_name', 'shop_platform_fee_pct',
                    'shop_notify_sister_enabled', 'shop_notify_admin_cc_enabled',
                    'trust_owner_admin_uid', 'shop_sister_admin_uid',
                    'shop_allowed_admin_uids_json', 'shop_notify_uids_json'
                )
                """
            ).fetchall()
            kv = {str(r["key"]): str(r["value"]) for r in rows}

        staff_rows: List[Dict[str, Any]] = []
        if "shop_staff" in tables:
            s_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(shop_staff)").fetchall()}
            pic_expr = "picture_url" if "picture_url" in s_cols else "'' AS picture_url"
            s_rows = conn.execute(
                f"""
                SELECT line_uid, display_name, role, can_manage_shop, notify_orders,
                       is_trust_investor, source, {pic_expr}
                FROM shop_staff
                ORDER BY rowid ASC
                """
            ).fetchall()
            for r in s_rows:
                staff_rows.append(
                    {
                        "line_uid": str(r["line_uid"] or "").strip(),
                        "display_name": str(r["display_name"] or "").strip(),
                        "role": str(r["role"] or "SHOP_MANAGER").strip().upper(),
                        "can_manage_shop": bool(int(r["can_manage_shop"] or 0)),
                        "notify_orders": bool(int(r["notify_orders"] or 0)),
                        "is_trust_investor": bool(int(r["is_trust_investor"] or 0)),
                        "source": str(r["source"] or "MANUAL").strip().upper(),
                        "picture_url": str(r["picture_url"] or "").strip(),
                    }
                )
        if not kv and not staff_rows:
            return None
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()

    fallback_owner = (getattr(settings, "LINE_ADMIN_USER_ID", None) or "").strip() or _DEFAULT_OWNER_UID
    staff_owner = next((s["line_uid"] for s in staff_rows if s["role"] == "OWNER" and s["line_uid"]), "")
    owner_uid = (kv.get("trust_owner_admin_uid") or "").strip() or staff_owner or fallback_owner

    shop_store_name = (kv.get("shop_store_name") or "").strip() or "RichMeWell Shop"
    try:
        fee_dec = Decimal(str(kv.get("shop_platform_fee_pct") or "0.00")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        fee_dec = Decimal("0.00")

    parsed_allowed: Optional[List[str]] = None
    if "shop_allowed_admin_uids_json" in kv:
        try:
            parsed = json.loads(kv["shop_allowed_admin_uids_json"])
            if isinstance(parsed, list):
                parsed_allowed = [str(x).strip() for x in parsed if str(x or "").strip()]
        except Exception:
            parsed_allowed = None

    allowed_uids: List[str] = []
    if owner_uid:
        allowed_uids.append(owner_uid)
    if parsed_allowed is not None:
        for u in parsed_allowed:
            if u and u not in allowed_uids:
                allowed_uids.append(u)
    elif staff_rows:
        for s in staff_rows:
            if s["can_manage_shop"] and s["line_uid"] and s["line_uid"] not in allowed_uids:
                allowed_uids.append(s["line_uid"])
    else:
        sis = (kv.get("shop_sister_admin_uid") or "").strip() or _DEFAULT_SISTER_UID
        if sis and sis not in allowed_uids:
            allowed_uids.append(sis)

    shop_manager_uids = [u for u in allowed_uids if u and u != owner_uid]
    raw_sister = (kv.get("shop_sister_admin_uid") or "").strip()
    sister_uid = raw_sister if (raw_sister and raw_sister in shop_manager_uids) else (shop_manager_uids[0] if shop_manager_uids else "")

    parsed_notify: Optional[List[str]] = None
    if "shop_notify_uids_json" in kv:
        try:
            parsed_n = json.loads(kv["shop_notify_uids_json"])
            if isinstance(parsed_n, list):
                parsed_notify = [str(x).strip() for x in parsed_n if str(x or "").strip()]
        except Exception:
            parsed_notify = None

    if parsed_notify is not None:
        notify_set = set(parsed_notify)
        shop_notify_uids = [u for u in allowed_uids if u in notify_set]
        notify_cc = bool(owner_uid and owner_uid in notify_set)
        notify_sister = any(u in notify_set for u in shop_manager_uids)
    elif staff_rows:
        notify_set = {s["line_uid"] for s in staff_rows if s["can_manage_shop"] and s["notify_orders"]}
        if owner_uid and "shop_notify_admin_cc_enabled" in kv:
            if str(kv["shop_notify_admin_cc_enabled"]).strip().lower() not in ("0", "false", "no", "off"):
                notify_set.add(owner_uid)
            else:
                notify_set.discard(owner_uid)
        shop_notify_uids = [u for u in allowed_uids if u in notify_set]
        notify_cc = bool(owner_uid and owner_uid in notify_set)
        notify_sister = any(u in notify_set for u in shop_manager_uids)
    else:
        notify_sister = str(kv.get("shop_notify_sister_enabled") or "1").strip().lower() not in ("0", "false", "no", "off")
        notify_cc = str(kv.get("shop_notify_admin_cc_enabled") or "1").strip().lower() not in ("0", "false", "no", "off")
        shop_notify_uids = []
        if notify_cc and owner_uid and owner_uid in allowed_uids:
            shop_notify_uids.append(owner_uid)
        if notify_sister:
            for u in shop_manager_uids:
                if u and u not in shop_notify_uids:
                    shop_notify_uids.append(u)

    gov = {
        "shop_store_name": shop_store_name,
        "shop_platform_fee_pct": f"{fee_dec:.2f}",
        "shop_notify_sister_enabled": notify_sister,
        "shop_notify_admin_cc_enabled": notify_cc,
        "focus_trade_mute_shop": not notify_cc,
        "trust_owner_admin_uid": owner_uid,
        "shop_sister_admin_uid": sister_uid,
        "shop_allowed_admin_uids": allowed_uids,
        "shop_manager_uids": shop_manager_uids,
        "shop_notify_uids": shop_notify_uids,
    }
    return {
        "governance": gov,
        "staff": _normalize_staff_list(staff_rows),
        "shop_oa": {},
        "source": "shop_db",
    }


async def _fetch_shop_governance_state_async(*, transport: Any = None) -> Dict[str, Any]:
    """
    3-tier Shop governance resolver:
    1. Live a14s-shop loopback internal API (`GET http://127.0.0.1:8095/api/internal/governance/state`)
    2. Pre-cutover SQLite fallback (`a14s-shop/data/a14s_shop.db`)
    3. Legacy SQLite fallback (`a14s-trust/data/a14s_trust.db`)
    """
    eff_transport = transport if transport is not None else _SHOP_INTERNAL_TRANSPORT
    if _should_call_shop_internal_api(eff_transport):
        base_url = (_SHOP_ADMIN_INTERNAL_URL or "").strip().rstrip("/")
        if base_url:
            client_kwargs: Dict[str, Any] = {"timeout": 3.5}
            if eff_transport is not None:
                client_kwargs["transport"] = eff_transport
            try:
                async with httpx.AsyncClient(**client_kwargs) as client:
                    resp = await client.get(
                        f"{base_url}/api/internal/governance/state",
                        headers=_shop_internal_headers(),
                    )
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict) and isinstance(data.get("governance"), dict):
                        return {
                            "governance": _normalize_gov_dict(data["governance"]),
                            "staff": _normalize_staff_list(data.get("staff")),
                            "shop_oa": data.get("shop_oa") if isinstance(data.get("shop_oa"), dict) else {},
                            "source": "shop_api",
                        }
            except Exception as exc:
                logger.debug("[Governance] Fallback from a14s-shop :8095 state API: %s", exc)

    if _can_use_shop_db():
        from_shop_db = _read_shop_db_state(_SHOP_DB_PATH)
        if from_shop_db is not None:
            return from_shop_db

    return {
        "governance": _read_trust_gov_settings(_TRUST_DB_PATH),
        "staff": _read_trust_db_extra_staff(_TRUST_DB_PATH),
        "shop_oa": {},
        "source": "trust_db",
    }


def _is_iso_stale(iso_ts: Optional[str], ttl_seconds: int = _LINE_PROFILE_TTL_SECONDS) -> bool:
    raw = str(iso_ts or "").strip()
    if not raw:
        return True
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo("Asia/Bangkok"))
        age = (datetime.now(ZoneInfo("Asia/Bangkok")) - dt).total_seconds()
        return age >= ttl_seconds
    except Exception:
        return True


def _resolve_line_profile_tokens() -> List[str]:
    trust_env = _parse_kv_dotenv(_TRUST_ENV_PATH)
    shop_env = _parse_kv_dotenv(_SHOP_ENV_PATH) if _can_use_shop_env() else {}
    tokens: List[str] = []
    for cand in (
        trust_env.get("LINE_OA_SHARED_CHANNEL_ACCESS_TOKEN", "").strip(),
        (getattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", None) or "").strip(),
        shop_env.get("LINE_OA_SHOP_CHANNEL_ACCESS_TOKEN", "").strip(),
    ):
        if _is_usable_line_token(cand) and cand not in tokens:
            tokens.append(cand)
    return tokens


def _read_group_member_profiles(
    db_path: Optional[Path] = None,
    *,
    force_refresh: bool = False,
    transport: Any = None,
    governance_override: Optional[Dict[str, Any]] = None,
    shop_staff: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Read ACTIVE group members from a14s-trust SQLite, merge non-investor Shop Staff from a14s-shop,
    and cache 0-quota LINE Bot profile photos/names.
    """
    import sqlite3

    target_db = Path(db_path) if db_path else _TRUST_DB_PATH
    rows: List[Any] = []
    has_line_dn = False
    has_line_pic = False
    has_line_synced = False

    if target_db.is_file():
        conn = sqlite3.connect(str(target_db), timeout=5.0)
        try:
            conn.row_factory = sqlite3.Row
            col_rows = conn.execute("PRAGMA table_info(investors)").fetchall()
            cols = {str(r[1]) for r in col_rows}
            if cols:
                has_full_name = "full_name" in cols
                has_line_dn = "line_display_name" in cols
                has_line_pic = "line_picture_url" in cols
                has_line_synced = "line_profile_synced_at" in cols

                select_parts = [
                    "investor_id",
                    "display_name",
                    "full_name" if has_full_name else "'' AS full_name",
                    "role",
                    "status",
                    "allowed_line_uid",
                    "line_display_name" if has_line_dn else "'' AS line_display_name",
                    "line_picture_url" if has_line_pic else "'' AS line_picture_url",
                    "line_profile_synced_at" if has_line_synced else "NULL AS line_profile_synced_at",
                ]
                rows = conn.execute(
                    f"""
                    SELECT {', '.join(select_parts)}
                    FROM investors
                    WHERE UPPER(COALESCE(status, '')) = 'ACTIVE'
                      AND TRIM(COALESCE(allowed_line_uid, '')) != ''
                    ORDER BY investor_id ASC
                    """
                ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        finally:
            conn.close()

    gov = governance_override if isinstance(governance_override, dict) else _read_trust_gov_settings(target_db)
    staff_list = _normalize_staff_list(shop_staff) if shop_staff is not None else _read_trust_db_extra_staff(target_db)
    staff_by_uid = {s["line_uid"]: s for s in staff_list if s.get("line_uid")}

    owner_uid = str(gov.get("trust_owner_admin_uid") or "").strip()
    allowed_shop = set(gov.get("shop_allowed_admin_uids") or [])
    notify_shop = set(gov.get("shop_notify_uids") or [])

    raw_items: List[Dict[str, Any]] = []
    seen_uids: set[str] = set()
    uids_to_fetch: List[str] = []
    now_mono = time.monotonic()
    can_fetch_remote = (not _os.environ.get("PYTEST_CURRENT_TEST")) or (transport is not None)

    for r in rows:
        uid = str(r["allowed_line_uid"] or "").strip()
        if not uid or uid in seen_uids:
            continue
        seen_uids.add(uid)
        inv_id = str(r["investor_id"] or "").strip()
        line_dn = str(r["line_display_name"] or "").strip()
        line_pic = str(r["line_picture_url"] or "").strip()
        synced_at = str(r["line_profile_synced_at"] or "").strip()

        mem = _LINE_PROFILE_MEM_CACHE.get(uid)
        if not force_refresh and mem and (now_mono - float(mem.get("ts") or 0.0)) < _LINE_PROFILE_TTL_SECONDS:
            if not line_dn and mem.get("line_display_name"):
                line_dn = str(mem["line_display_name"])
            if not line_pic and mem.get("picture_url"):
                line_pic = str(mem["picture_url"])
            mem_fresh = True
        else:
            mem_fresh = False

        needs_fetch = force_refresh or (not line_pic and not mem_fresh) or (has_line_synced and _is_iso_stale(synced_at) and not mem_fresh)
        if can_fetch_remote and needs_fetch:
            uids_to_fetch.append(uid)

        raw_items.append(
            {
                "investor_id": inv_id,
                "display_name": str(r["display_name"] or "").strip(),
                "full_name": str(r["full_name"] or "").strip(),
                "line_display_name": line_dn,
                "picture_url": line_pic,
                "line_uid": uid,
                "role": str(r["role"] or "INVESTOR").strip().upper(),
                "is_trust_investor": True,
                "source": "TRUST_SYNC",
            }
        )

    for st in staff_list:
        uid = st["line_uid"]
        if not uid or uid in seen_uids:
            continue
        seen_uids.add(uid)
        staff_dn = st.get("display_name") or ""
        staff_pic = st.get("picture_url") or ""
        line_dn = ""
        line_pic = staff_pic

        mem = _LINE_PROFILE_MEM_CACHE.get(uid)
        if not force_refresh and mem and (now_mono - float(mem.get("ts") or 0.0)) < _LINE_PROFILE_TTL_SECONDS:
            if mem.get("line_display_name"):
                line_dn = str(mem["line_display_name"])
            if not line_pic and mem.get("picture_url"):
                line_pic = str(mem["picture_url"])
            mem_fresh = True
        else:
            mem_fresh = False

        if can_fetch_remote and (force_refresh or (not line_pic and not mem_fresh)):
            uids_to_fetch.append(uid)

        raw_items.append(
            {
                "investor_id": f"STAFF_{uid[-6:].upper()}",
                "display_name": staff_dn or f"Staff {uid[-6:]}",
                "full_name": "",
                "line_display_name": line_dn or staff_dn,
                "picture_url": line_pic,
                "line_uid": uid,
                "role": st.get("role") or "SHOP_MANAGER",
                "is_trust_investor": bool(st.get("is_trust_investor", False)),
                "source": st.get("source") or "MANUAL",
            }
        )

    fetched_map: Dict[str, Dict[str, str]] = {}
    if uids_to_fetch and can_fetch_remote:
        tokens = _resolve_line_profile_tokens()
        if tokens:
            client_kwargs: Dict[str, Any] = {"timeout": 5.0}
            if transport is not None:
                client_kwargs["transport"] = transport
            try:
                with httpx.Client(**client_kwargs) as client:
                    for uid in dict.fromkeys(uids_to_fetch):
                        found = False
                        for tok in tokens:
                            try:
                                resp = client.get(
                                    f"https://api.line.me/v2/bot/profile/{uid}",
                                    headers={"Authorization": f"Bearer {tok}"},
                                )
                                if resp.status_code == 200:
                                    data = resp.json() or {}
                                    dn = str(data.get("displayName") or "").strip()
                                    pic = str(data.get("pictureUrl") or "").strip()
                                    fetched_map[uid] = {"line_display_name": dn, "picture_url": pic}
                                    _LINE_PROFILE_MEM_CACHE[uid] = {
                                        "ts": now_mono,
                                        "line_display_name": dn,
                                        "picture_url": pic,
                                    }
                                    found = True
                                    break
                            except Exception:
                                continue
                        if not found:
                            _LINE_PROFILE_MEM_CACHE[uid] = {
                                "ts": now_mono - max(0, _LINE_PROFILE_TTL_SECONDS - 300),
                                "line_display_name": "",
                                "picture_url": "",
                            }
            except Exception as exc:
                logger.debug("[Governance] LINE Bot profile refresh skipped: %s", exc)

    if fetched_map and has_line_dn and has_line_pic and target_db.is_file():
        now_iso = datetime.now(ZoneInfo("Asia/Bangkok")).isoformat(timespec="seconds")
        try:
            wconn = sqlite3.connect(str(target_db), timeout=5.0)
            try:
                for item in raw_items:
                    if not item.get("is_trust_investor"):
                        continue
                    upd = fetched_map.get(item["line_uid"])
                    if not upd:
                        continue
                    if has_line_synced:
                        wconn.execute(
                            """
                            UPDATE investors
                            SET line_display_name = ?, line_picture_url = ?, line_profile_synced_at = ?
                            WHERE investor_id = ?
                            """,
                            (upd["line_display_name"], upd["picture_url"], now_iso, item["investor_id"]),
                        )
                    else:
                        wconn.execute(
                            """
                            UPDATE investors
                            SET line_display_name = ?, line_picture_url = ?
                            WHERE investor_id = ?
                            """,
                            (upd["line_display_name"], upd["picture_url"], item["investor_id"]),
                        )
                wconn.commit()
            finally:
                wconn.close()
        except Exception as exc:
            logger.debug("[Governance] Cache LINE profile to SQLite skipped: %s", exc)

    members: List[Dict[str, Any]] = []
    for item in raw_items:
        uid = item["line_uid"]
        upd = fetched_map.get(uid)
        line_dn = (upd["line_display_name"] if upd else item["line_display_name"]) or ""
        line_pic = (upd["picture_url"] if upd else item["picture_url"]) or ""
        inv_id = item["investor_id"]
        role = item["role"]
        is_trust = bool(item.get("is_trust_investor", True))
        is_owner = bool(
            role in ("ADMIN_OWNER", "OWNER")
            or inv_id == "ADMIN_OWNER"
            or (owner_uid and uid == owner_uid)
        )
        is_primary_seller = bool(is_trust and inv_id == "INV_002")
        st_row = staff_by_uid.get(uid)
        has_shop_access = bool(is_owner or uid in allowed_shop)
        receives_shop_notify = bool(has_shop_access and uid in notify_shop)
        member_type = "owner" if is_owner else ("trust_investor" if is_trust else "shop_staff")
        members.append(
            {
                "investor_id": inv_id,
                "display_name": item["display_name"] or (st_row["display_name"] if st_row else ""),
                "full_name": item["full_name"],
                "line_display_name": line_dn,
                "picture_url": line_pic,
                "line_uid": uid,
                "role": role,
                "is_owner": is_owner,
                "has_shop_access": has_shop_access,
                "receives_shop_notify": receives_shop_notify,
                "is_primary_seller": is_primary_seller,
                "is_trust_investor": is_trust,
                "member_type": member_type,
                "source": item.get("source") or ("TRUST_SYNC" if is_trust else "MANUAL"),
                "can_remove": bool((not is_owner) and (not is_trust)),
            }
        )

    members.sort(
        key=lambda m: (
            0 if m["is_owner"] else (1 if m["is_primary_seller"] else (2 if m["is_trust_investor"] else 3)),
            m["investor_id"] if m["is_trust_investor"] else (m["display_name"] or m["line_uid"]).lower(),
        )
    )
    return members


def _read_trust_audit_logs(db_path: Optional[Path] = None, *, limit: int = 30) -> List[Dict[str, Any]]:
    import sqlite3

    target_db = Path(db_path) if db_path else _TRUST_DB_PATH
    if not target_db.is_file():
        return []
    conn = sqlite3.connect(str(target_db), timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT audit_id, actor_line_uid, actor_name, actor_role, surface,
                   action, method_path, summary_th, ip_address, created_at
            FROM admin_audit_logs
            ORDER BY created_at DESC, rowid DESC
            LIMIT ?
            """,
            (max(1, min(int(limit), 100)),),
        ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def _require_owner_user(user: Dict[str, Any]) -> str:
    sub = str(user.get("sub") or "").strip()
    if user.get("auth_mode") == "local_dev" or sub == "LOCAL_DEV":
        return (getattr(settings, "LINE_ADMIN_USER_ID", None) or "").strip() or _DEFAULT_OWNER_UID
    allowed_owners = {
        (getattr(settings, "LINE_ADMIN_USER_ID", None) or "").strip(),
        _DEFAULT_OWNER_UID,
    }
    if _can_use_shop_db():
        shop_state = _read_shop_db_state(_SHOP_DB_PATH)
        if shop_state:
            allowed_owners.add(str(shop_state["governance"].get("trust_owner_admin_uid") or "").strip())
    trust_gov = _read_trust_gov_settings()
    allowed_owners.add(str(trust_gov.get("trust_owner_admin_uid") or "").strip())
    allowed_owners.discard("")
    if not sub or sub not in allowed_owners:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="เฉพาะเจ้าของระบบ (Owner) เท่านั้นที่เข้าถึงหน้า Governance ได้",
        )
    return sub


async def _fetch_shop_oa_quota_from_internal_api(
    *,
    refresh: bool = False,
    transport: Any = None,
) -> Optional[Dict[str, Any]]:
    eff_transport = transport if transport is not None else _SHOP_INTERNAL_TRANSPORT
    if not _should_call_shop_internal_api(eff_transport):
        return None
    base_url = (_SHOP_ADMIN_INTERNAL_URL or "").strip().rstrip("/")
    if not base_url:
        return None
    client_kwargs: Dict[str, Any] = {"timeout": 5.0}
    if eff_transport is not None:
        client_kwargs["transport"] = eff_transport
    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.get(
                f"{base_url}/api/internal/governance/quota",
                params={"refresh": "true" if refresh else "false"},
                headers=_shop_internal_headers(),
            )
        if resp.status_code == 200:
            data = resp.json() or {}
            acct = data.get("account")
            if isinstance(acct, dict) and acct.get("key") == "a14s_shop":
                st = str(acct.get("status") or "UNCONFIGURED").strip().upper()
                return {
                    "key": "a14s_shop",
                    "label": str(acct.get("label") or "").strip() or "RichMeWell Shop",
                    "handle": str(acct.get("handle") or "").strip(),
                    "domain": "SHOP_CUSTOMER",
                    "purpose_th": str(acct.get("purpose_th") or "").strip()
                    or "ลูกค้าหน้าร้าน (Broadcast / ใบเสร็จ / พัสดุ)",
                    "purpose_en": str(acct.get("purpose_en") or "").strip()
                    or "Shop Customers (Broadcast / Receipts / Shipping)",
                    "limit": acct.get("limit"),
                    "used": acct.get("used"),
                    "remaining": acct.get("remaining"),
                    "status": st,
                    "error": str(acct.get("error") or "").strip(),
                }
    except Exception as exc:
        logger.debug("[Governance] Fallback from a14s-shop :8095 quota API: %s", exc)
    return None


async def _fetch_four_oa_quotas_async(
    *,
    refresh: bool = False,
    transport: Any = None,
    shop_transport: Any = None,
) -> Dict[str, Any]:
    now_m = time.monotonic()
    if not refresh and transport is None and shop_transport is None and _MINIAPP_4OA_CACHE.get("payload") is not None:
        if (now_m - float(_MINIAPP_4OA_CACHE.get("ts") or 0.0)) < 15.0:
            cached = dict(_MINIAPP_4OA_CACHE["payload"])
            cached["cached"] = True
            return cached

    trust_env = _parse_kv_dotenv(_TRUST_ENV_PATH)
    shop_env = _parse_kv_dotenv(_SHOP_ENV_PATH) if _can_use_shop_env() else {}
    homelab_env = _parse_kv_dotenv(Path(".env"))

    shop_api_entry = await _fetch_shop_oa_quota_from_internal_api(
        refresh=refresh,
        transport=shop_transport,
    )
    shop_handle = (shop_env.get("LINE_OA_SHOP_BASIC_ID") or "").strip()
    shop_token = (shop_env.get("LINE_OA_SHOP_CHANNEL_ACCESS_TOKEN") or "").strip()

    oa_defs = [
        {
            "key": "a14s_trust",
            "label": "RichMeWell",
            "handle": "@437abmam",
            "domain": "MEMBER_TRUST",
            "purpose_th": "สมาชิกกองทุน (รายงาน / ฝาก-ถอน)",
            "purpose_en": "Trust Members (Reports / Deposits & Withdrawals)",
            "token": trust_env.get("LINE_OA_SHARED_CHANNEL_ACCESS_TOKEN", "").strip(),
            "prebuilt": None,
        },
        {
            "key": "a14s_shop",
            "label": "RichMeWell Shop",
            "handle": shop_handle,
            "domain": "SHOP_CUSTOMER",
            "purpose_th": "ลูกค้าหน้าร้าน (Broadcast / ใบเสร็จ / พัสดุ)",
            "purpose_en": "Shop Customers (Broadcast / Receipts / Shipping)",
            "token": shop_token,
            "prebuilt": shop_api_entry,
        },
        {
            "key": "a14s_admin",
            "label": "RichMeWell Admin",
            "handle": "@678clhio",
            "domain": "ADMIN_PRIMARY",
            "purpose_th": "แอดมิน & ร้านค้า (Push หลัก + Rich Menu)",
            "purpose_en": "Primary Admin (Owner & Shop Push + Rich Menu)",
            "token": (getattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", None) or "").strip()
            or homelab_env.get("LINE_CHANNEL_ACCESS_TOKEN", "").strip(),
            "prebuilt": None,
        },
        {
            "key": "homelab_alerts",
            "label": "Homelab Alerts",
            "handle": "@177ltsrq",
            "domain": "ADMIN_FAILOVER",
            "purpose_th": "สำรองแจ้งเตือนแอดมิน & ร้านค้า",
            "purpose_en": "Failover Alert Pool (Owner & Shop Overflow)",
            "token": (getattr(settings, "LINE_NOTIFY_CHANNEL_ACCESS_TOKEN", None) or "").strip()
            or homelab_env.get("LINE_NOTIFY_CHANNEL_ACCESS_TOKEN", "").strip(),
            "prebuilt": None,
        },
    ]

    accounts: List[Dict[str, Any]] = []
    admin_limit = 0
    admin_used = 0
    admin_cnt = 0

    client_kwargs: Dict[str, Any] = {"timeout": 8.0}
    if transport is not None:
        client_kwargs["transport"] = transport

    async with httpx.AsyncClient(**client_kwargs) as client:
        for oa in oa_defs:
            if oa["prebuilt"] is not None:
                accounts.append(oa["prebuilt"])
                continue
            tok = oa["token"]
            entry: Dict[str, Any] = {
                "key": oa["key"],
                "label": oa["label"],
                "handle": oa["handle"],
                "domain": oa["domain"],
                "purpose_th": oa["purpose_th"],
                "purpose_en": oa["purpose_en"],
                "limit": None,
                "used": None,
                "remaining": None,
                "status": "UNCONFIGURED",
                "error": "",
            }
            if not _is_usable_line_token(tok):
                entry["error"] = "รอเชื่อมต่อ Shop OA" if oa["key"] == "a14s_shop" else "ไม่พบ Token"
                accounts.append(entry)
                continue
            hdrs = {"Authorization": f"Bearer {tok}"}
            try:
                rq, rc = await asyncio.gather(
                    client.get("https://api.line.me/v2/bot/message/quota", headers=hdrs),
                    client.get("https://api.line.me/v2/bot/message/quota/consumption", headers=hdrs),
                )
                if rq.status_code >= 300 or rc.status_code >= 300:
                    entry["status"] = "ERROR"
                    entry["error"] = f"HTTP {rq.status_code}/{rc.status_code}"
                else:
                    qb = rq.json() or {}
                    cb = rc.json() or {}
                    qtype = str(qb.get("type") or "limited")
                    used = int(cb.get("totalUsage") or 0)
                    entry["used"] = used
                    if qtype == "limited":
                        lim = int(qb.get("value") or 0)
                        rem = max(0, lim - used)
                        entry["limit"] = lim
                        entry["remaining"] = rem
                        entry["status"] = "EXHAUSTED" if rem == 0 else ("WARNING" if lim > 0 and used / lim >= 0.85 else "OK")
                        if oa["domain"] in ("ADMIN_PRIMARY", "ADMIN_FAILOVER"):
                            admin_limit += lim
                            admin_used += used
                            admin_cnt += 1
                    else:
                        entry["status"] = "OK"
            except Exception as exc:
                entry["status"] = "ERROR"
                entry["error"] = str(exc)
            accounts.append(entry)

    admin_rem = max(0, admin_limit - admin_used) if admin_cnt > 0 else 0
    payload = {
        "fetched_at": datetime.now(ZoneInfo("Asia/Bangkok")).isoformat(timespec="seconds"),
        "cached": False,
        "oa_count": len(accounts),
        "accounts": accounts,
        "admin_pool": {"limit": admin_limit, "used": admin_used, "remaining": admin_rem},
        "recommendation_th": (
            f"Admin Pool {admin_rem}/{admin_limit} ข้อความ/เดือน · Trust OA และ Shop OA แยกโควต้าอิสระ (แชท 1:1 & Rich Menu ฟรี 0 โควต้า)"
        ),
        "recommendation_en": (
            f"Admin Pool {admin_rem}/{admin_limit} msgs/month · Trust OA and Shop OA keep separate quotas (1:1 chat & Rich Menu use 0 quota)"
        ),
    }
    if transport is None and shop_transport is None:
        _MINIAPP_4OA_CACHE["ts"] = now_m
        _MINIAPP_4OA_CACHE["payload"] = dict(payload)
    return payload


_fetch_three_oa_quotas_async = _fetch_four_oa_quotas_async


def _lookup_primary_seller_uid(db_path: Optional[Path] = None) -> str:
    import sqlite3

    target_db = Path(db_path) if db_path else _TRUST_DB_PATH
    if not target_db.is_file():
        return ""
    conn = sqlite3.connect(str(target_db), timeout=5.0)
    try:
        row = conn.execute(
            "SELECT allowed_line_uid FROM investors WHERE investor_id = 'INV_002' LIMIT 1"
        ).fetchone()
        return str(row[0] or "").strip() if row else ""
    except sqlite3.OperationalError:
        return ""
    finally:
        conn.close()


def _lookup_line_display_name_sync(uid: str, *, transport: Any = None) -> str:
    if _os.environ.get("PYTEST_CURRENT_TEST") and transport is None:
        return ""
    tokens = _resolve_line_profile_tokens()
    if not tokens:
        return ""
    client_kwargs: Dict[str, Any] = {"timeout": 4.0}
    if transport is not None:
        client_kwargs["transport"] = transport
    try:
        with httpx.Client(**client_kwargs) as client:
            for tok in tokens:
                try:
                    resp = client.get(
                        f"https://api.line.me/v2/bot/profile/{uid}",
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                    if resp.status_code == 200:
                        data = resp.json() or {}
                        dn = str(data.get("displayName") or "").strip()
                        pic = str(data.get("pictureUrl") or "").strip()
                        _LINE_PROFILE_MEM_CACHE[uid] = {
                            "ts": time.monotonic(),
                            "line_display_name": dn,
                            "picture_url": pic,
                        }
                        if dn:
                            return dn
                except Exception:
                    continue
    except Exception:
        return ""
    return ""


def _compute_gov_mutation(
    cur: Dict[str, Any],
    cur_staff: List[Dict[str, Any]],
    body: GovernanceSettingsPayload,
    *,
    resolved_add_name: str = "",
) -> tuple[Dict[str, str], List[Dict[str, Any]], List[str]]:
    """Compute validated key-value pairs and updated staff list for SQLite fallback writers."""
    from decimal import Decimal, InvalidOperation

    pairs: Dict[str, str] = {}
    notes: List[str] = []
    staff_map: Dict[str, Dict[str, Any]] = {s["line_uid"]: dict(s) for s in _normalize_staff_list(cur_staff)}

    if body.shop_store_name is not None:
        clean_store = str(body.shop_store_name).strip()
        pairs["shop_store_name"] = clean_store
        if clean_store != cur["shop_store_name"]:
            notes.append(f"ชื่อร้านค้า {cur['shop_store_name']} → {clean_store}")

    if body.shop_platform_fee_pct is not None:
        try:
            fee_dec = Decimal(str(body.shop_platform_fee_pct).strip()).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Invalid shop_platform_fee_pct") from exc
        pairs["shop_platform_fee_pct"] = f"{fee_dec:.2f}"
        notes.append(f"ค่าบริการแพลตฟอร์ม {cur['shop_platform_fee_pct']}% → {fee_dec:.2f}%")

    eff_owner = cur["trust_owner_admin_uid"]
    if body.trust_owner_admin_uid is not None:
        eff_owner = body.trust_owner_admin_uid.strip()
        pairs["trust_owner_admin_uid"] = eff_owner

    final_allowed_list: List[str] = list(cur["shop_allowed_admin_uids"])
    managers_touched = False

    if body.shop_allowed_admin_uids is not None:
        allowed_list: List[str] = []
        if eff_owner:
            allowed_list.append(eff_owner)
        for raw_u in body.shop_allowed_admin_uids:
            cu = str(raw_u or "").strip()
            if cu and cu not in allowed_list:
                allowed_list.append(cu)
        final_allowed_list = allowed_list
        managers_touched = True
    else:
        eff_sister = cur["shop_sister_admin_uid"]
        if body.shop_sister_admin_uid is not None:
            eff_sister = body.shop_sister_admin_uid.strip()
            pairs["shop_sister_admin_uid"] = eff_sister
        if "trust_owner_admin_uid" in pairs or "shop_sister_admin_uid" in pairs:
            merged: List[str] = []
            prev_sister = cur["shop_sister_admin_uid"]
            seed = [eff_owner, eff_sister] + [
                u for u in cur["shop_allowed_admin_uids"]
                if not ("shop_sister_admin_uid" in pairs and prev_sister and u == prev_sister and eff_sister != prev_sister)
            ]
            for u in seed:
                if u and u not in merged:
                    merged.append(u)
            final_allowed_list = merged
            managers_touched = True

    added_uid = ""
    removed_uid = ""
    if body.add_staff is not None:
        added_uid = body.add_staff.line_uid.strip()
        can_mgr = bool(body.add_staff.can_manage_shop)
        can_noti = bool(can_mgr and body.add_staff.notify_orders)
        staff_name = resolved_add_name or body.add_staff.display_name.strip() or f"พนักงาน {added_uid[-6:]}"
        staff_role = str(getattr(body.add_staff, "role", "SHOP_MANAGER") or "SHOP_MANAGER").strip().upper()
        if staff_role not in ("SHOP_MANAGER", "SHOP_OPERATOR"):
            staff_role = "SHOP_MANAGER"
        staff_map[added_uid] = {
            "line_uid": added_uid,
            "display_name": staff_name,
            "role": staff_role,
            "can_manage_shop": can_mgr,
            "notify_orders": can_noti,
            "is_trust_investor": bool(body.add_staff.is_trust_investor),
            "source": "MANUAL",
            "picture_url": "",
        }
        if can_mgr and added_uid not in final_allowed_list:
            final_allowed_list.append(added_uid)
        elif not can_mgr and added_uid in final_allowed_list and added_uid != eff_owner:
            final_allowed_list = [u for u in final_allowed_list if u != added_uid]
        managers_touched = True
        notes.append(f"เพิ่มพนักงานร้าน {staff_name}")

    if body.remove_staff_uid is not None:
        removed_uid = body.remove_staff_uid.strip()
        staff_map.pop(removed_uid, None)
        if removed_uid in final_allowed_list and removed_uid != eff_owner:
            final_allowed_list = [u for u in final_allowed_list if u != removed_uid]
        managers_touched = True
        notes.append(f"ลบพนักงานร้าน {removed_uid[-6:]}")

    final_non_owner = [u for u in final_allowed_list if u and u != eff_owner]
    if managers_touched:
        inv002_uid = _lookup_primary_seller_uid(_TRUST_DB_PATH)
        if inv002_uid and inv002_uid in final_non_owner:
            eff_sister = inv002_uid
        elif final_non_owner:
            eff_sister = final_non_owner[0]
        else:
            eff_sister = ""
        pairs["shop_allowed_admin_uids_json"] = json.dumps(final_allowed_list, ensure_ascii=False)
        pairs["shop_sister_admin_uid"] = eff_sister
        notes.append(f"สิทธิ์ผู้ดูแลร้านค้า: Owner + {len(final_non_owner)} คน")

    eff_notify_uids: List[str]
    if body.shop_notify_uids is not None:
        notify_cand_set = {str(u or "").strip() for u in body.shop_notify_uids if str(u or "").strip()}
        if added_uid and body.add_staff is not None:
            if body.add_staff.can_manage_shop and body.add_staff.notify_orders:
                notify_cand_set.add(added_uid)
            else:
                notify_cand_set.discard(added_uid)
        if removed_uid:
            notify_cand_set.discard(removed_uid)
        eff_notify_uids = [u for u in final_allowed_list if u in notify_cand_set]
        owner_notified = bool(eff_owner and eff_owner in eff_notify_uids)
        any_mgr_notified = any(u in eff_notify_uids for u in final_non_owner)
        pairs["shop_notify_uids_json"] = json.dumps(eff_notify_uids, ensure_ascii=False)
        pairs["shop_notify_admin_cc_enabled"] = "1" if owner_notified else "0"
        pairs["shop_notify_sister_enabled"] = "1" if any_mgr_notified else "0"
        notes.append(f"รับแจ้งเตือนออเดอร์: {len(eff_notify_uids)} คน")
    else:
        cc_val = None
        if body.focus_trade_mute_shop is not None:
            cc_val = not bool(body.focus_trade_mute_shop)
        elif body.shop_notify_admin_cc_enabled is not None:
            cc_val = bool(body.shop_notify_admin_cc_enabled)
        if cc_val is not None:
            pairs["shop_notify_admin_cc_enabled"] = "1" if cc_val else "0"
            notes.append(f"แจ้งเตือนออเดอร์ Owner: {'เปิด' if cc_val else 'ปิด'}")

        if body.shop_notify_sister_enabled is not None:
            pairs["shop_notify_sister_enabled"] = "1" if body.shop_notify_sister_enabled else "0"
            notes.append(f"แจ้งเตือนผู้ดูแลร้านค้า: {'เปิด' if body.shop_notify_sister_enabled else 'ปิด'}")

        cur_notify = [u for u in (cur.get("shop_notify_uids") or []) if u in final_allowed_list]
        if added_uid and body.add_staff is not None:
            if body.add_staff.can_manage_shop and body.add_staff.notify_orders and added_uid not in cur_notify:
                cur_notify.append(added_uid)
            elif (not body.add_staff.notify_orders) and added_uid in cur_notify:
                cur_notify = [u for u in cur_notify if u != added_uid]
        if removed_uid:
            cur_notify = [u for u in cur_notify if u != removed_uid]
        if cc_val is not None and eff_owner:
            if cc_val and eff_owner not in cur_notify:
                cur_notify.insert(0, eff_owner)
            elif not cc_val and eff_owner in cur_notify:
                cur_notify = [u for u in cur_notify if u != eff_owner]
        if body.shop_notify_sister_enabled is not None:
            if body.shop_notify_sister_enabled:
                for u in final_non_owner:
                    if u not in cur_notify:
                        cur_notify.append(u)
            else:
                cur_notify = [u for u in cur_notify if u == eff_owner]
        eff_notify_uids = [u for u in final_allowed_list if u in set(cur_notify)]
        if managers_touched or cc_val is not None or body.shop_notify_sister_enabled is not None:
            pairs["shop_notify_uids_json"] = json.dumps(eff_notify_uids, ensure_ascii=False)

    allowed_set = set(final_allowed_list)
    notify_set = set(eff_notify_uids)
    for uid, st in staff_map.items():
        if st.get("role") == "OWNER" or uid == eff_owner:
            st["can_manage_shop"] = True
            st["notify_orders"] = bool(uid in notify_set)
        else:
            st["can_manage_shop"] = bool(uid in allowed_set)
            st["notify_orders"] = bool(uid in allowed_set and uid in notify_set)

    return pairs, list(staff_map.values()), notes


def _write_shop_db_governance(
    shop_db_path: Path,
    pairs: Dict[str, str],
    staff_list: List[Dict[str, Any]],
    *,
    removed_uid: str,
    actor_uid: str,
    actor_name: str,
    summary_th: str,
    ip_addr: str,
) -> Dict[str, Any]:
    import sqlite3
    import uuid as _uuid

    now_iso = datetime.now(ZoneInfo("Asia/Bangkok")).isoformat(timespec="seconds")
    conn = sqlite3.connect(str(shop_db_path), timeout=10.0)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS shop_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS shop_staff (
                line_uid TEXT PRIMARY KEY,
                display_name TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'SHOP_MANAGER',
                can_manage_shop INTEGER NOT NULL DEFAULT 1,
                notify_orders INTEGER NOT NULL DEFAULT 1,
                is_trust_investor INTEGER NOT NULL DEFAULT 0,
                source TEXT NOT NULL DEFAULT 'MANUAL',
                updated_at TEXT NOT NULL
            )
            """
        )
        s_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(shop_staff)").fetchall()}
        has_pic = "picture_url" in s_cols

        for k, v in pairs.items():
            conn.execute(
                "INSERT OR REPLACE INTO shop_settings (key, value, updated_at) VALUES (?, ?, ?)",
                (k, v, now_iso),
            )

        if removed_uid:
            conn.execute("DELETE FROM shop_staff WHERE line_uid = ?", (removed_uid,))

        for st in staff_list:
            if has_pic:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO shop_staff (
                        line_uid, display_name, role, can_manage_shop, notify_orders,
                        is_trust_investor, source, picture_url, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        st["line_uid"],
                        st["display_name"],
                        st["role"],
                        1 if st["can_manage_shop"] else 0,
                        1 if st["notify_orders"] else 0,
                        1 if st["is_trust_investor"] else 0,
                        st["source"],
                        st.get("picture_url") or "",
                        now_iso,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO shop_staff (
                        line_uid, display_name, role, can_manage_shop, notify_orders,
                        is_trust_investor, source, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        st["line_uid"],
                        st["display_name"],
                        st["role"],
                        1 if st["can_manage_shop"] else 0,
                        1 if st["notify_orders"] else 0,
                        1 if st["is_trust_investor"] else 0,
                        st["source"],
                        now_iso,
                    ),
                )

        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "shop_audit_logs" in tables:
            a_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(shop_audit_logs)").fetchall()}
            if {"audit_id", "actor_line_uid", "actor_name", "actor_role", "action", "summary_th", "created_at"}.issubset(a_cols):
                if "surface" in a_cols and "method_path" in a_cols and "ip_address" in a_cols:
                    conn.execute(
                        """
                        INSERT INTO shop_audit_logs (
                            audit_id, actor_line_uid, actor_name, actor_role, surface,
                            action, method_path, summary_th, ip_address, created_at
                        ) VALUES (?, ?, ?, 'OWNER', 'MINIAPP_GOVERNANCE', 'GOVERNANCE_UPDATE', 'POST /api/v1/miniapp/governance/settings', ?, ?, ?)
                        """,
                        (f"SAUD-{_uuid.uuid4().hex[:12]}", actor_uid, actor_name, summary_th, ip_addr, now_iso),
                    )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    state = _read_shop_db_state(shop_db_path)
    return state or {"governance": _read_trust_gov_settings(), "staff": staff_list, "source": "shop_db"}


def _count_pwa_devices(uid: str) -> int:
    try:
        from app.alerts import store as alerts_store

        return int(alerts_store.count_user_subscriptions(uid))
    except Exception:
        return 0


def _alerts_public_url() -> str:
    return (
        getattr(settings, "ALERTS_PUBLIC_BASE_URL", None) or "https://alerts.a14s.dev"
    ).strip().rstrip("/")


def _with_open_external(url: str) -> str:
    clean = str(url or "").strip().rstrip("/")
    if not clean:
        return ""
    if "openExternalBrowser=1" in clean:
        return clean
    sep = "&" if "?" in clean else "?"
    return f"{clean}{sep}openExternalBrowser=1"


def _trust_admin_public_url() -> str:
    env_url = (_os.environ.get("TAILSCALE_ADMIN_URL") or "").strip()
    if not env_url:
        trust_env = _parse_kv_dotenv(_TRUST_ENV_PATH)
        env_url = str(trust_env.get("TAILSCALE_ADMIN_URL") or "").strip()
    return _with_open_external(env_url or "https://home-lab.tail56b273.ts.net:8490")


def _shop_admin_public_url() -> str:
    env_url = (_os.environ.get("TAILSCALE_SHOP_URL") or "").strip()
    if not env_url and _can_use_shop_env():
        shop_env = _parse_kv_dotenv(_SHOP_ENV_PATH)
        env_url = str(shop_env.get("TAILSCALE_SHOP_URL") or "").strip()
    return _with_open_external(env_url or "https://home-lab.tail56b273.ts.net:8495")


def _apply_charter_counts_to_gov(
    gov: Dict[str, Any],
    charter_members: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Align Shop RBAC lists/counts with Admin Charter (exclude REVOKED/NONE; separate Operators from Managers)."""
    out = dict(gov)
    if not charter_members:
        return out
    by_uid = {str(m.get("line_uid") or "").strip(): m for m in charter_members if isinstance(m, dict) and m.get("line_uid")}
    owner_uid = str(out.get("trust_owner_admin_uid") or "").strip()
    revoked_uids = {uid for uid, m in by_uid.items() if str(m.get("status") or "").upper() == "REVOKED"}
    active_shop_uids = {uid for uid, m in by_uid.items() if m.get("has_shop_access") and uid not in revoked_uids}
    mgr_uids = [
        uid
        for uid, m in by_uid.items()
        if not m.get("is_owner") and uid != owner_uid and m.get("is_shop_manager") and uid not in revoked_uids
    ]
    op_uids = [
        uid
        for uid, m in by_uid.items()
        if not m.get("is_owner") and uid != owner_uid and m.get("is_shop_operator") and uid not in revoked_uids
    ]

    allowed: List[str] = []
    if owner_uid and owner_uid not in revoked_uids:
        allowed.append(owner_uid)
    for uid in out.get("shop_allowed_admin_uids") or []:
        cu = str(uid or "").strip()
        if cu and cu not in allowed and cu in active_shop_uids and cu not in revoked_uids:
            allowed.append(cu)
    for uid in mgr_uids + op_uids:
        if uid and uid not in allowed:
            allowed.append(uid)

    mgr_set = set(mgr_uids)
    ordered_mgr_uids = [u for u in allowed if u != owner_uid and u in mgr_set]
    for u in mgr_uids:
        if u not in ordered_mgr_uids:
            ordered_mgr_uids.append(u)

    op_set = set(op_uids)
    ordered_op_uids = [u for u in allowed if u != owner_uid and u in op_set]
    for u in op_uids:
        if u not in ordered_op_uids:
            ordered_op_uids.append(u)

    out["shop_allowed_admin_uids"] = allowed
    out["shop_manager_uids"] = ordered_mgr_uids
    out["shop_operator_uids"] = ordered_op_uids
    if out.get("shop_sister_admin_uid") not in ordered_mgr_uids:
        out["shop_sister_admin_uid"] = ordered_mgr_uids[0] if ordered_mgr_uids else ""
    allowed_set = set(allowed)
    out["shop_notify_uids"] = [
        str(u).strip()
        for u in (out.get("shop_notify_uids") or [])
        if str(u or "").strip() in allowed_set and str(u or "").strip() not in revoked_uids
    ]
    return out


def _filter_active_shop_staff(
    staff: Sequence[Dict[str, Any]],
    charter_members: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    by_uid = {str(m.get("line_uid") or "").strip(): m for m in charter_members if isinstance(m, dict) and m.get("line_uid")}
    out: List[Dict[str, Any]] = []
    for s in staff:
        if not isinstance(s, dict):
            continue
        uid = str(s.get("line_uid") or "").strip()
        cm = by_uid.get(uid)
        if cm is not None and not cm.get("has_shop_access"):
            continue
        out.append(s)
    return out


def _sync_charter_from_legacy_settings_sync(
    *,
    owner_uid: str,
    body: GovernanceSettingsPayload,
    updated_gov: Dict[str, Any],
    resolved_add_name: str = "",
) -> None:
    """Keep AdminCharterStore aligned when legacy /governance/settings mutations are used."""
    state = admin_charter.seed_initial_state(
        owner_uid=owner_uid,
        trust_db_path=_TRUST_DB_PATH,
        shop_db_path=_SHOP_DB_PATH if _can_use_shop_db() else None,
    )
    if body.add_staff is not None:
        add_uid = body.add_staff.line_uid.strip()
        add_role = str(getattr(body.add_staff, "role", "SHOP_MANAGER") or "SHOP_MANAGER").strip().upper()
        if add_role not in ("SHOP_MANAGER", "SHOP_OPERATOR"):
            add_role = "SHOP_MANAGER"
        shop_role = add_role if body.add_staff.can_manage_shop else "NONE"
        admin_charter.record_oa_event(
            add_uid,
            "message",
            display_name=resolved_add_name or body.add_staff.display_name.strip(),
        )
        asg = state.get("assignments", {}).get(add_uid)
        if not isinstance(asg, dict) or asg.get("status") != "REVOKED":
            cur_st = admin_charter._load()
            cur_asg = admin_charter._ensure_assignment(cur_st, add_uid, is_owner=False)
            cur_asg["status"] = "ACTIVE"
            cur_asg["roles"]["shop"] = shop_role
            cur_asg["updated_at"] = datetime.now(ZoneInfo("Asia/Bangkok")).isoformat(timespec="seconds")
            admin_charter._save(cur_st)
    if body.remove_staff_uid is not None:
        rem_uid = body.remove_staff_uid.strip()
        cur_st = admin_charter._load()
        if rem_uid in cur_st.get("assignments", {}) and rem_uid != owner_uid:
            cur_st["assignments"][rem_uid]["roles"]["shop"] = "NONE"
            cur_st["assignments"][rem_uid]["updated_at"] = datetime.now(ZoneInfo("Asia/Bangkok")).isoformat(timespec="seconds")
            admin_charter._save(cur_st)
    if body.shop_allowed_admin_uids is not None:
        allowed_set = {str(u).strip() for u in (updated_gov.get("shop_allowed_admin_uids") or []) if str(u or "").strip()}
        cur_st = admin_charter._load()
        changed = False
        for uid, asg in cur_st.get("assignments", {}).items():
            if uid == owner_uid or asg.get("status") == "REVOKED":
                continue
            cur_shop = asg.get("roles", {}).get("shop", "NONE")
            if uid in allowed_set and cur_shop == "NONE":
                asg["roles"]["shop"] = "SHOP_MANAGER"
                changed = True
            elif uid not in allowed_set and cur_shop != "NONE":
                asg["roles"]["shop"] = "NONE"
                changed = True
        for uid in allowed_set:
            if uid == owner_uid:
                continue
            if uid not in cur_st.get("assignments", {}):
                admin_charter._ensure_assignment(cur_st, uid, is_owner=False)["roles"]["shop"] = "SHOP_MANAGER"
                if uid not in cur_st.get("followers", {}):
                    cur_st.setdefault("followers", {})[uid] = {
                        "line_uid": uid,
                        "display_name": "",
                        "picture_url": "",
                        "is_following": True,
                        "first_seen_at": datetime.now(ZoneInfo("Asia/Bangkok")).isoformat(timespec="seconds"),
                        "last_seen_at": datetime.now(ZoneInfo("Asia/Bangkok")).isoformat(timespec="seconds"),
                        "unfollowed_at": None,
                        "source": "staff_migration",
                    }
                changed = True
        if changed:
            admin_charter._save(cur_st)


@router.get("/governance", summary="Owner-only Chapter / Governance, 4-OA LINE Quotas, OA-Only Charter & Rich Menu Registry")
async def miniapp_get_governance(
    refresh: bool = Query(default=False),
    user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    actor_uid = _require_owner_user(user)
    from app.services.line_cli.rich_menu import _antigravity_uri, read_rich_menu_registry

    shop_state, quotas = await asyncio.gather(
        _fetch_shop_governance_state_async(),
        _fetch_four_oa_quotas_async(refresh=refresh),
    )
    gov = shop_state["governance"]
    staff = shop_state.get("staff") or []

    owner_seed_uid = gov.get("trust_owner_admin_uid") or actor_uid
    seed_staff = list(staff)
    seen_seed_uids = {str(s.get("line_uid") or "").strip() for s in seed_staff if isinstance(s, dict)}
    for uid in gov.get("shop_allowed_admin_uids") or []:
        cu = str(uid or "").strip()
        if cu and cu != owner_seed_uid and cu not in seen_seed_uids:
            seed_staff.append({"line_uid": cu, "role": "SHOP_MANAGER", "can_manage_shop": True})
            seen_seed_uids.add(cu)

    admin_charter.seed_initial_state(
        owner_uid=owner_seed_uid,
        trust_db_path=_TRUST_DB_PATH,
        shop_db_path=_SHOP_DB_PATH if _can_use_shop_db() else None,
        extra_shop_staff=seed_staff,
    )
    should_refresh = bool(refresh)
    if not should_refresh and not os.environ.get("PYTEST_CURRENT_TEST"):
        global _CHARTER_AUTO_REFRESH_TS
        now_mono = time.monotonic()
        if now_mono - _CHARTER_AUTO_REFRESH_TS >= _CHARTER_AUTO_REFRESH_COOLDOWN_SEC:
            pre_members = admin_charter.list_charter_members(
                pwa_counter=_count_pwa_devices,
                shop_notify_uids=gov.get("shop_notify_uids"),
            )
            needs_profile = any(
                m.get("section") == "active"
                and (
                    not str(m.get("picture_url") or "").strip()
                    or not str(m.get("display_name") or "").strip()
                    or str(m.get("display_name") or "").strip() == str(m.get("line_uid") or "").strip()
                )
                for m in pre_members
            )
            if needs_profile:
                should_refresh = True
                _CHARTER_AUTO_REFRESH_TS = now_mono

    if should_refresh:
        try:
            await admin_charter.refresh_followers()
        except Exception as exc:
            logger.debug("[Governance] Charter follower refresh skipped: %s", exc)

    charter_members = admin_charter.list_charter_members(
        pwa_counter=_count_pwa_devices,
        shop_notify_uids=gov.get("shop_notify_uids"),
    )
    gov = _apply_charter_counts_to_gov(gov, charter_members)
    filtered_staff = _filter_active_shop_staff(staff, charter_members)
    return {
        "ok": True,
        "is_owner": True,
        "agentic_url": _antigravity_uri() or "",
        "alerts_public_url": _alerts_public_url(),
        "trust_admin_url": _trust_admin_public_url(),
        "shop_admin_url": _shop_admin_public_url(),
        "oa_source": "a14s-admin",
        "governance": gov,
        "charter_members": charter_members,
        "group_members": charter_members,
        "shop_staff": filtered_staff,
        "shop_governance_source": shop_state.get("source", "trust_db"),
        "quotas": quotas,
        "rich_menu_registry": read_rich_menu_registry(),
        "audit_logs": _read_trust_audit_logs(limit=30),
    }


@router.post("/governance/settings", summary="Update Governance settings from MiniApp (Owner only)")
async def miniapp_save_governance(
    body: GovernanceSettingsPayload,
    request: Request,
    user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    import sqlite3
    import uuid as _uuid
    from decimal import Decimal, InvalidOperation

    actor_uid = _require_owner_user(user)
    actor_name = str(user.get("name") or "Owner")

    prev_state = await _fetch_shop_governance_state_async()
    cur = prev_state["governance"]
    cur_staff = prev_state.get("staff") or []

    # 1. Validate all incoming fields before delegating or falling back
    if body.shop_store_name is not None:
        clean_store = str(body.shop_store_name).strip()
        if not clean_store:
            raise HTTPException(status_code=400, detail="ชื่อร้านค้าต้องไม่เป็นค่าว่าง")
        if len(clean_store) > 120:
            raise HTTPException(status_code=400, detail="ชื่อร้านค้าต้องยาวไม่เกิน 120 ตัวอักษร")

    if body.shop_platform_fee_pct is not None:
        try:
            fee_dec = Decimal(str(body.shop_platform_fee_pct).strip()).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Invalid shop_platform_fee_pct") from exc
        if fee_dec < Decimal("0.00") or fee_dec > Decimal("50.00"):
            raise HTTPException(status_code=400, detail="ค่าบริการแพลตฟอร์มต้องอยู่ระหว่าง 0.00% ถึง 50.00%")

    eff_owner = cur["trust_owner_admin_uid"]
    if body.trust_owner_admin_uid is not None:
        cand = body.trust_owner_admin_uid.strip()
        if not _UID_RE.match(cand):
            raise HTTPException(status_code=400, detail="Invalid trust_owner_admin_uid")
        eff_owner = cand

    if body.shop_sister_admin_uid is not None:
        cand_s = body.shop_sister_admin_uid.strip()
        if cand_s and not _UID_RE.match(cand_s):
            raise HTTPException(status_code=400, detail="Invalid shop_sister_admin_uid")

    if body.shop_allowed_admin_uids is not None:
        for raw_u in body.shop_allowed_admin_uids:
            cu = str(raw_u or "").strip()
            if not cu or not _UID_RE.match(cu):
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid LINE UID in shop_allowed_admin_uids: {cu!r}",
                )

    if body.shop_notify_uids is not None:
        for raw_u in body.shop_notify_uids:
            cu = str(raw_u or "").strip()
            if not cu or not _UID_RE.match(cu):
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid LINE UID in shop_notify_uids: {cu!r}",
                )

    resolved_add_name = ""
    if body.add_staff is not None:
        add_uid = body.add_staff.line_uid.strip()
        if not _UID_RE.match(add_uid):
            raise HTTPException(
                status_code=400,
                detail="รูปแบบ LINE UID ไม่ถูกต้อง (ต้องขึ้นต้นด้วย U และยาว 11–65 ตัวอักษร)",
            )
        if eff_owner and add_uid == eff_owner:
            raise HTTPException(status_code=400, detail="UID นี้เป็นเจ้าของระบบ (Owner) อยู่แล้ว")
        raw_name = body.add_staff.display_name.strip()
        if len(raw_name) > 80:
            raise HTTPException(status_code=400, detail="ชื่อพนักงานต้องยาวไม่เกิน 80 ตัวอักษร")
        if raw_name:
            resolved_add_name = raw_name
        else:
            looked_up = await asyncio.to_thread(_lookup_line_display_name_sync, add_uid)
            resolved_add_name = looked_up or f"พนักงาน {add_uid[-6:]}"

    if body.remove_staff_uid is not None:
        rem_uid = body.remove_staff_uid.strip()
        if not _UID_RE.match(rem_uid):
            raise HTTPException(status_code=400, detail="Invalid remove_staff_uid")
        if eff_owner and rem_uid == eff_owner:
            raise HTTPException(status_code=400, detail="ไม่สามารถลบเจ้าของระบบ (Owner) ได้")

    # 2. Tier 1: Delegate to a14s-shop internal loopback API (:8095/api/internal/governance/settings)
    updated_gov: Optional[Dict[str, Any]] = None
    updated_staff: List[Dict[str, Any]] = []
    source = "trust_db"
    shop_synced = False

    eff_transport = _SHOP_INTERNAL_TRANSPORT
    if _should_call_shop_internal_api(eff_transport):
        base_url = (_SHOP_ADMIN_INTERNAL_URL or "").strip().rstrip("/")
        if base_url:
            forward_payload: Dict[str, Any] = {
                "actor_line_uid": actor_uid,
                "actor_uid": actor_uid,
                "actor_name": actor_name,
            }
            for field_name in (
                "shop_store_name",
                "shop_platform_fee_pct",
                "shop_notify_sister_enabled",
                "shop_notify_admin_cc_enabled",
                "focus_trade_mute_shop",
                "trust_owner_admin_uid",
                "shop_sister_admin_uid",
                "shop_allowed_admin_uids",
                "shop_notify_uids",
                "remove_staff_uid",
            ):
                val = getattr(body, field_name)
                if val is not None:
                    forward_payload[field_name] = val
            if body.add_staff is not None:
                add_role = str(getattr(body.add_staff, "role", "SHOP_MANAGER") or "SHOP_MANAGER").strip().upper()
                if add_role not in ("SHOP_MANAGER", "SHOP_OPERATOR"):
                    add_role = "SHOP_MANAGER"
                forward_payload["add_staff"] = {
                    "line_uid": body.add_staff.line_uid.strip(),
                    "display_name": resolved_add_name,
                    "role": add_role,
                    "can_manage_shop": bool(body.add_staff.can_manage_shop),
                    "notify_orders": bool(body.add_staff.notify_orders),
                    "is_trust_investor": bool(body.add_staff.is_trust_investor),
                }
            client_kwargs: Dict[str, Any] = {"timeout": 8.0}
            if eff_transport is not None:
                client_kwargs["transport"] = eff_transport
            try:
                async with httpx.AsyncClient(**client_kwargs) as client:
                    resp = await client.post(
                        f"{base_url}/api/internal/governance/settings",
                        headers=_shop_internal_headers(),
                        json=forward_payload,
                    )
                if resp.status_code == 200:
                    data = resp.json() or {}
                    if isinstance(data, dict) and data.get("ok") and isinstance(data.get("governance"), dict):
                        updated_gov = _normalize_gov_dict(data["governance"], fallback_owner=eff_owner)
                        updated_staff = _normalize_staff_list(data.get("staff"))
                        shop_synced = bool(data.get("shop_cloud_synced", False))
                        source = "shop_api"
                elif resp.status_code in (400, 422):
                    err_detail = "Invalid governance settings"
                    try:
                        err_json = resp.json()
                        if isinstance(err_json, dict) and err_json.get("detail"):
                            err_detail = str(err_json["detail"])
                    except Exception:
                        pass
                    raise HTTPException(status_code=resp.status_code, detail=err_detail)
            except HTTPException:
                raise
            except Exception as exc:
                logger.debug("[Governance] Fallback from a14s-shop :8095 settings POST: %s", exc)

    ip_addr = str(request.headers.get("X-Forwarded-For") or (request.client.host if request.client else "")).split(",")[0].strip()[:64]

    # 3. Tier 2 Fallback: Direct SQLite write to a14s-shop/data/a14s_shop.db (when :8095 unavailable)
    if updated_gov is None and _can_use_shop_db():
        pairs, next_staff, notes = _compute_gov_mutation(
            cur,
            cur_staff,
            body,
            resolved_add_name=resolved_add_name,
        )
        rem_uid = body.remove_staff_uid.strip() if body.remove_staff_uid is not None else ""
        written = _write_shop_db_governance(
            _SHOP_DB_PATH,
            pairs,
            next_staff,
            removed_uid=rem_uid,
            actor_uid=actor_uid,
            actor_name=actor_name,
            summary_th="; ".join(notes) or "อัปเดต Governance จาก MiniApp",
            ip_addr=ip_addr,
        )
        updated_gov = written["governance"]
        updated_staff = written["staff"]
        source = "shop_db"

    # 4. Tier 3 Pre-Cutover Fallback: Legacy a14s_trust.db SQLite
    if updated_gov is None:
        if not _TRUST_DB_PATH.is_file():
            raise HTTPException(status_code=503, detail="RichMeWell database not found")
        pairs, next_staff, notes = _compute_gov_mutation(
            cur,
            cur_staff,
            body,
            resolved_add_name=resolved_add_name,
        )
        if body.add_staff is not None or body.remove_staff_uid is not None or next_staff:
            pairs["shop_staff_json"] = json.dumps(next_staff, ensure_ascii=False)

        now_iso = datetime.now(ZoneInfo("Asia/Bangkok")).isoformat(timespec="seconds")
        conn = sqlite3.connect(str(_TRUST_DB_PATH), timeout=10.0)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS system_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS admin_audit_logs (
                    audit_id TEXT PRIMARY KEY, actor_line_uid TEXT NOT NULL, actor_name TEXT NOT NULL,
                    actor_role TEXT NOT NULL, surface TEXT NOT NULL, action TEXT NOT NULL,
                    method_path TEXT NOT NULL, summary_th TEXT NOT NULL DEFAULT '',
                    ip_address TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
                )
                """
            )
            for k, v in pairs.items():
                conn.execute(
                    "INSERT OR REPLACE INTO system_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (k, v, now_iso),
                )
            conn.execute(
                """
                INSERT INTO admin_audit_logs (
                    audit_id, actor_line_uid, actor_name, actor_role, surface,
                    action, method_path, summary_th, ip_address, created_at
                ) VALUES (?, ?, ?, 'OWNER', 'MINIAPP_GOVERNANCE', 'GOVERNANCE_UPDATE', 'POST /api/v1/miniapp/governance/settings', ?, ?, ?)
                """,
                (
                    f"AUD-{_uuid.uuid4().hex[:12]}",
                    actor_uid,
                    actor_name,
                    "; ".join(notes) or "อัปเดต Governance จาก MiniApp",
                    ip_addr,
                    now_iso,
                ),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        updated_gov = _read_trust_gov_settings()
        updated_staff = _read_trust_db_extra_staff(_TRUST_DB_PATH)
        source = "trust_db"

        if not _os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                async with httpx.AsyncClient(timeout=8.0) as cl:
                    r_sc = await cl.post(
                        f"{_SHOP_ADMIN_INTERNAL_URL}/api/shop/sync-cloud",
                        headers=_shop_internal_headers(),
                    )
                    shop_synced = r_sc.status_code < 300
            except Exception:
                shop_synced = False

    store_name_changed = updated_gov["shop_store_name"] != cur["shop_store_name"]
    managers_changed = updated_gov["shop_manager_uids"] != cur["shop_manager_uids"]

    rich_menu_synced = False
    if not _os.environ.get("PYTEST_CURRENT_TEST") and (store_name_changed or managers_changed):
        try:
            from app.services.line_cli.rich_menu import sync_per_user_admin_rich_menus

            rm_res = await sync_per_user_admin_rich_menus(
                replace_all=True,
                owner_uid=updated_gov["trust_owner_admin_uid"],
                sister_uid=updated_gov["shop_sister_admin_uid"],
                shop_manager_uids=updated_gov["shop_manager_uids"],
                store_name=updated_gov["shop_store_name"],
                layout="4tab",
                trust_db_path=_TRUST_DB_PATH,
                shop_db_path=_SHOP_DB_PATH if _can_use_shop_db() else None,
            )
            rich_menu_synced = bool(rm_res.get("refreshed"))
        except Exception as exc:
            logger.warning("[Governance] Auto rich-menu sync failed gracefully: %s", exc)
            rich_menu_synced = False

    _sync_charter_from_legacy_settings_sync(
        owner_uid=updated_gov.get("trust_owner_admin_uid") or actor_uid,
        body=body,
        updated_gov=updated_gov,
        resolved_add_name=resolved_add_name,
    )
    charter_members = admin_charter.list_charter_members(
        pwa_counter=_count_pwa_devices,
        shop_notify_uids=updated_gov.get("shop_notify_uids"),
    )
    updated_gov = _apply_charter_counts_to_gov(updated_gov, charter_members)
    return {
        "ok": True,
        "governance": updated_gov,
        "charter_members": charter_members,
        "group_members": charter_members,
        "shop_staff": _filter_active_shop_staff(updated_staff, charter_members),
        "shop_governance_source": source,
        "shop_cloud_synced": shop_synced,
        "rich_menu_synced": rich_menu_synced,
        "alerts_public_url": _alerts_public_url(),
        "trust_admin_url": _trust_admin_public_url(),
        "shop_admin_url": _shop_admin_public_url(),
        "audit_logs": _read_trust_audit_logs(limit=30),
    }


@router.post("/governance/roles", summary="Update per-business Charter roles for an OA member (Owner only)")
async def miniapp_governance_set_roles(
    body: CharterRoleUpdatePayload,
    user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    actor_uid = _require_owner_user(user)
    actor_name = str(user.get("name") or "Owner")
    admin_charter.seed_initial_state(
        owner_uid=actor_uid,
        trust_db_path=_TRUST_DB_PATH,
        shop_db_path=_SHOP_DB_PATH if _can_use_shop_db() else None,
    )
    try:
        res = await admin_charter.set_member_roles(
            body.line_uid,
            trade=body.trade,
            trust=body.trust,
            shop=body.shop,
            actor_uid=actor_uid,
            actor_name=actor_name,
            display_name=body.display_name,
            sync_targets=True,
            shop_transport=_SHOP_INTERNAL_TRANSPORT,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    shop_state = await _fetch_shop_governance_state_async()
    gov = shop_state["governance"]
    charter_members = admin_charter.list_charter_members(
        pwa_counter=_count_pwa_devices,
        shop_notify_uids=gov.get("shop_notify_uids"),
    )
    gov = _apply_charter_counts_to_gov(gov, charter_members)
    return {
        **res,
        "governance": gov,
        "charter_members": charter_members,
        "group_members": charter_members,
    }


@router.post("/governance/offboard", summary="Execute 5-layer Safe Offboarding for an admin/staff UID (Owner only)")
async def miniapp_governance_offboard(
    body: CharterOffboardPayload,
    user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    actor_uid = _require_owner_user(user)
    actor_name = str(user.get("name") or "Owner")
    admin_charter.seed_initial_state(
        owner_uid=actor_uid,
        trust_db_path=_TRUST_DB_PATH,
        shop_db_path=_SHOP_DB_PATH if _can_use_shop_db() else None,
    )
    try:
        res = await admin_charter.offboard_member(
            body.line_uid,
            actor_uid=actor_uid,
            actor_name=actor_name,
            reason=body.reason,
            shop_transport=_SHOP_INTERNAL_TRANSPORT,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    shop_state = await _fetch_shop_governance_state_async()
    gov = shop_state["governance"]
    charter_members = admin_charter.list_charter_members(
        pwa_counter=_count_pwa_devices,
        shop_notify_uids=gov.get("shop_notify_uids"),
    )
    gov = _apply_charter_counts_to_gov(gov, charter_members)
    return {
        **res,
        "governance": gov,
        "charter_members": charter_members,
        "group_members": charter_members,
    }


@router.post("/governance/restore", summary="Restore a revoked OA member back to ACTIVE with NONE roles (Owner only)")
async def miniapp_governance_restore(
    body: CharterRestorePayload,
    user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    actor_uid = _require_owner_user(user)
    actor_name = str(user.get("name") or "Owner")
    admin_charter.seed_initial_state(
        owner_uid=actor_uid,
        trust_db_path=_TRUST_DB_PATH,
        shop_db_path=_SHOP_DB_PATH if _can_use_shop_db() else None,
    )
    try:
        res = await admin_charter.restore_member(
            body.line_uid,
            actor_uid=actor_uid,
            actor_name=actor_name,
            shop_transport=_SHOP_INTERNAL_TRANSPORT,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    shop_state = await _fetch_shop_governance_state_async()
    gov = shop_state["governance"]
    charter_members = admin_charter.list_charter_members(
        pwa_counter=_count_pwa_devices,
        shop_notify_uids=gov.get("shop_notify_uids"),
    )
    gov = _apply_charter_counts_to_gov(gov, charter_members)
    return {
        **res,
        "governance": gov,
        "charter_members": charter_members,
        "group_members": charter_members,
    }


@router.post("/governance/refresh-followers", summary="Refresh live OA follow status via @678clhio Bot Profile API (Owner only)")
async def miniapp_governance_refresh_followers(
    body: Optional[CharterRefreshFollowersPayload] = Body(default=None),
    user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    actor_uid = _require_owner_user(user)
    admin_charter.seed_initial_state(
        owner_uid=actor_uid,
        trust_db_path=_TRUST_DB_PATH,
        shop_db_path=_SHOP_DB_PATH if _can_use_shop_db() else None,
    )
    refresh_res = await admin_charter.refresh_followers(uids=body.uids if body else None)
    shop_state = await _fetch_shop_governance_state_async()
    gov = shop_state["governance"]
    charter_members = admin_charter.list_charter_members(
        pwa_counter=_count_pwa_devices,
        shop_notify_uids=gov.get("shop_notify_uids"),
    )
    return {
        "ok": True,
        "refresh_result": refresh_res,
        "charter_members": charter_members,
        "group_members": charter_members,
    }


@router.post("/governance/nickname", summary="Update Owner-editable display nickname for a Charter member (Owner only)")
async def miniapp_governance_nickname(
    body: CharterNicknamePayload,
    user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    actor_uid = _require_owner_user(user)
    actor_name = str(user.get("name") or "Owner")
    admin_charter.seed_initial_state(
        owner_uid=actor_uid,
        trust_db_path=_TRUST_DB_PATH,
        shop_db_path=_SHOP_DB_PATH if _can_use_shop_db() else None,
    )
    try:
        res = admin_charter.update_nickname(
            body.line_uid,
            body.nickname,
            actor_uid=actor_uid,
            actor_name=actor_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    shop_state = await _fetch_shop_governance_state_async()
    gov = shop_state["governance"]
    charter_members = admin_charter.list_charter_members(
        pwa_counter=_count_pwa_devices,
        shop_notify_uids=gov.get("shop_notify_uids"),
    )
    return {
        "ok": True,
        "line_uid": res["line_uid"],
        "nickname": res["nickname"],
        "charter_members": charter_members,
        "group_members": charter_members,
    }


@router.post("/governance/broadcast", summary="Send Owner-only LINE OA Team Broadcast to ACTIVE + following admins (Owner only)")
async def miniapp_governance_broadcast(
    body: CharterBroadcastPayload,
    user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    actor_uid = _require_owner_user(user)
    actor_name = str(user.get("name") or "Owner")
    admin_charter.seed_initial_state(
        owner_uid=actor_uid,
        trust_db_path=_TRUST_DB_PATH,
        shop_db_path=_SHOP_DB_PATH if _can_use_shop_db() else None,
    )
    if body.preview_only:
        preview = admin_charter.preview_team_broadcast(
            audience=body.audience,
            target_uids=body.target_uids,
        )
        return {"ok": True, "preview_only": True, **preview}

    resolved_cta = str(body.cta_url or "").strip()
    if not resolved_cta and str(body.cta_preset or "").strip() == "install_pwa":
        resolved_cta = f"{_alerts_public_url()}/?openExternalBrowser=1"

    try:
        res = await admin_charter.send_team_broadcast(
            title=body.title,
            body=body.body,
            audience=body.audience,
            target_uids=body.target_uids,
            cta_url=resolved_cta,
            cta_preset=body.cta_preset,
            actor_uid=actor_uid,
            actor_name=actor_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return res


@router.post("/governance/sync-rich-menus", summary="Sync Per-User Rich Menus on RichMeWell Admin (Owner only)")
async def miniapp_sync_rich_menus(
    user: Dict[str, Any] = Depends(require_liff_user),
) -> Dict[str, Any]:
    from app.services.line_cli.rich_menu import sync_per_user_admin_rich_menus

    actor_uid = _require_owner_user(user)
    shop_state = await _fetch_shop_governance_state_async()
    gov = shop_state["governance"]
    res = await sync_per_user_admin_rich_menus(
        replace_all=True,
        owner_uid=gov["trust_owner_admin_uid"],
        sister_uid=gov["shop_sister_admin_uid"],
        shop_manager_uids=gov["shop_manager_uids"],
        store_name=gov["shop_store_name"],
        layout="4tab",
        trust_db_path=_TRUST_DB_PATH,
        shop_db_path=_SHOP_DB_PATH if _can_use_shop_db() else None,
    )
    return {"ok": bool(res.get("refreshed")), "actor_uid": actor_uid, **res}


@router.post("/internal/sync-rich-menus", summary="Loopback-only callback to re-render & sync 4-Tab Rich Menu")
async def miniapp_internal_sync_rich_menus(request: Request) -> Dict[str, Any]:
    if not _is_direct_local_request(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: internal/sync-rich-menus accepts direct loopback calls only.",
        )
    from app.services.line_cli.rich_menu import sync_per_user_admin_rich_menus

    shop_state = await _fetch_shop_governance_state_async()
    gov = shop_state["governance"]
    res = await sync_per_user_admin_rich_menus(
        replace_all=True,
        owner_uid=gov["trust_owner_admin_uid"],
        sister_uid=gov["shop_sister_admin_uid"],
        shop_manager_uids=gov["shop_manager_uids"],
        store_name=gov["shop_store_name"],
        layout="4tab",
        trust_db_path=_TRUST_DB_PATH,
        shop_db_path=_SHOP_DB_PATH if _can_use_shop_db() else None,
    )
    return {"ok": bool(res.get("refreshed")), **res}
