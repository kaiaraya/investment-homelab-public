"""Room-based PWA Alert Dispatch Service (Charter RBAC + Preferences + Concurrent Web Push)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional, Sequence

import httpx

from app.alerts.store import (
    VALID_ROOMS,
    VALID_SEVERITIES,
    AlertsStore,
    alerts_store,
    ensure_offboard_hook_registered,
)
from app.core.config import settings
from app.services import web_push

logger = logging.getLogger(__name__)

_SEVERITY_RANK: Dict[str, int] = {
    "info": 0,
    "warning": 1,
    "critical": 2,
}


def _charter_list_room_recipient_uids(room: str) -> List[str]:
    """Query ``admin_charter.list_room_recipient_uids(room)`` defensively (fail closed)."""
    try:
        from app.services import admin_charter

        fn = getattr(admin_charter, "list_room_recipient_uids", None)
        if not callable(fn):
            singleton = getattr(admin_charter, "admin_charter", None)
            fn = getattr(singleton, "list_room_recipient_uids", None) if singleton is not None else None
        if not callable(fn):
            return []
        raw = fn(room) or []
        seen: set[str] = set()
        out: List[str] = []
        for uid in raw:
            norm = str(uid or "").strip()
            if norm and norm not in seen:
                seen.add(norm)
                out.append(norm)
        return out
    except Exception as exc:
        logger.warning("admin_charter.list_room_recipient_uids(%r) failed: %s", room, exc)
        return []


def _default_action_url(room: str) -> str:
    base = str(getattr(settings, "ALERTS_PUBLIC_BASE_URL", "https://alerts.a14s.dev") or "").rstrip("/")
    return f"{base}/?room={room}" if base else f"/?room={room}"


async def dispatch_alert(
    room: str,
    severity: str,
    title: str,
    body: str,
    event_key: str = "",
    action_url: str = "",
    dedup_key: str = "",
    target_uids: Optional[Sequence[str]] = None,
    meta: Optional[Dict[str, Any]] = None,
    *,
    store: Optional[AlertsStore] = None,
    vapid_keys: Optional[Dict[str, str]] = None,
    http_client: Optional[httpx.AsyncClient] = None,
) -> Dict[str, Any]:
    """Persist an alert message, resolve Charter recipients, filter room prefs, and send Web Push."""
    ensure_offboard_hook_registered()

    norm_room = (room or "").strip().lower()
    if norm_room not in VALID_ROOMS:
        raise ValueError(f"Invalid room {room!r}; must be one of {VALID_ROOMS}")
    norm_sev = (severity or "").strip().lower()
    if norm_sev not in VALID_SEVERITIES:
        raise ValueError(f"Invalid severity {severity!r}; must be one of {VALID_SEVERITIES}")

    eff_store = store or alerts_store
    alert_rec = eff_store.create_alert(
        room=norm_room,
        severity=norm_sev,
        event_key=event_key,
        title=title,
        body=body,
        action_url=action_url,
        dedup_key=dedup_key,
        meta=meta,
    )

    charter_recipients = _charter_list_room_recipient_uids(norm_room)
    if target_uids is not None:
        target_set = {str(u).strip() for u in target_uids if str(u or "").strip()}
        recipients = [u for u in charter_recipients if u in target_set]
    else:
        recipients = list(charter_recipients)

    eligible_uids: List[str] = []
    subs_to_send: List[Dict[str, Any]] = []
    alert_rank = _SEVERITY_RANK[norm_sev]
    for uid in recipients:
        pref = eff_store.get_room_preferences(uid, norm_room)
        if pref.get("muted"):
            continue
        min_rank = _SEVERITY_RANK.get(str(pref.get("min_severity") or "info").lower(), 0)
        if alert_rank < min_rank:
            continue
        eligible_uids.append(uid)
        subs_to_send.extend(eff_store.list_user_subscriptions(uid))

    web_push_sent = 0
    web_push_pruned = 0
    web_push_failed = 0

    if subs_to_send:
        eff_keys = vapid_keys or web_push.load_or_create_vapid_keys()
        payload_dict = {
            "alert_id": alert_rec["alert_id"],
            "room": norm_room,
            "severity": norm_sev,
            "event_key": alert_rec["event_key"],
            "title": alert_rec["title"],
            "body": alert_rec["body"],
            "action_url": alert_rec["action_url"] or _default_action_url(norm_room),
            "created_at": alert_rec["created_at"],
            "tag": f"rmw-{norm_room}-{dedup_key or alert_rec['alert_id']}",
        }

        async def _send_all(client: httpx.AsyncClient) -> List[Dict[str, Any]]:
            tasks = [
                web_push.send_web_push(
                    sub,
                    payload_dict,
                    eff_keys,
                    client=client,
                    subject=getattr(settings, "VAPID_SUBJECT", None),
                )
                for sub in subs_to_send
            ]
            return list(await asyncio.gather(*tasks))

        if http_client is not None:
            results = await _send_all(http_client)
        else:
            async with httpx.AsyncClient(timeout=10.0) as local_client:
                results = await _send_all(local_client)

        for sub, res in zip(subs_to_send, results):
            if res.get("ok"):
                web_push_sent += 1
                eff_store.touch_subscription(sub["id"])
            elif res.get("gone"):
                web_push_pruned += 1
                eff_store.delete_subscription(sub["id"])
            else:
                web_push_failed += 1

    return {
        "ok": True,
        "alert_id": alert_rec["alert_id"],
        "room": norm_room,
        "severity": norm_sev,
        "recipients": recipients,
        "eligible_push_uids": eligible_uids,
        "web_push_sent": web_push_sent,
        "web_push_pruned": web_push_pruned,
        "web_push_failed": web_push_failed,
    }


async def send_test_push_for_user(
    line_uid: str,
    *,
    authorized_rooms: Sequence[str] = (),
    store: Optional[AlertsStore] = None,
    vapid_keys: Optional[Dict[str, str]] = None,
    http_client: Optional[httpx.AsyncClient] = None,
) -> Dict[str, Any]:
    """Send one test Web Push notification to all active subscriptions of ``line_uid``."""
    eff_store = store or alerts_store
    subs = eff_store.list_user_subscriptions(line_uid)
    if not subs:
        return {
            "ok": False,
            "sent": 0,
            "pruned": 0,
            "failed": 0,
            "total_devices": 0,
            "error": "no_subscriptions",
        }

    eff_keys = vapid_keys or web_push.load_or_create_vapid_keys()
    primary_room = authorized_rooms[0] if authorized_rooms else "trade"
    payload_dict = {
        "alert_id": "test_push",
        "room": primary_room,
        "severity": "info",
        "event_key": "pwa_test",
        "title": "ทดสอบแจ้งเตือน RichMeWell Alert Hub",
        "body": "เครื่องนี้ลงทะเบียนรับแจ้งเตือน Web Push เรียบร้อยแล้ว",
        "action_url": f"/?room={primary_room}",
        "created_at": int(__import__("time").time()),
        "tag": f"rmw-test-{line_uid[:8]}",
    }

    async def _send_all(client: httpx.AsyncClient) -> List[Dict[str, Any]]:
        tasks = [
            web_push.send_web_push(
                sub,
                payload_dict,
                eff_keys,
                client=client,
                subject=getattr(settings, "VAPID_SUBJECT", None),
            )
            for sub in subs
        ]
        return list(await asyncio.gather(*tasks))

    if http_client is not None:
        results = await _send_all(http_client)
    else:
        async with httpx.AsyncClient(timeout=10.0) as local_client:
            results = await _send_all(local_client)

    sent = 0
    pruned = 0
    failed = 0
    for sub, res in zip(subs, results):
        if res.get("ok"):
            sent += 1
            eff_store.touch_subscription(sub["id"])
        elif res.get("gone"):
            pruned += 1
            eff_store.delete_subscription(sub["id"])
        else:
            failed += 1

    return {
        "ok": sent > 0,
        "sent": sent,
        "pruned": pruned,
        "failed": failed,
        "total_devices": len(subs),
    }
