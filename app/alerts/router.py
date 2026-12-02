"""FastAPI router for RichMeWell Alert Hub PWA (/alerts/*) & cross-repo HMAC dispatch (/api/v1/alerts/dispatch)."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from pathlib import Path, PurePosixPath
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.alerts.auth import (
    ALERTS_OAUTH_STATE_COOKIE_NAME,
    alerts_root_path,
    build_line_oauth_authorize,
    charter_get_authorized_rooms,
    charter_is_session_valid,
    clear_session_cookie,
    exchange_line_oauth_code,
    is_alerts_public_host,
    is_https_request,
    issue_alerts_session_token,
    require_alerts_user,
    resolve_line_login_client_id,
    resolve_optional_alerts_user,
    set_session_cookie,
    verify_bridge_ticket,
    verify_oauth_state_cookie,
)
from app.alerts.service import dispatch_alert, send_test_push_for_user
from app.alerts.store import VALID_ROOMS, VALID_SEVERITIES, alerts_store, ensure_offboard_hook_registered
from app.core.config import settings
from app.services import web_push
from app.services.admin_charter import admin_charter

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
ICONS_DIR = STATIC_DIR / "icons"

_NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
}
_DISPATCH_REPLAY_WINDOW_SEC = 300

router = APIRouter(prefix="/alerts", tags=["alerts-pwa"])
dispatch_router = APIRouter(tags=["alerts-dispatch"])


class PushSubscriptionKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubscriptionCreate(BaseModel):
    endpoint: str
    keys: Optional[PushSubscriptionKeys] = None
    p256dh: Optional[str] = None
    auth: Optional[str] = None
    device_label: str = ""


class RoomPreferenceUpdate(BaseModel):
    muted: bool = False
    min_severity: str = "info"


class CrossRepoAlertDispatchPayload(BaseModel):
    room: str
    severity: str
    title: str
    body: str
    event_key: str = ""
    action_url: str = ""
    dedup_key: str = ""
    target_uids: Optional[List[str]] = None
    meta: Dict[str, Any] = Field(default_factory=dict)


def _compute_asset_version() -> str:
    digest = hashlib.sha256()
    for path in sorted(STATIC_DIR.rglob("*")):
        if path.is_file() and path.suffix in {".html", ".css", ".js"}:
            st = path.stat()
            rel = path.relative_to(STATIC_DIR).as_posix()
            digest.update(f"{rel}:{st.st_size}:{st.st_mtime_ns}\n".encode("utf-8"))
    return digest.hexdigest()[:10]


def _mask_push_endpoint(endpoint: str) -> str:
    ep = str(endpoint or "").strip()
    if not ep:
        return ""
    try:
        parsed = urlparse(ep)
        host = (parsed.hostname or "").lower()
        tail = parsed.path.rstrip("/").rsplit("/", 1)[-1]
        short_tail = tail[-14:] if len(tail) > 14 else tail
        if "fcm.googleapis.com" in host:
            provider = "FCM"
        elif "push.apple.com" in host:
            provider = "Apple Push"
        elif "mozilla.com" in host:
            provider = "Mozilla Push"
        elif "notify.windows.com" in host:
            provider = "Windows Push"
        else:
            provider = host or "Web Push"
        return f"{provider} · ...{short_tail}" if short_tail else provider
    except Exception:
        tail = ep[-14:] if len(ep) > 14 else ep
        return f"...{tail}"


def _serialize_subscription_public(sub: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": sub.get("id"),
        "device_label": sub.get("device_label") or "",
        "user_agent": sub.get("user_agent") or "",
        "endpoint_preview": _mask_push_endpoint(str(sub.get("endpoint") or "")),
        "created_at": sub.get("created_at"),
        "last_used_at": sub.get("last_used_at"),
    }


def _dispatch_secrets() -> List[str]:
    secrets_out: List[str] = []
    for raw in (
        getattr(settings, "ALERTS_DISPATCH_SECRET", None),
        getattr(settings, "HOMELAB_SECRET_KEY", None),
    ):
        val = (raw or "").strip()
        if val and val != "change-me-set-in-dotenv" and val not in secrets_out:
            secrets_out.append(val)
    # In local test environments HOMELAB_SECRET_KEY may still be its default string
    if not secrets_out:
        fallback = (getattr(settings, "HOMELAB_SECRET_KEY", None) or "").strip()
        if fallback:
            secrets_out.append(fallback)
    return secrets_out


# ── PWA Shell, Manifest, Service Worker, Static & Icons ───────────────────


@router.get("", include_in_schema=False)
@router.get("/", include_in_schema=False)
async def serve_alerts_shell(request: Request) -> HTMLResponse:
    ensure_offboard_hook_registered()
    base = alerts_root_path(request)
    ver = _compute_asset_version()
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace("__ALERTS_BASE__", base).replace("__ALERTS_VER__", ver)
    return HTMLResponse(content=html, headers=dict(_NO_CACHE_HEADERS))


@router.get("/manifest.json", include_in_schema=False)
async def serve_alerts_manifest(request: Request) -> JSONResponse:
    base = alerts_root_path(request)
    payload = {
        "name": "RichMeWell Alert Hub",
        "short_name": "RMW Alerts",
        "description": "ศูนย์แจ้งเตือนแบบเรียลไทม์สำหรับ Trade, Trust และ Shop",
        "start_url": base,
        "scope": base,
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#F7F5F0",
        "theme_color": "#1B4332",
        "icons": [
            {
                "src": f"{base}icons/icon-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": f"{base}icons/icon-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any maskable",
            },
        ],
    }
    return JSONResponse(
        content=payload,
        media_type="application/manifest+json",
        headers=dict(_NO_CACHE_HEADERS),
    )


@router.get("/sw.js", include_in_schema=False)
async def serve_alerts_sw() -> FileResponse:
    sw_path = STATIC_DIR / "sw.js"
    if not sw_path.is_file():
        raise HTTPException(status_code=404, detail="Service worker not found")
    return FileResponse(
        sw_path,
        media_type="application/javascript",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
        },
    )


@router.get("/icons/{filename}", include_in_schema=False)
async def serve_alerts_icon(filename: str) -> FileResponse:
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=404)
    target = (ICONS_DIR / filename).resolve()
    if ICONS_DIR.resolve() not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="Icon not found")
    return FileResponse(target, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/static/{file_path:path}", include_in_schema=False)
async def serve_alerts_static(file_path: str) -> FileResponse:
    clean = file_path.lstrip("/")
    if not clean or ".." in PurePosixPath(clean).parts:
        raise HTTPException(status_code=404)
    target = (STATIC_DIR / clean).resolve()
    static_root = STATIC_DIR.resolve()
    if static_root not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="Static file not found")
    return FileResponse(target, headers=dict(_NO_CACHE_HEADERS))


# ── Auth Endpoints ────────────────────────────────────────────────────────


@router.get("/auth/line/login", include_in_schema=False)
async def alerts_line_login(request: Request) -> RedirectResponse:
    auth_url, signed_state = build_line_oauth_authorize(request)
    resp = RedirectResponse(url=auth_url, status_code=status.HTTP_302_FOUND)
    resp.set_cookie(
        key=ALERTS_OAUTH_STATE_COOKIE_NAME,
        value=signed_state,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        max_age=600,
        path="/",
    )
    return resp


@router.get("/auth/callback", include_in_schema=False)
async def alerts_line_callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    error_description: Optional[str] = None,
) -> Response:
    base = alerts_root_path(request)
    if error:
        desc = quote((error_description or error)[:120])
        resp = RedirectResponse(url=f"{base}?auth_error={desc}", status_code=status.HTTP_302_FOUND)
        resp.delete_cookie(ALERTS_OAUTH_STATE_COOKIE_NAME, path="/")
        return resp

    if not code:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing authorization code")

    state_claims = verify_oauth_state_cookie(request.cookies.get(ALERTS_OAUTH_STATE_COOKIE_NAME), state)
    profile = await exchange_line_oauth_code(
        code=code,
        redirect_uri=str(state_claims.get("redirect_uri") or ""),
        nonce=state_claims.get("nonce"),
    )
    uid = str(profile["sub"]).strip()
    now = int(time.time())
    if not charter_is_session_valid(uid, now) or not charter_get_authorized_rooms(uid):
        resp_denied = JSONResponse(
            {"detail": "LINE account is revoked or not authorized for Alert Hub"},
            status_code=status.HTTP_403_FORBIDDEN,
        )
        clear_session_cookie(resp_denied, request)
        resp_denied.delete_cookie(ALERTS_OAUTH_STATE_COOKIE_NAME, path="/")
        return resp_denied

    try:
        await admin_charter.fetch_and_record_oa_profile(
            uid,
            "login",
            fallback_display_name=str(profile.get("name") or ""),
            fallback_picture_url=str(profile.get("picture") or ""),
        )
    except Exception as exc:
        logger.debug("[Alerts] Charter profile refresh on login skipped: %s", exc)

    charter_member = admin_charter.get_member(uid) or {}
    resolved_name = str(profile.get("name") or charter_member.get("display_name") or uid)
    resolved_picture = profile.get("picture") or charter_member.get("picture_url") or None

    token, _exp = issue_alerts_session_token(
        uid,
        name=resolved_name,
        picture=resolved_picture,
        auth_mode="line_login",
        issued_at=now,
    )
    resp = RedirectResponse(url=base, status_code=status.HTTP_302_FOUND)
    set_session_cookie(resp, request, token)
    resp.delete_cookie(ALERTS_OAUTH_STATE_COOKIE_NAME, path="/")
    return resp


@router.get("/auth/bridge", include_in_schema=False)
async def alerts_bridge_login(
    request: Request,
    ticket: str = "",
    format: Optional[str] = None,
) -> Response:
    claims = verify_bridge_ticket(ticket)
    uid = str(claims["sub"]).strip()
    iat = int(claims.get("iat") or time.time())
    if not charter_is_session_valid(uid, iat):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account revoked in admin charter")
    rooms = charter_get_authorized_rooms(uid)
    if not rooms:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No authorized alert rooms")

    token, exp = issue_alerts_session_token(
        uid,
        name=str(claims.get("name") or uid),
        picture=claims.get("picture"),
        auth_mode="bridge",
    )
    if format == "json":
        resp: Response = JSONResponse({"ok": True, "uid": uid, "authorized_rooms": rooms, "exp": exp})
    else:
        resp = RedirectResponse(url=alerts_root_path(request), status_code=status.HTTP_302_FOUND)
    set_session_cookie(resp, request, token)
    return resp


@router.post("/auth/logout")
async def alerts_logout(request: Request) -> JSONResponse:
    resp = JSONResponse({"ok": True})
    clear_session_cookie(resp, request)
    return resp


def _enrich_alert_user_profile(user: Dict[str, Any]) -> Dict[str, Any]:
    uid = str(user.get("uid") or "").strip()
    member = admin_charter.get_member(uid) if uid else None
    member_name = str((member or {}).get("display_name") or "").strip()
    member_pic = str((member or {}).get("picture_url") or "").strip()
    member_nick = str((member or {}).get("nickname") or "").strip()
    session_name = str(user.get("name") or "").strip()
    session_pic = str(user.get("picture") or "").strip()
    resolved_name = (
        member_name
        if (member_name and member_name != uid and (not session_name or session_name == uid or user.get("auth_mode") == "bridge"))
        else (session_name or member_name or uid)
    )
    resolved_pic = session_pic or member_pic or None
    return {
        "uid": uid,
        "name": resolved_name,
        "nickname": member_nick,
        "picture": resolved_pic,
        "authorized_rooms": user["authorized_rooms"],
        "roles": user.get("roles") or {},
        "auth_mode": user["auth_mode"],
    }


@router.get("/api/session")
async def alerts_session_status(request: Request) -> Dict[str, Any]:
    """Non-failing session probe for the PWA shell (returns 200 even when signed out)."""
    user = await resolve_optional_alerts_user(request)
    base = alerts_root_path(request)
    line_login_configured = bool(resolve_line_login_client_id())
    if user is None:
        return {
            "authenticated": False,
            "base_path": base,
            "public_host": is_alerts_public_host(request),
            "line_login_configured": line_login_configured,
        }
    return {
        "authenticated": True,
        "base_path": base,
        "public_host": is_alerts_public_host(request),
        "line_login_configured": line_login_configured,
        "user": _enrich_alert_user_profile(user),
    }


@router.get("/api/me")
async def alerts_me(user: Dict[str, Any] = Depends(require_alerts_user)) -> Dict[str, Any]:
    return _enrich_alert_user_profile(user)


# ── Protected Push Subscriptions & Rooms API ──────────────────────────────


@router.get("/api/vapid-public-key")
async def alerts_vapid_public_key(_user: Dict[str, Any] = Depends(require_alerts_user)) -> Dict[str, Any]:
    keys = web_push.load_or_create_vapid_keys()
    return {
        "public_key": keys["public_key"],
        "publicKey": keys["public_key"],
    }


@router.get("/api/subscriptions")
async def alerts_list_subscriptions(user: Dict[str, Any] = Depends(require_alerts_user)) -> Dict[str, Any]:
    subs = alerts_store.list_user_subscriptions(user["uid"])
    return {
        "subscriptions": [_serialize_subscription_public(s) for s in subs],
        "count": len(subs),
    }


@router.post("/api/subscriptions")
async def alerts_register_subscription(
    request: Request,
    payload: PushSubscriptionCreate,
    user: Dict[str, Any] = Depends(require_alerts_user),
) -> Dict[str, Any]:
    endpoint = (payload.endpoint or "").strip()
    if not (endpoint.startswith("https://") or endpoint.startswith("http://")):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid push subscription endpoint")

    p256dh = (payload.p256dh or (payload.keys.p256dh if payload.keys else "") or "").strip()
    auth_tok = (payload.auth or (payload.keys.auth if payload.keys else "") or "").strip()
    if not p256dh or not auth_tok:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing subscription keys (p256dh/auth)")

    ua = request.headers.get("user-agent", "")
    sub = alerts_store.upsert_subscription(
        line_uid=user["uid"],
        endpoint=endpoint,
        p256dh=p256dh,
        auth=auth_tok,
        device_label=payload.device_label,
        user_agent=ua,
    )
    return {"ok": True, "subscription": _serialize_subscription_public(sub)}


@router.delete("/api/subscriptions/{sub_id}")
async def alerts_delete_subscription(
    sub_id: str,
    user: Dict[str, Any] = Depends(require_alerts_user),
) -> Dict[str, Any]:
    deleted = alerts_store.delete_subscription(sub_id, line_uid=user["uid"])
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Subscription not found")
    return {"ok": True, "deleted_id": sub_id}


@router.post("/api/subscriptions/test")
async def alerts_test_subscription(user: Dict[str, Any] = Depends(require_alerts_user)) -> Dict[str, Any]:
    return await send_test_push_for_user(
        user["uid"],
        authorized_rooms=user["authorized_rooms"],
    )


def _require_room_access(room: str, user: Dict[str, Any]) -> str:
    norm = (room or "").strip().lower()
    if norm not in VALID_ROOMS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown alert room '{room}'")
    if norm not in user["authorized_rooms"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"You do not have permission to access room '#{norm}'",
        )
    return norm


@router.get("/api/rooms")
async def alerts_list_rooms(user: Dict[str, Any] = Depends(require_alerts_user)) -> Dict[str, Any]:
    rooms = alerts_store.get_rooms_summary(user["uid"], user["authorized_rooms"])
    total_unread = sum(int(r["unread_count"]) for r in rooms)
    return {"rooms": rooms, "total_unread": total_unread}


@router.get("/api/rooms/{room}/messages")
async def alerts_room_messages(
    room: str,
    limit: int = 50,
    before_ts: Optional[int] = None,
    user: Dict[str, Any] = Depends(require_alerts_user),
) -> Dict[str, Any]:
    norm = _require_room_access(room, user)
    messages = alerts_store.list_room_messages(norm, limit=limit, before_ts=before_ts)
    pref = alerts_store.get_room_preferences(user["uid"], norm)
    unread = alerts_store.get_room_unread_count(user["uid"], norm)
    return {
        "room": norm,
        "messages": messages,
        "unread_count": unread,
        "preferences": pref,
    }


@router.post("/api/rooms/{room}/read")
async def alerts_mark_room_read(
    room: str,
    user: Dict[str, Any] = Depends(require_alerts_user),
) -> Dict[str, Any]:
    norm = _require_room_access(room, user)
    res = alerts_store.mark_room_read(user["uid"], norm)
    return {"ok": True, "room": norm, "last_read_at": res["last_read_at"], "unread_count": 0}


@router.put("/api/rooms/{room}/preferences")
async def alerts_update_room_preferences(
    room: str,
    payload: RoomPreferenceUpdate,
    user: Dict[str, Any] = Depends(require_alerts_user),
) -> Dict[str, Any]:
    norm = _require_room_access(room, user)
    sev = (payload.min_severity or "").strip().lower()
    if sev not in VALID_SEVERITIES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"min_severity must be one of {VALID_SEVERITIES}",
        )
    pref = alerts_store.set_room_preferences(
        user["uid"],
        norm,
        muted=bool(payload.muted),
        min_severity=sev,
    )
    return {"ok": True, "preferences": pref}


# ── Cross-Repo HMAC Dispatch Endpoint ─────────────────────────────────────


@dispatch_router.post("/api/v1/alerts/dispatch")
async def cross_repo_dispatch_alert(request: Request) -> Dict[str, Any]:
    ts_raw = (request.headers.get("X-Alerts-Timestamp") or "").strip()
    sig_raw = (request.headers.get("X-Alerts-Signature") or "").strip()
    if not ts_raw or not sig_raw:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing alerts HMAC headers")
    try:
        ts_val = int(ts_raw)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid X-Alerts-Timestamp")

    now = int(time.time())
    if abs(now - ts_val) > _DISPATCH_REPLAY_WINDOW_SEC:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Alerts dispatch timestamp expired")

    secrets_list = _dispatch_secrets()
    if not secrets_list:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Alerts dispatch secret not configured")

    raw_body = await request.body()
    sig_hex = sig_raw[7:].strip() if sig_raw.lower().startswith("sha256=") else sig_raw
    signed_msg = f"{ts_raw}.".encode("utf-8") + raw_body
    sig_ok = any(
        hmac.compare_digest(
            sig_hex.lower(),
            hmac.new(secret.encode("utf-8"), signed_msg, hashlib.sha256).hexdigest().lower(),
        )
        for secret in secrets_list
    )
    if not sig_ok:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid X-Alerts-Signature")

    try:
        body_json = json.loads(raw_body.decode("utf-8"))
        payload = CrossRepoAlertDispatchPayload.model_validate(body_json)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Invalid alert payload: {exc}")

    try:
        res = await dispatch_alert(
            room=payload.room,
            severity=payload.severity,
            title=payload.title,
            body=payload.body,
            event_key=payload.event_key,
            action_url=payload.action_url,
            dedup_key=payload.dedup_key,
            target_uids=payload.target_uids,
            meta=payload.meta,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))

    return {
        "ok": True,
        "alert_id": res["alert_id"],
        "room": res["room"],
        "recipients": res["recipients"],
        "web_push_sent": res["web_push_sent"],
        "web_push_pruned": res["web_push_pruned"],
    }
