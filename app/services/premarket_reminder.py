"""Zero-Risk Pre-Market Broker Login Reminder Service (09:30–09:55 SET trading days).

Runs a strictly read-only CDP session probe once per SET trading day during the
pre-market window (default ``09:30``–``09:55`` BKK). Never launches browsers,
never navigates, and never triggers SMS OTP (Invariant 9 compliant).

If both Krungsri (KSS) and Liberator (LIB) are already ``AUTHENTICATED``, stays
completely silent (0 LINE quota spent). If either broker is missing, pushes at
most one 1:1 LINE Flex Card via ``notification_dispatcher`` pointing safely to
``?tab=brokers`` (without ``autologin``) so the operator can tap
``⚡ Login ทั้ง 2 โบรกเกอร์ (KSS → LIB)`` when ready for OTP.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, time
import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.core.config import settings
from app.services.broker_cdp import session_probe, trading_facade
from app.services.kill_switch_service import kill_switch_service
from app.services.notification_dispatcher import notification_dispatcher
from app.services.set_calendar import is_trading_day, market_day_status, now_bkk

logger = logging.getLogger(__name__)
DEFAULT_CHECK_INTERVAL_SEC = 30
_TERMINAL_SKIP_REASONS = frozenset(
    {
        "master_disabled",
        "event_disabled",
        "missing_1to1_target",
        "quota_saver_mode",
        "quota_exhausted",
        "deduped",
    }
)


def _parse_hhmm(raw: str, default: Tuple[int, int]) -> time:
    try:
        parts = str(raw or "").strip().split(":")
        hh = max(0, min(23, int(parts[0])))
        mm = max(0, min(59, int(parts[1])))
        return time(hh, mm)
    except Exception:
        return time(default[0], default[1])


def _is_today_handled(state: Dict[str, Any], today_str: str) -> bool:
    if state.get("last_notified_date") == today_str:
        return True
    if state.get("last_checked_date") == today_str:
        last_status = str((state.get("last_result") or {}).get("status") or "")
        return last_status in {"all_ready", "kill_switch_active", "reminded", "reminder_skipped"}
    return False


class PremarketLoginReminderService:
    """Strictly read-only 09:30–09:55 pre-market broker session reminder."""

    def __init__(
        self,
        *,
        clock_fn: Optional[Callable[[], datetime]] = None,
        state_path: Optional[str] = None,
        holidays_path: Optional[str] = None,
        check_interval: Optional[int] = None,
    ) -> None:
        self._clock_fn = clock_fn
        self._state_path_override = state_path
        self._holidays_path_override = holidays_path
        self._check_interval_override = check_interval
        self._task: Optional[asyncio.Task[None]] = None
        self._running = False
        self._lock = asyncio.Lock()

    @property
    def state_path(self) -> Path:
        raw = self._state_path_override or getattr(
            settings,
            "PREMARKET_LOGIN_REMINDER_STATE_PATH",
            "data/premarket_reminder_state.json",
        )
        return Path(raw or "data/premarket_reminder_state.json")

    @property
    def check_interval(self) -> int:
        if self._check_interval_override is not None:
            return max(1, int(self._check_interval_override))
        return max(
            5,
            int(getattr(settings, "PREMARKET_LOGIN_REMINDER_CHECK_INTERVAL_SEC", DEFAULT_CHECK_INTERVAL_SEC) or DEFAULT_CHECK_INTERVAL_SEC),
        )

    def _now(self, override: Optional[datetime] = None) -> datetime:
        if override is not None:
            return now_bkk(override)
        return now_bkk(self._clock_fn() if self._clock_fn else None)

    def _load_state(self) -> Dict[str, Any]:
        path = self.state_path
        default = {
            "last_checked_date": None,
            "last_notified_date": None,
            "last_result": None,
            "history": [],
        }
        if not path.exists():
            return default
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("last_checked_date", None)
                data.setdefault("last_notified_date", None)
                data.setdefault("last_result", None)
                data.setdefault("history", [])
                return data
        except Exception as exc:
            logger.warning("[PremarketReminder] Failed loading state %s: %s", path, exc)
        return default

    def _save_state(self, state: Dict[str, Any]) -> None:
        path = self.state_path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f"{path.suffix}.tmp.{os.getpid()}")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="premarket_login_reminder_loop")
        logger.info(
            "Premarket Login Reminder started (enabled=%s, window=%s-%s BKK).",
            getattr(settings, "PREMARKET_LOGIN_REMINDER_ENABLED", True),
            getattr(settings, "PREMARKET_LOGIN_REMINDER_TIME", "09:30"),
            getattr(settings, "PREMARKET_LOGIN_REMINDER_WINDOW_END", "09:55"),
        )

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("Premarket Login Reminder stopped.")

    async def _loop(self) -> None:
        while self._running:
            try:
                await self.tick_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("[PremarketReminder] tick failed: %s", exc)
            await asyncio.sleep(self.check_interval)

    async def _probe_brokers_readonly(self) -> Dict[str, Dict[str, Any]]:
        targets = (("kss", "streaming"), ("lib", "portfolio"))
        results = await asyncio.gather(
            *(session_probe.cdp_session_status(b, purpose=p) for b, p in targets),
            return_exceptions=True,
        )
        out: Dict[str, Dict[str, Any]] = {}
        for (broker, _), res in zip(targets, results):
            if isinstance(res, Exception):
                out[broker] = {"available": False, "state": "PROBE_ERROR", "error": str(res)}
            elif isinstance(res, dict):
                st = str(res.get("state") or "UNKNOWN")
                ok = st == "AUTHENTICATED"
                expiring_soon = bool(
                    broker == "lib" and ok and res.get("expires_before_market_close")
                )
                out[broker] = {
                    "available": ok,
                    "state": st,
                    "expiring_before_close": expiring_soon,
                    "token_expires_hhmm": res.get("token_expires_hhmm"),
                    "error": None if ok else (res.get("error") or res.get("reason") or f"CDP session {st}"),
                }
            else:
                out[broker] = {"available": False, "state": "UNKNOWN", "error": "Invalid probe result"}
        return out

    async def check_now(
        self,
        *,
        force: bool = False,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Run read-only probe and notify at most once per SET trading day when missing login."""
        async with self._lock:
            cur = self._now(now)
            today_str = cur.strftime("%Y-%m-%d")
            checked_at = cur.isoformat(timespec="seconds")
            state = self._load_state()

            if not force and _is_today_handled(state, today_str):
                return {
                    "checked": False,
                    "notified": False,
                    "skipped_reason": "already_processed_today",
                    "date": today_str,
                }

            if not force and kill_switch_service.is_active():
                rec = {
                    "date": today_str,
                    "checked": True,
                    "notified": False,
                    "status": "kill_switch_active",
                    "missing": [],
                    "broker_states": {},
                    "skip_reason": "kill_switch_active",
                    "checked_at": checked_at,
                }
                state["last_checked_date"] = today_str
                state["last_result"] = rec
                state["history"] = [rec, *(state.get("history") or [])][:30]
                self._save_state(state)
                return rec

            broker_states = await self._probe_brokers_readonly()
            missing: List[str] = [
                b
                for b in ("kss", "lib")
                if not broker_states[b]["available"] or broker_states[b].get("expiring_before_close")
            ]

            if not missing:
                rec = {
                    "date": today_str,
                    "checked": True,
                    "notified": False,
                    "status": "all_ready",
                    "missing": [],
                    "broker_states": broker_states,
                    "skip_reason": None,
                    "checked_at": checked_at,
                }
                state["last_checked_date"] = today_str
                state["last_result"] = rec
                state["history"] = [rec, *(state.get("history") or [])][:30]
                self._save_state(state)
                return rec

            missing_lbl = " + ".join("KSS" if b == "kss" else "LIB" for b in missing)
            lib_expiring_only = (
                missing == ["lib"]
                and broker_states["lib"]["available"]
                and broker_states["lib"].get("expiring_before_close")
            )
            lib_hhmm = broker_states["lib"].get("token_expires_hhmm") or "วันนี้"
            if lib_expiring_only:
                title = f"⏳ เตือนก่อนเปิดตลาด: เซสชัน LIB จะหมดอายุ {lib_hhmm} น. (ก่อนปิดตลาด)"
            else:
                title = f"🔐 เตือนก่อนเปิดตลาด: ยังไม่ได้ Login {missing_lbl}"
            kss_line = (
                "KSS: 🟢 พร้อมแล้ว"
                if broker_states["kss"]["available"]
                else f"KSS: 🔴 ยังไม่ Login ({broker_states['kss']['state']})"
            )
            if broker_states["lib"].get("expiring_before_close"):
                lib_line = f"LIB: 🟡 ออนไลน์แต่จะหมดอายุ {lib_hhmm} น. (ก่อนปิดตลาด 17:15)"
            elif broker_states["lib"]["available"]:
                lib_line = "LIB: 🟢 พร้อมแล้ว"
            else:
                lib_line = f"LIB: 🔴 ยังไม่ Login ({broker_states['lib']['state']})"
            body = (
                f"{kss_line}\n"
                f"{lib_line}\n"
                "ตลาดเปิด 10:00 (Runbook Auto-Exit 10:00–10:30) · แตะด้านล่างเพื่อเปิดหน้า Brokers แล้วกดปุ่ม Login ทั้ง 2 โบรกเกอร์"
            )
            action_url = trading_facade.build_miniapp_url(tab="brokers")

            d_res = await notification_dispatcher.dispatch(
                event_key="premarket_login_reminder",
                title=title,
                body=body,
                severity="warning",
                category="broker",
                action_tab="brokers",
                action_label="🔐 เปิดหน้า Login โบรกเกอร์",
                action_url=action_url,
                dedup_key=None if force else f"premarket_login_reminder:{today_str}",
                dedup_ttl_sec=3600,
                record_inbox=True,
                meta={
                    "date": today_str,
                    "missing_brokers": missing,
                    "broker_states": {k: v["state"] for k, v in broker_states.items()},
                },
            )
            pushed = bool(d_res.get("pushed"))
            skip_reason = d_res.get("skip_reason")
            channel = d_res.get("channel")

            rec = {
                "date": today_str,
                "checked": True,
                "notified": pushed,
                "status": "reminded" if pushed else "reminder_skipped",
                "missing": missing,
                "broker_states": broker_states,
                "skip_reason": skip_reason,
                "channel": channel,
                "action_url": action_url,
                "checked_at": checked_at,
            }
            state["last_checked_date"] = today_str
            if pushed or skip_reason in _TERMINAL_SKIP_REASONS:
                state["last_notified_date"] = today_str
            state["last_result"] = rec
            state["history"] = [rec, *(state.get("history") or [])][:30]
            self._save_state(state)
            return rec

    async def tick_once(self, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        """Evaluate window/calendar/dedup gates and probe read-only at most once per trading day."""
        if not bool(getattr(settings, "PREMARKET_LOGIN_REMINDER_ENABLED", True)):
            return None

        cur = self._now(now)
        if not is_trading_day(cur, holidays_path=self._holidays_path_override):
            return None

        start_t = _parse_hhmm(getattr(settings, "PREMARKET_LOGIN_REMINDER_TIME", "09:30"), (9, 30))
        end_t = _parse_hhmm(getattr(settings, "PREMARKET_LOGIN_REMINDER_WINDOW_END", "09:55"), (9, 55))
        now_t = cur.time().replace(tzinfo=None)
        if now_t < start_t or now_t >= end_t:
            return None

        today_str = cur.strftime("%Y-%m-%d")
        state = self._load_state()
        if _is_today_handled(state, today_str):
            return None

        return await self.check_now(force=False, now=cur)

    def get_status(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        """Return MiniApp Schedule status snapshot for the 09:30 pre-market login reminder."""
        cur = self._now(now)
        today_str = cur.strftime("%Y-%m-%d")
        day_status = market_day_status(cur, holidays_path=self._holidays_path_override)
        state = self._load_state()
        enabled = bool(getattr(settings, "PREMARKET_LOGIN_REMINDER_ENABLED", True))
        event_enabled = bool(notification_dispatcher.is_event_enabled("premarket_login_reminder"))
        reminder_time = str(getattr(settings, "PREMARKET_LOGIN_REMINDER_TIME", "09:30") or "09:30")
        window_end = str(getattr(settings, "PREMARKET_LOGIN_REMINDER_WINDOW_END", "09:55") or "09:55")

        last_res = state.get("last_result")
        today_res = last_res if isinstance(last_res, dict) and last_res.get("date") == today_str else None
        now_t = cur.time().replace(tzinfo=None)
        end_t = _parse_hhmm(window_end, (9, 55))

        if not day_status["is_trading_day"]:
            today_status = "MARKET_CLOSED"
        elif not enabled or not event_enabled:
            today_status = "DISABLED"
        elif today_res is not None:
            today_status = str(today_res.get("status") or "reminded")
        elif now_t >= end_t:
            today_status = "MISSED_WINDOW"
        else:
            today_status = "PENDING"

        return {
            "enabled": enabled,
            "event_enabled": event_enabled,
            "reminder_time": reminder_time,
            "window_end": window_end,
            "is_trading_day": bool(day_status["is_trading_day"]),
            "is_holiday": bool(day_status["is_holiday"]),
            "holiday_name": day_status["holiday_name"],
            "closed_reason": day_status["closed_reason"],
            "today_status": today_status,
            "last_checked_date": state.get("last_checked_date"),
            "last_notified_date": state.get("last_notified_date"),
            "last_result": today_res,
        }


premarket_login_reminder = PremarketLoginReminderService()
