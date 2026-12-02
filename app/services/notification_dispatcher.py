"""Dedicated 1:1 Dual-OA LINE Notification Dispatcher + Per-Event Toggles.

Guarantees:
1. Strictly 1:1 push (`to: U...` User ID) — rejects Group (`C...`), Room (`R...`),
   and broadcast targets so each request with 1 Flex card counts as 1 message.
2. Primary Notify OA (`LINE_NOTIFY_CHANNEL_ACCESS_TOKEN` -> `LINE_NOTIFY_TARGET_USER_ID`)
   with optional Auto-Failover (`LINE_NOTIFY_FAILOVER_ENABLED`) to `@678clhio`
   (`LINE_CHANNEL_ACCESS_TOKEN` -> `LINE_ADMIN_USER_ID`, 1:1 only — never `LINE_GROUP_ID`).
3. 85% Quota Saver Guard: when active channel usage >= `quota_saver_pct`,
   non-P0 alerts are muted on LINE Push (still saved to MiniApp Inbox + SSE).
4. Always mirrors dispatched notifications to MiniApp Notification Inbox.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import httpx

from app.core.config import settings
from app.services.miniapp_inbox import (
    QUOTA_CACHE_TTL_SECONDS,
    compute_line_quota_reset_info,
    miniapp_inbox,
)

logger = logging.getLogger(__name__)
_BKK = ZoneInfo("Asia/Bangkok")
_LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"
_LINE_QUOTA_URL = "https://api.line.me/v2/bot/message/quota"
_LINE_QUOTA_CONSUMPTION_URL = "https://api.line.me/v2/bot/message/quota/consumption"

EVENT_CATALOG: Tuple[Dict[str, Any], ...] = (
    {
        "key": "order_matched",
        "priority": "P0",
        "default_enabled": True,
        "group": "trade",
        "category": "trade",
        "action_tab": "orders",
        "label": "Order Matched (จับคู่สำเร็จ · Piggyback)",
        "description": "แจ้งรวมเป็น 1 ข้อความเมื่อพบคำสั่งซื้อ/ขาย/Short จับคู่สำเร็จ",
    },
    {
        "key": "critical_error",
        "priority": "P0",
        "default_enabled": True,
        "group": "trade",
        "category": "system",
        "action_tab": "brokers",
        "label": "Error วิกฤต (Rejected / SBL Fail / Session Drop)",
        "description": "คำสั่งถูกปฏิเสธ ยืม SBL ไม่สำเร็จ หรือ Session โบรกเกอร์หลุด",
    },
    {
        "key": "broker_session_drop",
        "priority": "P0",
        "default_enabled": True,
        "group": "schedule",
        "category": "broker",
        "action_tab": "brokers",
        "label": "เตือนด่วนเมื่อ Broker Session หลุด (09:30–17:15)",
        "description": "ตรวจสุขภาพ KSS/LIB ทุก ~5 นาทีเฉพาะวันเปิดตลาด และแจ้งทันทีทาง LINE OA เมื่อ Session หมดอายุหรือโดนเตะออกเพื่อ Re-login",
    },
    {
        "key": "daily_manual",
        "priority": "P0",
        "default_enabled": True,
        "group": "daily",
        "category": "system",
        "action_tab": "schedule",
        "label": "Daily Run กดเองจาก daily.html (เสร็จ/พัง)",
        "description": "แจ้งผลหลังสั่งรันด้วยมือพร้อมลิงก์เปิด Dashboard",
    },
    {
        "key": "daily_eod_sync_fail",
        "priority": "P0",
        "default_enabled": True,
        "group": "schedule",
        "category": "system",
        "action_tab": "schedule",
        "label": "17:30 Post-Close Data Sync พัง/FAIL",
        "description": "แจ้งเตือนทันทีเมื่อ Cron ซิงก์ข้อมูลปิดตลาด 17:30 ไม่สำเร็จ",
    },
    {
        "key": "daily_morning",
        "priority": "P1",
        "default_enabled": True,
        "group": "schedule",
        "category": "system",
        "action_tab": "schedule",
        "label": "07:00 Morning Trade Plan พร้อมลงทุน",
        "description": "แจ้งเมื่อ Cron เช้าสร้าง Dashboard แผนลงทุนเสร็จหรือล้มเหลว",
    },
    {
        "key": "weekly_run",
        "priority": "P1",
        "default_enabled": True,
        "group": "schedule",
        "category": "system",
        "action_tab": "schedule",
        "label": "เสาร์ 09:00 Weekly Pipeline & ปฏิทินตลาดสัปดาห์หน้า (+4 การ์ด)",
        "description": "แจ้งผลสแกน Weekly Universe, หุ้นปิด Breakout รายวัน (L/S), ปฏิทินสัปดาห์หน้า และกราฟพอร์ต 3 การ์ด",
    },
    {
        "key": "snapshot_hitl_ready",
        "priority": "P1",
        "default_enabled": True,
        "group": "schedule",
        "category": "system",
        "action_tab": "schedule",
        "label": "เสาร์ 09:00 แจ้งเตือนพร้อมสร้าง Snapshot / Profile ใหม่ (HITL)",
        "description": "เตือนเฉพาะเมื่อถึงรอบครึ่งปี/รายปีและข้อมูลพร้อม (หรือ Canary พบเว็บต้นทางเปลี่ยน) เพื่อให้คนกดสร้างบน Console",
    },
    {
        "key": "premarket_login_reminder",
        "priority": "P1",
        "default_enabled": True,
        "group": "schedule",
        "category": "broker",
        "action_tab": "brokers",
        "label": "09:30 เตือน Login โบรกเกอร์ก่อนตลาดเปิด",
        "description": "เช็คแบบ Read-Only เฉพาะวันเปิดตลาด SET (09:30–09:55) และเตือนครั้งเดียวเมื่อ KSS หรือ Liberator ยังไม่พร้อม",
    },
    {
        "key": "runbook_exit",
        "priority": "P1",
        "default_enabled": True,
        "group": "schedule",
        "category": "trade",
        "action_tab": "schedule",
        "label": "10:00–10:30 Runbook Auto-Exit",
        "description": "แจ้งผลเมื่อระบบส่งคำสั่งขาย/ปิดทำกำไร-ตัดขาดทุนตามแผนเช้า",
    },
    {
        "key": "suggest_entry_ready",
        "priority": "P1",
        "default_enabled": True,
        "group": "schedule",
        "category": "trade",
        "action_tab": "trade",
        "label": "Suggest Entry พบหุ้นเข้าเกณฑ์ (พ่วงรอบ Schedule)",
        "description": "แจ้งเตือนเมื่อรอบ Schedule ตรวจพบว่ายังมีโควต้าเหลือและมีหุ้นใน Pool ที่เข้าเกณฑ์เปิดได้จริง",
    },
    {
        "key": "post_close_sbl",
        "priority": "P1",
        "default_enabled": True,
        "group": "schedule",
        "category": "nego",
        "action_tab": "schedule",
        "label": "16:40–16:55 Post-Close Cancel & คืน SBL",
        "description": "แจ้งเฉพาะรอบที่มีการยกเลิกออเดอร์ค้างหรือคืนหุ้น SBL จริง",
    },
    {
        "key": "eod_summary",
        "priority": "P2",
        "default_enabled": False,
        "group": "schedule",
        "category": "eod",
        "action_tab": "orders",
        "label": "17:05 EOD สรุปปิดตลาด & Net Equity",
        "description": "ส่งการ์ดสรุป Matched/Open และ Net Equity (บันทึก Inbox+CSV เสมอ)",
    },
    {
        "key": "daily_eod_sync_ok",
        "priority": "P2",
        "default_enabled": False,
        "group": "schedule",
        "category": "system",
        "action_tab": "schedule",
        "label": "17:30 Post-Close Data Sync สำเร็จ",
        "description": "แจ้งยืนยันทุกเย็นเมื่อซิงก์ OHLCV / SQN / Sentiment เสร็จ",
    },
    {
        "key": "auto_nego_amended",
        "priority": "P2",
        "default_enabled": False,
        "group": "schedule",
        "category": "nego",
        "action_tab": "schedule",
        "label": "Auto-Nego ปรับราคาสำเร็จ (10:30/14:00/16:00)",
        "description": "แจ้งเฉพาะรอบสุ่มต่อราคาที่มีการแก้ราคาออเดอร์จริง",
    },
    {
        "key": "trust_admin",
        "priority": "P1",
        "default_enabled": True,
        "group": "schedule",
        "category": "eod",
        "action_tab": "portfolio",
        "label": "Trust Fund Admin & Routine Alerts (ฝาก/ถอน/Zero-Diff/Audit)",
        "description": "แจ้งเตือนคำขออนุมัติผู้ลงทุน ยอดดิฟ EOD และรอบตรวจบัญชีกองทุน RichMeWell ผ่าน Pool โควตา 600",
    },
)

_CATALOG_BY_KEY: Dict[str, Dict[str, Any]] = {e["key"]: e for e in EVENT_CATALOG}
_VALID_CHANNEL_ORDERS: Tuple[str, str] = ("primary_first", "notify_first")


def _normalize_channel_order(value: Optional[str]) -> str:
    raw = (value or getattr(settings, "LINE_NOTIFY_CHANNEL_ORDER", "primary_first") or "primary_first").strip().lower()
    return raw if raw in _VALID_CHANNEL_ORDERS else "primary_first"


def is_valid_1to1_user_id(uid: Optional[str]) -> bool:
    """Return True strictly for LINE 1:1 User IDs (U...), rejecting Group/Room/empty."""
    s = (uid or "").strip()
    if not s or len(s) < 4 or any(ch.isspace() for ch in s):
        return False
    return s.startswith("U")


def _is_real_token(token: Optional[str]) -> bool:
    tok = (token or "").strip()
    return bool(tok) and tok != "mock_line_channel_token"


def _severity_color(severity: str) -> str:
    return {
        "error": "#dc2626",
        "warning": "#d97706",
        "success": "#16a34a",
        "info": "#0284c7",
    }.get((severity or "info").strip().lower(), "#0284c7")


def build_single_flex_message(
    *,
    title: str,
    body: str,
    severity: str = "info",
    action_label: Optional[str] = None,
    action_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Build one compact Flex Bubble message (= 1 LINE quota unit per 1:1 request)."""
    clean_title = (title or "InvestmentHomelab Alert").strip()[:160]
    clean_body = (body or "-").strip()[:900]
    header_bg = _severity_color(severity)
    now_lbl = datetime.now(_BKK).strftime("%Y-%m-%d %H:%M น.")

    bubble: Dict[str, Any] = {
        "type": "bubble",
        "size": "kilo",
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": header_bg,
            "paddingAll": "12px",
            "contents": [
                {
                    "type": "text",
                    "text": clean_title,
                    "color": "#ffffff",
                    "weight": "bold",
                    "size": "sm",
                    "wrap": True,
                },
                {
                    "type": "text",
                    "text": now_lbl,
                    "color": "#e2e8f0",
                    "size": "xxs",
                    "margin": "xs",
                },
            ],
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "xs",
            "paddingAll": "12px",
            "contents": [
                {
                    "type": "text",
                    "text": clean_body,
                    "size": "xs",
                    "color": "#1e293b",
                    "wrap": True,
                }
            ],
        },
    }

    url = (action_url or "").strip()
    if url.startswith("https://") or url.startswith("http://"):
        bubble["footer"] = {
            "type": "box",
            "layout": "vertical",
            "paddingAll": "10px",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "height": "sm",
                    "color": header_bg,
                    "action": {
                        "type": "uri",
                        "label": (action_label or "เปิดดูรายละเอียด").strip()[:36],
                        "uri": url,
                    },
                }
            ],
        }

    alt_text = f"{clean_title} — {clean_body}".replace("\n", " ")[:380]
    return {"type": "flex", "altText": alt_text, "contents": bubble}


