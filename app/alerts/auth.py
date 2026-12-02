"""Authentication & Charter-backed session guard for RichMeWell Alert Hub (PWA).

Supports:
1. Standard LINE Login Web OAuth2 (/auth/line/login -> /auth/callback)
2. Admin Bridge Ticket (/auth/bridge?ticket=...) signed via shared HMAC secret
3. Direct-local Dev Mock mode (ALERTS_DEV_MOCK_UID / MINIAPP_DEV_BYPASS_LOCAL)

Every authenticated request verifies a signed 30-day HttpOnly SameSite=Lax cookie
(``a14s_alerts_sess``) against ``admin_charter.is_session_valid(uid, iat)`` and
``admin_charter.get_authorized_rooms(uid)``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from fastapi import HTTPException, Request, Response, status
import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

ALERTS_SESSION_COOKIE_NAME = "a14s_alerts_sess"
ALERTS_OAUTH_STATE_COOKIE_NAME = "a14s_alerts_oauth_state"
SESSION_TTL_SECONDS = 30 * 86400
OAUTH_STATE_TTL_SECONDS = 600
_SESSION_PREFIX = "al1."
_BRIDGE_PREFIX = "ab1."
_STATE_PREFIX = "as1."
_VALID_ROOMS = ("trade", "trust", "shop")
_PENDING_OAUTH_STATES: Dict[str, Dict[str, Any]] = {}
_MAX_PENDING_OAUTH_STATES = 256

LINE_OAUTH_AUTHORIZE_URL = "https://access.line.me/oauth2/v2.1/authorize"
LINE_OAUTH_TOKEN_URL = "https://api.line.me/oauth2/v2.1/token"
LINE_OAUTH_VERIFY_URL = "https://api.line.me/oauth2/v2.1/verify"
LINE_PROFILE_URL = "https://api.line.me/v2/profile"

_LOCAL_CLIENT_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient", ""})
_PROXY_HEADERS = ("cf-connecting-ip", "x-forwarded-for", "x-real-ip", "forwarded", "via")


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(val: str) -> bytes:
    cleaned = (val or "").strip()
    if not cleaned:
        raise ValueError("empty token part")
    padded = cleaned + ("=" * (-len(cleaned) % 4))
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _base_secret() -> str:
    dispatch_sec = (getattr(settings, "ALERTS_DISPATCH_SECRET", None) or "").strip()
    homelab_sec = (getattr(settings, "HOMELAB_SECRET_KEY", None) or "").strip()
    if dispatch_sec:
        return dispatch_sec
    if homelab_sec and homelab_sec != "change-me-set-in-dotenv":
        return homelab_sec
    return f"{homelab_sec}:{getattr(settings, 'LINE_CHANNEL_SECRET', '')}"


def _candidate_bridge_keys() -> List[bytes]:
    keys: List[bytes] = []
    for raw in (
        getattr(settings, "ALERTS_DISPATCH_SECRET", None),
        getattr(settings, "HOMELAB_SECRET_KEY", None),
        _base_secret(),
    ):
        s = (raw or "").strip()
        if s:
            k = hashlib.sha256(f"a14s_alerts_bridge:{s}".encode("utf-8")).digest()
            if k not in keys:
                keys.append(k)
    return keys


def _session_signing_key() -> bytes:
    return hashlib.sha256(f"a14s_alerts_sess:{_base_secret()}".encode("utf-8")).digest()


def _state_signing_key() -> bytes:
    return hashlib.sha256(f"a14s_alerts_state:{_base_secret()}".encode("utf-8")).digest()


def _sign_token(prefix: str, payload: Dict[str, Any], key: bytes) -> str:
    body = _b64u_encode(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    sig = _b64u_encode(hmac.new(key, body.encode("ascii"), hashlib.sha256).digest())
    return f"{prefix}{body}.{sig}"


def _verify_token(token: str, prefix: str, keys: List[bytes], *, expired_detail: str) -> Dict[str, Any]:
    raw = (token or "").strip()
    if not raw.startswith(prefix):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token prefix")
    rest = raw[len(prefix) :]
    parts = rest.split(".", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed token")
    body_b64, sig_b64 = parts

    matched = False
    for key in keys:
        expected = _b64u_encode(hmac.new(key, body_b64.encode("ascii"), hashlib.sha256).digest())
        if hmac.compare_digest(sig_b64, expected):
            matched = True
            break
    if not matched:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token signature")

    try:
        claims = json.loads(_b64u_decode(body_b64).decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unreadable token payload")
    if not isinstance(claims, dict):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed token claims")

    try:
        exp = float(claims.get("exp") or 0)
    except (TypeError, ValueError):
        exp = 0.0
    if exp <= time.time():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=expired_detail)
    return claims


# ── Host & Request Helpers ────────────────────────────────────────────────


def _public_hosts_set() -> set[str]:
    raw = str(getattr(settings, "ALERTS_PUBLIC_HOSTS", "alerts.a14s.dev") or "")
    return {h.strip().lower().split(":", 1)[0] for h in raw.split(",") if h.strip()}


def is_alerts_public_host(request: Request) -> bool:
    raw_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    host = raw_host.split(",", 1)[0].strip().lower().split(":", 1)[0]
    if not host:
        return False
    return host in _public_hosts_set() or host.startswith("alerts.")


def alerts_root_path(request: Request) -> str:
    return "/" if is_alerts_public_host(request) else "/alerts/"


def _external_origin(request: Request) -> str:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",", 1)[0].strip()
    host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
        or ""
    ).split(",", 1)[0].strip()
    if host:
        return f"{proto}://{host}"
    return str(getattr(settings, "ALERTS_PUBLIC_BASE_URL", "https://alerts.a14s.dev")).rstrip("/")


def is_https_request(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").split(",", 1)[0].strip().lower()
    return proto == "https"


def _is_direct_local_request(request: Request) -> bool:
    for header in _PROXY_HEADERS:
        if request.headers.get(header):
            return False
    client_host = request.client.host if request.client else ""
    return client_host in _LOCAL_CLIENT_HOSTS


def resolve_line_login_client_id() -> str:
    dedicated = (
        getattr(settings, "ALERTS_LINE_LOGIN_CHANNEL_ID", None)
        or os.environ.get("ALERTS_LINE_LOGIN_CHANNEL_ID")
        or ""
    ).strip()
    if dedicated:
        return dedicated
    explicit = (getattr(settings, "LINE_LOGIN_CHANNEL_ID", None) or os.environ.get("LINE_LOGIN_CHANNEL_ID") or "").strip()
    if explicit:
        return explicit
    liff_id = (getattr(settings, "LIFF_ID", None) or "").strip()
    if "-" in liff_id:
        return liff_id.split("-", 1)[0].strip()
    return ""


def resolve_line_login_client_secret() -> str:
    return (
        getattr(settings, "ALERTS_LINE_LOGIN_CHANNEL_SECRET", None)
        or os.environ.get("ALERTS_LINE_LOGIN_CHANNEL_SECRET")
        or getattr(settings, "LINE_LOGIN_CHANNEL_SECRET", None)
        or os.environ.get("LINE_LOGIN_CHANNEL_SECRET")
        or ""
    ).strip()


def resolve_oauth_callback_url(request: Request) -> str:
    origin = _external_origin(request)
    if is_alerts_public_host(request):
        return f"{origin}/auth/callback"
    return f"{origin}/alerts/auth/callback"


# ── Charter Contract Helpers ──────────────────────────────────────────────


def _get_charter_module() -> Any:
    try:
        from app.services import admin_charter

        return admin_charter
    except Exception:
        return None


def charter_is_session_valid(line_uid: str, issued_at_ts: int) -> bool:
    mod = _get_charter_module()
    if mod is None:
        return False
    fn = getattr(mod, "is_session_valid", None)
    if callable(fn):
        try:
            return bool(fn(line_uid, int(issued_at_ts)))
        except Exception as exc:
            logger.warning("admin_charter.is_session_valid failed: %s", exc)
            return False
    singleton = getattr(mod, "admin_charter", None)
    if singleton is not None and callable(getattr(singleton, "is_session_valid", None)):
        try:
            return bool(singleton.is_session_valid(line_uid, int(issued_at_ts)))
        except Exception as exc:
            logger.warning("admin_charter.admin_charter.is_session_valid failed: %s", exc)
            return False
    return False


def charter_get_authorized_rooms(line_uid: str) -> List[str]:
    mod = _get_charter_module()
    if mod is None:
        return []
    raw_rooms: Any = []
    fn = getattr(mod, "get_authorized_rooms", None)
    if callable(fn):
        try:
            raw_rooms = fn(line_uid)
        except Exception as exc:
            logger.warning("admin_charter.get_authorized_rooms failed: %s", exc)
            return []
    else:
        singleton = getattr(mod, "admin_charter", None)
        if singleton is not None and callable(getattr(singleton, "get_authorized_rooms", None)):
            try:
                raw_rooms = singleton.get_authorized_rooms(line_uid)
            except Exception as exc:
                logger.warning("admin_charter.admin_charter.get_authorized_rooms failed: %s", exc)
                return []
    if not isinstance(raw_rooms, (list, tuple, set)):
        return []
    seen: set[str] = set()
    ordered: List[str] = []
    for room in raw_rooms:
        norm = str(room or "").strip().lower()
        if norm in _VALID_ROOMS and norm not in seen:
            seen.add(norm)
            ordered.append(norm)
    return ordered


def charter_enrich_profile(line_uid: str) -> Dict[str, Any]:
    mod = _get_charter_module()
    if mod is None:
        return {}
    try:
        singleton = getattr(mod, "admin_charter", None)
        getter = getattr(mod, "get_member", None) or (
            getattr(singleton, "get_member", None) if singleton is not None else None
        )
        if callable(getter):
            member = getter(line_uid)
            if isinstance(member, dict):
                return {
                    "name": member.get("display_name") or "",
                    "picture": member.get("picture_url"),
                    "roles": member.get("roles") or {},
                }
        lister = getattr(mod, "list_charter_members", None) or (
            getattr(singleton, "list_charter_members", None) if singleton is not None else None
        )
        if callable(lister):
            for member in lister() or []:
                if isinstance(member, dict) and str(member.get("line_uid") or "").strip() == line_uid:
                    return {
                        "name": member.get("display_name") or "",
                        "picture": member.get("picture_url"),
                        "roles": member.get("roles") or {},
                    }
    except Exception:
        pass
    return {}


# ── Cookie & Token Management ─────────────────────────────────────────────


def issue_alerts_session_token(
    line_uid: str,
    *,
    name: str = "",
    picture: Optional[str] = None,
    auth_mode: str = "line_login",
    ttl_seconds: int = SESSION_TTL_SECONDS,
    issued_at: Optional[int] = None,
) -> Tuple[str, int]:
    uid = (line_uid or "").strip()
    if not uid:
        raise ValueError("line_uid is required")
    now = int(issued_at if issued_at is not None else time.time())
    exp = now + max(60, int(ttl_seconds))
    claims = {
        "sub": uid,
        "name": (name or uid).strip(),
        "picture": picture,
        "iat": now,
        "exp": exp,
        "auth_mode": auth_mode,
    }
    return _sign_token(_SESSION_PREFIX, claims, _session_signing_key()), exp


def verify_alerts_session_token(token: str) -> Dict[str, Any]:
    claims = _verify_token(
        token,
        _SESSION_PREFIX,
        [_session_signing_key()],
        expired_detail="Alert session cookie has expired",
    )
    uid = str(claims.get("sub") or "").strip()
    if not uid:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session missing subject")
    return claims


def issue_bridge_ticket(
    line_uid: str,
    *,
    name: str = "",
    picture: Optional[str] = None,
    ttl_seconds: int = 120,
) -> str:
    uid = (line_uid or "").strip()
    if not uid:
        raise ValueError("line_uid is required")
    now = int(time.time())
    claims = {
        "sub": uid,
        "name": (name or uid).strip(),
        "picture": picture,
        "iat": now,
        "exp": now + max(30, int(ttl_seconds)),
        "jti": secrets.token_hex(8),
    }
    return _sign_token(_BRIDGE_PREFIX, claims, _candidate_bridge_keys()[0])


def verify_bridge_ticket(ticket: str) -> Dict[str, Any]:
    claims = _verify_token(
        ticket,
        _BRIDGE_PREFIX,
        _candidate_bridge_keys(),
        expired_detail="Bridge ticket has expired",
    )
    uid = str(claims.get("sub") or "").strip()
    if not uid:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Bridge ticket missing subject")
    return claims


def set_session_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        key=ALERTS_SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        max_age=SESSION_TTL_SECONDS,
        path="/",
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(
        key=ALERTS_SESSION_COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        path="/",
    )


def _prune_pending_oauth_states(now_ts: int) -> None:
    expired = [k for k, v in _PENDING_OAUTH_STATES.items() if int(v.get("exp") or 0) <= now_ts]
    for k in expired:
        _PENDING_OAUTH_STATES.pop(k, None)
    while len(_PENDING_OAUTH_STATES) >= _MAX_PENDING_OAUTH_STATES:
        oldest = next(iter(_PENDING_OAUTH_STATES))
        _PENDING_OAUTH_STATES.pop(oldest, None)


def build_line_oauth_authorize(request: Request) -> Tuple[str, str]:
    client_id = resolve_line_login_client_id()
    if not client_id:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LINE_LOGIN_CHANNEL_ID or LIFF_ID is not configured on gateway",
        )
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(16)
    redirect_uri = resolve_oauth_callback_url(request)
    now = int(time.time())
    state_claims = {
        "state": state,
        "nonce": nonce,
        "redirect_uri": redirect_uri,
        "iat": now,
        "exp": now + OAUTH_STATE_TTL_SECONDS,
    }
    _prune_pending_oauth_states(now)
    _PENDING_OAUTH_STATES[state] = dict(state_claims)
    signed_state = _sign_token(
        _STATE_PREFIX,
        state_claims,
        _state_signing_key(),
    )
    params = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "scope": "profile openid",
            "nonce": nonce,
        }
    )
    return f"{LINE_OAUTH_AUTHORIZE_URL}?{params}", signed_state


def verify_oauth_state_cookie(cookie_val: Optional[str], returned_state: Optional[str]) -> Dict[str, Any]:
    if not returned_state:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing OAuth CSRF state")
    clean_state = str(returned_state)
    now = int(time.time())
    _prune_pending_oauth_states(now)
    if cookie_val:
        claims = _verify_token(
            cookie_val,
            _STATE_PREFIX,
            [_state_signing_key()],
            expired_detail="OAuth state expired",
        )
        expected_state = str(claims.get("state") or "")
        if not expected_state or not hmac.compare_digest(expected_state, clean_state):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="OAuth CSRF state mismatch")
        _PENDING_OAUTH_STATES.pop(clean_state, None)
        return claims

    # Mobile fallback (Android LINE app auto-login / iOS PWA context switch):
    # Accept a freshly-issued single-use server-side state when the browser handoff drops the state cookie.
    pending = _PENDING_OAUTH_STATES.pop(clean_state, None)
    if not pending:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing OAuth CSRF state")
    if int(pending.get("exp") or 0) <= now:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="OAuth state expired")
    return pending


async def exchange_line_oauth_code(
    *,
    code: str,
    redirect_uri: str,
    nonce: Optional[str] = None,
) -> Dict[str, Any]:
    client_id = resolve_line_login_client_id()
    client_secret = resolve_line_login_client_secret()
    if not client_id or not client_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LINE_LOGIN_CHANNEL_ID and LINE_LOGIN_CHANNEL_SECRET must be configured",
        )

    async with httpx.AsyncClient(timeout=10.0) as client:
        tok_resp = await client.post(
            LINE_OAUTH_TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
        if tok_resp.status_code != 200:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="LINE Login token exchange failed",
            )
        tok_data = tok_resp.json()
        id_token = str(tok_data.get("id_token") or "").strip()
        access_token = str(tok_data.get("access_token") or "").strip()

        if id_token:
            verify_payload: Dict[str, str] = {"id_token": id_token, "client_id": client_id}
            if nonce:
                verify_payload["nonce"] = nonce
            ver_resp = await client.post(LINE_OAUTH_VERIFY_URL, data=verify_payload)
            if ver_resp.status_code != 200:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="LINE Login id_token verification failed",
                )
            claims = ver_resp.json()
            uid = str(claims.get("sub") or "").strip()
            if not uid:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="LINE Login id_token missing subject",
                )
            return {
                "sub": uid,
                "name": str(claims.get("name") or uid),
                "picture": claims.get("picture"),
            }

        if access_token:
            prof_resp = await client.get(
                LINE_PROFILE_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if prof_resp.status_code != 200:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="LINE profile fetch failed",
                )
            prof = prof_resp.json()
            uid = str(prof.get("userId") or "").strip()
            if not uid:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="LINE profile missing userId",
                )
            return {
                "sub": uid,
                "name": str(prof.get("displayName") or uid),
                "picture": prof.get("pictureUrl"),
            }

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="LINE Login returned no credentials")


def resolve_dev_mock_uid(request: Request) -> Optional[Tuple[str, str]]:
    """Return (uid, auth_mode) for direct-local dev/Playwright mode when explicitly configured."""
    if not _is_direct_local_request(request):
        return None
    mock_uid = (
        getattr(settings, "ALERTS_DEV_MOCK_UID", None)
        or os.environ.get("ALERTS_DEV_MOCK_UID")
        or ""
    ).strip()
    if mock_uid:
        return mock_uid, "dev_mock"
    if getattr(settings, "MINIAPP_DEV_BYPASS_LOCAL", False):
        admin_uid = (getattr(settings, "LINE_ADMIN_USER_ID", None) or "").strip()
        if admin_uid:
            return admin_uid, "local_dev"
    return None


def validate_charter_access(uid: str, iat: int) -> List[str]:
    """Validate session against ``admin_charter`` and return authorized rooms (or raise 401/403)."""
    if not charter_is_session_valid(uid, iat):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session revoked or invalid in admin charter",
        )
    rooms = charter_get_authorized_rooms(uid)
    if not rooms:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No authorized alert rooms for this LINE account",
        )
    return rooms


async def resolve_optional_alerts_user(request: Request) -> Optional[Dict[str, Any]]:
    """Return authenticated user context if present & valid, else None (never raises for missing session)."""
    try:
        return await require_alerts_user(request)
    except HTTPException:
        return None


async def require_alerts_user(request: Request) -> Dict[str, Any]:
    """Authenticate caller from ``a14s_alerts_sess`` cookie (or dev mock) and check Charter on every request."""
    cookie_token = (request.cookies.get(ALERTS_SESSION_COOKIE_NAME) or "").strip()
    if cookie_token:
        claims = verify_alerts_session_token(cookie_token)
        uid = str(claims["sub"]).strip()
        iat = int(claims.get("iat") or 0)
        rooms = validate_charter_access(uid, iat)
        profile = charter_enrich_profile(uid)
        name = str(claims.get("name") or "")
        if (not name or name == uid) and profile.get("name"):
            name = str(profile["name"])
        return {
            "uid": uid,
            "name": name or uid,
            "picture": claims.get("picture") or profile.get("picture"),
            "iat": iat,
            "authorized_rooms": rooms,
            "roles": profile.get("roles") or {},
            "auth_mode": str(claims.get("auth_mode") or "cookie"),
        }

    dev = resolve_dev_mock_uid(request)
    if dev:
        uid, auth_mode = dev
        now = int(time.time())
        rooms = validate_charter_access(uid, now)
        profile = charter_enrich_profile(uid)
        return {
            "uid": uid,
            "name": str(profile.get("name") or uid),
            "picture": profile.get("picture"),
            "iat": now,
            "authorized_rooms": rooms,
            "roles": profile.get("roles") or {},
            "auth_mode": auth_mode,
        }

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required for Alert Hub",
    )