def _normalize_line_message(
    *,
    title: str,
    body: str,
    severity: str,
    action_label: Optional[str] = None,
    action_url: Optional[str] = None,
    flex_card: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if isinstance(flex_card, dict) and flex_card:
        if flex_card.get("type") in ("bubble", "carousel"):
            return {"type": "flex", "altText": (title or "Homelab Alert")[:380], "contents": flex_card}
        if flex_card.get("type") in ("flex", "text"):
            return flex_card
    return build_single_flex_message(
        title=title,
        body=body,
        severity=severity,
        action_label=action_label,
        action_url=action_url,
    )


def _map_pwa_severity(severity: str) -> str:
    raw = (severity or "info").strip().lower()
    if raw in ("critical", "error", "danger"):
        return "critical"
    if raw in ("warning", "warn"):
        return "warning"
    return "info"


class NotificationDispatcher:
    """Routes 1:1 LINE notifications across Primary Notify OA and Failover OA."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._dedup_mem: Dict[str, float] = {}
        self._notify_quota_mem: Optional[Dict[str, Any]] = None
        self._notify_quota_token: Optional[str] = None

    @staticmethod
    def _settings_path() -> Path:
        raw = getattr(settings, "NOTIFICATION_SETTINGS_PATH", "data/notification_settings.json")
        return Path(raw or "data/notification_settings.json")

    @staticmethod
    def _default_events() -> Dict[str, bool]:
        return {e["key"]: bool(e["default_enabled"]) for e in EVENT_CATALOG}

    def _default_state(self) -> Dict[str, Any]:
        return {
            "master_enabled": True,
            "quota_saver_pct": float(getattr(settings, "NOTIFICATION_QUOTA_SAVER_PCT", 85.0) or 85.0),
            "channel_order": _normalize_channel_order(None),
            "events": self._default_events(),
            "notify_quota_cache": None,
            "updated_at": None,
        }

    def _load_state_sync(self) -> Dict[str, Any]:
        path = self._settings_path()
        base = self._default_state()
        if not path.exists():
            return base
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return base
            events = dict(base["events"])
            raw_events = raw.get("events")
            if isinstance(raw_events, dict):
                for key in events:
                    if key in raw_events:
                        events[key] = bool(raw_events[key])
            q_pct = raw.get("quota_saver_pct", base["quota_saver_pct"])
            try:
                q_pct_f = max(10.0, min(100.0, float(q_pct)))
            except (TypeError, ValueError):
                q_pct_f = base["quota_saver_pct"]
            return {
                "master_enabled": bool(raw.get("master_enabled", True)),
                "quota_saver_pct": q_pct_f,
                "channel_order": _normalize_channel_order(raw.get("channel_order")),
                "events": events,
                "notify_quota_cache": raw.get("notify_quota_cache")
                if isinstance(raw.get("notify_quota_cache"), dict)
                else None,
                "updated_at": raw.get("updated_at"),
            }
        except Exception as exc:
            logger.warning("[NotifyDispatcher] Failed loading settings %s: %s", path, exc)
            return base

    def _save_state_sync(self, state: Dict[str, Any]) -> None:
        path = self._settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f"{path.suffix}.tmp.{os.getpid()}")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def get_settings(self) -> Dict[str, Any]:
        st = self._load_state_sync()
        return {
            "master_enabled": bool(st["master_enabled"]),
            "quota_saver_pct": float(st["quota_saver_pct"]),
            "channel_order": _normalize_channel_order(st.get("channel_order")),
            "events": dict(st["events"]),
            "updated_at": st.get("updated_at"),
            "failover_enabled": bool(getattr(settings, "LINE_NOTIFY_FAILOVER_ENABLED", True)),
        }

    def is_event_enabled(self, event_key: str) -> bool:
        st = self._load_state_sync()
        if not st["master_enabled"]:
            return False
        if event_key in st["events"]:
            return bool(st["events"][event_key])
        spec = _CATALOG_BY_KEY.get(event_key)
        return bool(spec["default_enabled"]) if spec else False

    async def update_settings(
        self,
        *,
        master_enabled: Optional[bool] = None,
        quota_saver_pct: Optional[float] = None,
        channel_order: Optional[str] = None,
        events: Optional[Dict[str, bool]] = None,
    ) -> Dict[str, Any]:
        async with self._lock:
            st = self._load_state_sync()
            if master_enabled is not None:
                st["master_enabled"] = bool(master_enabled)
            if quota_saver_pct is not None:
                st["quota_saver_pct"] = max(10.0, min(100.0, float(quota_saver_pct)))
            if channel_order is not None and channel_order.strip().lower() in _VALID_CHANNEL_ORDERS:
                st["channel_order"] = channel_order.strip().lower()
            if isinstance(events, dict):
                cur_events = dict(st["events"])
                for k, v in events.items():
                    if k in _CATALOG_BY_KEY:
                        cur_events[k] = bool(v)
                st["events"] = cur_events
            st["updated_at"] = datetime.now(_BKK).isoformat(timespec="seconds")
            self._save_state_sync(st)
        return self.get_settings()

    def get_catalog(self) -> List[Dict[str, Any]]:
        st = self._load_state_sync()
        ev_map = st["events"]
        return [{**item, "enabled": bool(ev_map.get(item["key"], item["default_enabled"]))} for item in EVENT_CATALOG]

    def _ordered_channel_names(self, order: Optional[str] = None) -> Tuple[str, str]:
        eff_order = _normalize_channel_order(order if order is not None else self._load_state_sync().get("channel_order"))
        return ("primary_failover", "notify") if eff_order == "primary_first" else ("notify", "primary_failover")

    def has_dedicated_notify_channel(self) -> bool:
        """Return True when the dedicated Notify OA has a valid 1:1 target and token (or simulation mode)."""
        tok = (getattr(settings, "LINE_NOTIFY_CHANNEL_ACCESS_TOKEN", "") or "").strip()
        uid = (getattr(settings, "LINE_NOTIFY_TARGET_USER_ID", "") or "").strip()
        sim = bool(getattr(settings, "LINE_SIMULATION_MODE", False))
        return is_valid_1to1_user_id(uid) and (_is_real_token(tok) or sim)

    def _channel_config(self, channel_name: str, *, order: Optional[str] = None) -> Dict[str, Any]:
        eff_order = _normalize_channel_order(order if order is not None else self._load_state_sync().get("channel_order"))
        failover_on = bool(getattr(settings, "LINE_NOTIFY_FAILOVER_ENABLED", True))
        if channel_name == "notify":
            is_first = eff_order == "notify_first"
            tok = (getattr(settings, "LINE_NOTIFY_CHANNEL_ACCESS_TOKEN", "") or "").strip()
            uid = (getattr(settings, "LINE_NOTIFY_TARGET_USER_ID", "") or "").strip()
            return {
                "name": "notify",
                "label": "Homelab Alerts (@177ltsrq · หลัก)" if is_first else "Homelab Alerts (@177ltsrq · สำรอง)",
                "token": tok,
                "user_id": uid,
                "enabled": True if is_first else failover_on,
            }
        is_first = eff_order == "primary_first"
        tok = (getattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", "") or "").strip()
        uid = (getattr(settings, "LINE_ADMIN_USER_ID", "") or "").strip()
        return {
            "name": "primary_failover",
            "label": "RichMeWell Admin (@678clhio · หลัก)" if is_first else "RichMeWell Admin (@678clhio · สำรอง)",
            "token": tok,
            "user_id": uid,
            "enabled": True if is_first else failover_on,
        }

    async def _probe_notify_quota(self, force_refresh: bool = False, *, order: Optional[str] = None) -> Dict[str, Any]:
        cfg = self._channel_config("notify", order=order)
        token = cfg["token"]
        uid = cfg["user_id"]
        sim = bool(getattr(settings, "LINE_SIMULATION_MODE", False))
        configured = bool(cfg["enabled"]) and is_valid_1to1_user_id(uid) and (_is_real_token(token) or sim)
        base_meta = {
            "channel": "notify",
            "label": cfg["label"],
            "configured": configured,
            "target_valid": is_valid_1to1_user_id(uid),
        }

        if not configured:
            return _with_quota_info(
                {
                    **base_meta,
                    "type": "limited",
                    "used": None,
                    "limit": 300,
                    "remaining": None,
                    "pct": 0.0,
                    "exhausted": False,
                    "source": "unconfigured",
                }
            )

        if sim:
            return _with_quota_info(
                {
                    **base_meta,
                    "type": "limited",
                    "used": 0,
                    "limit": 300,
                    "remaining": 300,
                    "pct": 0.0,
                    "exhausted": False,
                    "source": "simulation",
                }
            )

        tok_key = f"{self._settings_path()}::{token}"
        now = time.time()
        if (
            not force_refresh
            and self._notify_quota_mem is not None
            and self._notify_quota_token == tok_key
            and (now - float(self._notify_quota_mem.get("fetched_at") or 0)) < QUOTA_CACHE_TTL_SECONDS
        ):
            return _with_quota_info({**self._notify_quota_mem, **base_meta})

        headers = {"Authorization": f"Bearer {token}"}
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                q_resp, c_resp = await asyncio.gather(
                    client.get(_LINE_QUOTA_URL, headers=headers),
                    client.get(_LINE_QUOTA_CONSUMPTION_URL, headers=headers),
                )
            if q_resp.status_code == 200 and c_resp.status_code == 200:
                q_json = q_resp.json()
                c_json = c_resp.json()
                q_type = q_json.get("type", "limited")
                limit = int(q_json.get("value") or 300) if q_type == "limited" else None
                used = int(c_json.get("totalUsage") or 0)
                remaining = max(0, limit - used) if limit is not None else None
                pct = round(min(100.0, (used / max(limit, 1)) * 100.0), 1) if limit is not None else 0.0
                exhausted = bool(limit is not None and used >= limit)
                payload = _with_quota_info(
                    {
                        **base_meta,
                        "type": q_type,
                        "used": used,
                        "limit": limit,
                        "remaining": remaining,
                        "pct": pct,
                        "exhausted": exhausted,
                        "fetched_at": now,
                        "source": "line_api",
                    }
                )
                self._notify_quota_mem = dict(payload)
                self._notify_quota_token = tok_key
                async with self._lock:
                    st = self._load_state_sync()
                    st["notify_quota_cache"] = payload
                    self._save_state_sync(st)
                return payload
        except Exception as exc:
            logger.warning("[NotifyDispatcher] Notify OA quota probe error: %s", exc)

        st = self._load_state_sync()
        cached = st.get("notify_quota_cache")
        if isinstance(cached, dict):
            return _with_quota_info({**cached, **base_meta, "source": "cache_fallback"})

        return _with_quota_info(
            {
                **base_meta,
                "type": "limited",
                "used": None,
                "limit": 300,
                "remaining": None,
                "pct": 0.0,
                "exhausted": False,
                "source": "unavailable",
            }
        )

    async def _mark_notify_quota_exhausted(self, limit: int = 300) -> None:
        cfg = self._channel_config("notify")
        payload = _with_quota_info(
            {
                "channel": "notify",
                "label": cfg["label"],
                "configured": True,
                "target_valid": is_valid_1to1_user_id(cfg["user_id"]),
                "type": "limited",
                "used": int(limit),
                "limit": int(limit),
                "remaining": 0,
                "pct": 100.0,
                "exhausted": True,
                "fetched_at": time.time(),
                "source": "http_429",
            }
        )
        self._notify_quota_mem = dict(payload)
        self._notify_quota_token = f"{self._settings_path()}::{cfg['token']}"
        async with self._lock:
            st = self._load_state_sync()
            st["notify_quota_cache"] = payload
            self._save_state_sync(st)

    async def get_channels_quota_status(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Return live quota for both OAs in configured priority order and combined capacity."""
        st = self._load_state_sync()
        eff_order = _normalize_channel_order(st.get("channel_order"))
        notify_q, primary_raw = await asyncio.gather(
            self._probe_notify_quota(force_refresh=force_refresh, order=eff_order),
            miniapp_inbox.get_line_quota_status(force_refresh=force_refresh),
        )
        p_cfg = self._channel_config("primary_failover", order=eff_order)
        sim = bool(getattr(settings, "LINE_SIMULATION_MODE", False))
        p_configured = bool(p_cfg["enabled"]) and is_valid_1to1_user_id(p_cfg["user_id"]) and (
            _is_real_token(p_cfg["token"]) or sim
        )
        primary_q = {
            **primary_raw,
            "channel": "primary_failover",
            "label": p_cfg["label"],
            "configured": p_configured,
            "target_valid": is_valid_1to1_user_id(p_cfg["user_id"]),
        }

        used_sum = 0
        limit_sum = 0
        rem_sum = 0
        configured_cnt = 0
        all_exhausted = True
        for ch in (notify_q, primary_q):
            if ch.get("configured"):
                configured_cnt += 1
                if not ch.get("exhausted"):
                    all_exhausted = False
                if ch.get("used") is not None:
                    used_sum += int(ch["used"])
                if ch.get("limit") is not None:
                    limit_sum += int(ch["limit"])
                if ch.get("remaining") is not None:
                    rem_sum += int(ch["remaining"])

        comb_pct = round(min(100.0, (used_sum / max(limit_sum, 1)) * 100.0), 1) if limit_sum > 0 else 0.0
        by_name = {"notify": notify_q, "primary_failover": primary_q}
        active_ch: Optional[str] = None
        for ch_name in self._ordered_channel_names(eff_order):
            cand = by_name[ch_name]
            if cand.get("configured") and not cand.get("exhausted"):
                active_ch = ch_name
                break

        return {
            "notify": notify_q,
            "primary_failover": primary_q,
            "channel_order": eff_order,
            "combined": _with_quota_info(
                {
                    "used": used_sum if configured_cnt > 0 else None,
                    "limit": limit_sum if limit_sum > 0 else 300,
                    "remaining": rem_sum if limit_sum > 0 else None,
                    "pct": comb_pct,
                    "exhausted": bool(configured_cnt > 0 and all_exhausted),
                    "configured_channels": configured_cnt,
                }
            ),
            "quota_saver_pct": float(st["quota_saver_pct"]),
            "active_channel": active_ch,
            **compute_line_quota_reset_info(),
        }

    def _eligible_channels(self) -> List[Dict[str, Any]]:
        sim = bool(getattr(settings, "LINE_SIMULATION_MODE", False))
        eff_order = _normalize_channel_order(self._load_state_sync().get("channel_order"))
        out: List[Dict[str, Any]] = []
        for name in self._ordered_channel_names(eff_order):
            cfg = self._channel_config(name, order=eff_order)
            if not cfg["enabled"]:
                continue
            if not is_valid_1to1_user_id(cfg["user_id"]):
                continue
            if not (sim or _is_real_token(cfg["token"])):
                continue
            out.append(cfg)
        return out

    async def _push_single_channel(
        self,
        cfg: Dict[str, Any],
        message: Dict[str, Any],
    ) -> Tuple[bool, Optional[str], bool]:
        """Return (pushed, error_code_or_msg, simulated)."""
        sim = bool(getattr(settings, "LINE_SIMULATION_MODE", False))
        token = cfg["token"]
        uid = cfg["user_id"]
        if not is_valid_1to1_user_id(uid):
            return False, "invalid_1to1_user_id", False

        if sim or not _is_real_token(token):
            logger.info("[LINE 1:1 SIMULATED] channel=%s to=%s alt=%s", cfg["name"], uid, message.get("altText", ""))
            return True, None, True

        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        payload = {"to": uid, "messages": [message]}
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(_LINE_PUSH_URL, headers=headers, json=payload)
            if resp.status_code < 400:
                logger.info("[LINE 1:1 PUSH] channel=%s to=%s HTTP %s", cfg["name"], uid, resp.status_code)
                if cfg["name"] == "notify" and self._notify_quota_mem and self._notify_quota_mem.get("used") is not None:
                    self._notify_quota_mem["used"] = int(self._notify_quota_mem["used"]) + 1
                    lim = self._notify_quota_mem.get("limit")
                    if lim:
                        rem = max(0, int(lim) - int(self._notify_quota_mem["used"]))
                        self._notify_quota_mem["remaining"] = rem
                        self._notify_quota_mem["pct"] = round(min(100.0, (int(self._notify_quota_mem["used"]) / int(lim)) * 100.0), 1)
                return True, None, False

            logger.warning("[LINE 1:1 PUSH] channel=%s HTTP %s: %s", cfg["name"], resp.status_code, resp.text[:240])
            if resp.status_code == 429:
                if cfg["name"] == "notify":
                    await self._mark_notify_quota_exhausted()
                else:
                    try:
                        from app.services.line_service import line_service

                        line_service._push_quota_exhausted = True
                    except Exception:
                        pass
                    await miniapp_inbox.mark_quota_exhausted()
                return False, "quota_exhausted_429", False
            return False, f"http_{resp.status_code}", False
        except Exception as exc:
            logger.error("[LINE 1:1 PUSH] channel=%s network error: %s", cfg["name"], exc)
            return False, f"error:{exc}", False

    def _is_deduped(self, dedup_key: Optional[str], ttl_sec: int) -> bool:
        if not dedup_key or ttl_sec <= 0:
            return False
        now = time.time()
        last = self._dedup_mem.get(dedup_key)
        if last is not None and (now - last) < ttl_sec:
            return True
        self._dedup_mem[dedup_key] = now
        return False

    async def dispatch(
        self,
        *,
        event_key: str,
        title: str,
        body: str,
        severity: str = "info",
        category: Optional[str] = None,
        action_tab: Optional[str] = None,
        broker: Optional[str] = None,
        action_label: Optional[str] = None,
        action_url: Optional[str] = None,
        flex_card: Optional[Dict[str, Any]] = None,
        dedup_key: Optional[str] = None,
        dedup_ttl_sec: int = 0,
        record_inbox: bool = True,
        force_send: bool = False,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Record to MiniApp Inbox and optionally push 1:1 LINE via Primary/Failover OA."""
        spec = _CATALOG_BY_KEY.get(event_key, {})
        priority = str(spec.get("priority") or "P1").upper()
        eff_category = category or str(spec.get("category") or "system")
        eff_tab = action_tab if action_tab is not None else spec.get("action_tab")

        if self._is_deduped(dedup_key, dedup_ttl_sec):
            return {
                "ok": True,
                "event_key": event_key,
                "pushed": False,
                "channel": None,
                "skip_reason": "deduped",
                "inbox_id": None,
            }

        st = self._load_state_sync()
        master_on = bool(st["master_enabled"])
        event_on = bool(st["events"].get(event_key, spec.get("default_enabled", False)))

        pushed = False
        channel_used: Optional[str] = None
        skip_reason: Optional[str] = None
        last_err: Optional[str] = None
        simulated = False

        if not force_send and not master_on:
            skip_reason = "master_disabled"
        elif not force_send and not event_on:
            skip_reason = "event_disabled"
        elif not force_send and not bool(getattr(settings, "AUTOMATED_LINE_PUSH_ENABLED", False)):
            skip_reason = "automated_line_push_disabled"
        else:
            candidates = self._eligible_channels()
            if not candidates:
                skip_reason = "missing_1to1_target"
            else:
                q_status = await self.get_channels_quota_status(force_refresh=False)
                saver_pct = float(st.get("quota_saver_pct") or 85.0)
                message = _normalize_line_message(
                    title=title,
                    body=body,
                    severity=severity,
                    action_label=action_label,
                    action_url=action_url,
                    flex_card=flex_card,
                )

                eligible_after_quota: List[Dict[str, Any]] = []
                saw_exhausted = False
                saw_saver = False
                for cfg in candidates:
                    ch_q = q_status.get(cfg["name"]) or {}
                    if ch_q.get("exhausted"):
                        saw_exhausted = True
                        continue
                    if not force_send and priority != "P0":
                        ch_pct = float(ch_q.get("pct") or 0.0)
                        if ch_pct >= saver_pct:
                            saw_saver = True
                            continue
                    eligible_after_quota.append(cfg)

                if not eligible_after_quota:
                    skip_reason = "quota_saver_mode" if saw_saver else ("quota_exhausted" if saw_exhausted else "no_eligible_channel")
                else:
                    for cfg in eligible_after_quota:
                        ok, err, is_sim = await self._push_single_channel(cfg, message)
                        if ok:
                            pushed = True
                            channel_used = cfg["name"]
                            simulated = is_sim
                            skip_reason = None
                            break
                        last_err = err
                    if not pushed:
                        skip_reason = (
                            "quota_saver_mode"
                            if saw_saver
                            else ("quota_exhausted" if last_err == "quota_exhausted_429" else (last_err or "line_push_failed"))
                        )

        inbox_item: Optional[Dict[str, Any]] = None
        pwa_item: Optional[Dict[str, Any]] = None
        if record_inbox:
            merged_meta = dict(meta or {})
            merged_meta.update(
                {
                    "event_key": event_key,
                    "priority": priority,
                    "line_channel": channel_used,
                    "skip_reason": skip_reason,
                }
            )
            if action_url:
                merged_meta["action_url"] = action_url
            if dedup_key:
                merged_meta["dedup_key"] = dedup_key
            try:
                inbox_item = await miniapp_inbox.publish(
                    category=eff_category,
                    severity=severity,
                    title=title,
                    body=body,
                    broker=broker,
                    action_tab=eff_tab,
                    line_pushed=pushed,
                    meta=merged_meta,
                )
            except Exception as exc:
                logger.debug("[NotifyDispatcher] Inbox publish failed: %s", exc)

            try:
                from app.alerts import service as alerts_service

                pwa_room = "trust" if event_key == "trust_admin" else "trade"
                pwa_item = await alerts_service.dispatch_alert(
                    room=pwa_room,
                    severity=_map_pwa_severity(severity),
                    title=title,
                    body=body,
                    event_key=event_key,
                    action_url=action_url or "",
                    dedup_key=dedup_key or "",
                    meta=merged_meta,
                )
            except Exception as exc:
                logger.debug("[NotifyDispatcher] PWA Alert Hub dispatch failed: %s", exc)

        return {
            "ok": True,
            "event_key": event_key,
            "priority": priority,
            "pushed": pushed,
            "simulated": simulated,
            "channel": channel_used,
            "skip_reason": skip_reason,
            "error": last_err,
            "inbox_id": inbox_item.get("id") if isinstance(inbox_item, dict) else None,
            "pwa_alert_id": pwa_item.get("alert_id") if isinstance(pwa_item, dict) else None,
        }

    async def send_test_notification(self) -> Dict[str, Any]:
        """Send one manual 1:1 test notification across Primary/Failover OA."""
        return await self.dispatch(
            event_key="daily_manual",
            title="🔔 ทดสอบแจ้งเตือน 1:1 InvestmentHomelab",
            body="เชื่อมต่อระบบแจ้งเตือน LINE 1:1 สำเร็จ · ข้อความนี้ประหยัดโควต้า (1 ข้อความ/ครั้ง)",
            severity="info",
            action_label="เปิด Daily UI",
            action_url=getattr(settings, "HOMELAB_PUBLIC_DAILY_URL", "https://home-lab.tail56b273.ts.net/daily.html"),
            record_inbox=True,
            force_send=True,
            meta={"is_test": True},
        )


def _with_quota_info(payload: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(payload)
    out.update(compute_line_quota_reset_info())
    return out


notification_dispatcher = NotificationDispatcher()
