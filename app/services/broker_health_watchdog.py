"""Intraday Broker CDP Health Watchdog & Admin LINE OA Alert Service.

Monitors KSS (Streaming) and Liberator (Portfolio) CDP sessions during SET
trading days (default ``09:30``–``17:15`` BKK) every ~5 minutes with random
human-like jitter (±30–60s).

Safety & Anti-Spam Guarantees:
1. Strictly Read-Only / Invariant 9 Compliant: calls ``cdp_session_status(..., active_check=True)``
   which never launches Chrome, never navigates, and never triggers SMS OTP.
2. Transition & Stale-Expired Alerting: sends an immediate 1:1 Admin LINE OA
   Flex Card via ``notification_dispatcher`` (event ``broker_session_drop``, P0)
   when a previously authenticated broker drops OR when a running daemon is
   detected in ``SESSION_EXPIRED`` / ``LOGIN_PAGE``.
3. Batched & Zero-Spam: if both KSS and LIB drop in the same cycle, sends 1
   combined Flex Card. Stays silent for a dropped broker until it recovers to
   ``AUTHENTICATED`` (resets automatically on recovery or new trading day).
4. Kill-Switch Respect: suppresses alerts while the emergency kill-switch is active.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, time
import json
import logging
import os
from pathlib import Path
import random
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.core.config import settings
from app.services.broker_cdp import session_probe
from app.services.kill_switch_service import kill_switch_service
from app.services.notification_dispatcher import notification_dispatcher
from app.services.set_calendar import is_trading_day, market_day_status, now_bkk

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_SEC = 300
DEFAULT_JITTER_SEC = 45
DEFAULT_REMINDER_SEC = 1800
_STALE_EXPIRED_STATES = frozenset({"SESSION_EXPIRED", "LOGIN_PAGE"})
_TERMINAL_SKIP_REASONS = frozenset(
    {
        "master_disabled",
        "event_disabled",
        "missing_1to1_target",
        "quota_saver_mode",
        "quota_exhausted",
        "deduped",
        "dedup",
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


def _broker_display_name(slug: str) -> str:
    return "Krungsri (KSS)" if slug == "kss" else "Liberator (LIB)"


def _format_state_th(state: str) -> str:
    st = str(state or "UNKNOWN").upper()
    if st == "AUTHENTICATED":
        return "🟢 ออนไลน์"
    if st == "SESSION_EXPIRED":
        return "🟠 เซสชันหมดอายุ/โดนเตะออก"
    if st == "LOGIN_PAGE":
        return "🟡 หลุดไปหน้า Login"
    if st == "OTP_PAGE":
        return "🟡 รอใส่ OTP"
    if st == "NO_TARGET_TAB":
        return "🟡 ไม่พบแท็บเทรด"
    if st == "DAEMON_DOWN":
        return "🔴 Daemon ปิด/หลุด"
    return f"🟡 {st}"


def _default_broker_entry() -> Dict[str, Any]:
    return {
        "last_state": None,
        "was_authenticated": False,
        "alerted_for_current_drop": False,
        "dropped_since_at": None,
        "reminder_sent_for_current_drop": False,
        "split_brain_active": False,
        "alerted_revoked_token_hash": None,
        "last_checked_at": None,
        "last_drop_reason": None,
        "last_alerted_at": None,
        "last_reminded_at": None,
    }


def _build_split_brain_alert_content(cur: datetime, reason: str) -> Tuple[str, str, str, str]:
    title = "🟠 เซสชัน Liberator ถูกยึดสิทธิ์ส่งคำสั่งจากมือถือ"
    clean_reason = (
        (reason or "").strip()
        or "อ่านพอร์ตได้ / ส่งคำสั่งไม่ได้ (OMS Unauthorized)"
    )
    body = (
        f"ตรวจพบเวลา {cur.strftime('%H:%M')} น. — {clean_reason}\n"
        "• พัก Auto-Nego เฉพาะ LIB ชั่วคราวแล้ว (KSS ทำงานตามปกติ)\n"
        "• ยังซิงก์พอร์ตและดูรายการคำสั่งได้ปกติ (Read-Alive)\n"
        "• ไม่ยิงขอ OTP อัตโนมัติเพื่อไม่แย่งเซสชันมือถือ — เมื่อพร้อมให้กดปุ่มเปิดหน้าโบรกเกอร์แล้วกด 'ขอ OTP ดึงสิทธิ์กลับ'"
    )
    action_label = "🔑 ขอ OTP ดึงสิทธิ์กลับ"
    return title, body, action_label, clean_reason


class BrokerHealthWatchdogService:
    """Periodic read-only intraday CDP session watchdog with 1:1 Admin LINE alerts."""

    def __init__(
        self,
        *,
        clock_fn: Optional[Callable[[], datetime]] = None,
        state_path: Optional[str] = None,
        holidays_path: Optional[str] = None,
        interval_sec: Optional[int] = None,
        jitter_sec: Optional[int] = None,
        reminder_sec: Optional[int] = None,
    ) -> None:
        self._clock_fn = clock_fn
        self._state_path_override = state_path
        self._holidays_path_override = holidays_path
        self._interval_override = interval_sec
        self._jitter_override = jitter_sec
        self._reminder_override = reminder_sec
        self._task: Optional[asyncio.Task[None]] = None
        self._running = False
        self._lock = asyncio.Lock()

    @property
    def state_path(self) -> Path:
        raw = self._state_path_override or getattr(
            settings,
            "BROKER_HEALTH_WATCHDOG_STATE_PATH",
            "data/broker_health_watchdog_state.json",
        )
        return Path(raw or "data/broker_health_watchdog_state.json")

    @property
    def interval_sec(self) -> int:
        if self._interval_override is not None:
            return max(5, int(self._interval_override))
        return max(
            30,
            int(getattr(settings, "BROKER_HEALTH_WATCHDOG_INTERVAL_SEC", DEFAULT_INTERVAL_SEC) or DEFAULT_INTERVAL_SEC),
        )

    @property
    def jitter_sec(self) -> int:
        if self._jitter_override is not None:
            return max(0, int(self._jitter_override))
        return max(
            0,
            int(getattr(settings, "BROKER_HEALTH_WATCHDOG_JITTER_SEC", DEFAULT_JITTER_SEC) or DEFAULT_JITTER_SEC),
        )

    @property
    def reminder_sec(self) -> int:
        if self._reminder_override is not None:
            return max(0, int(self._reminder_override))
        raw = getattr(settings, "BROKER_HEALTH_WATCHDOG_REMINDER_SEC", DEFAULT_REMINDER_SEC)
        return max(0, int(DEFAULT_REMINDER_SEC if raw is None else raw))

    def _now(self, override: Optional[datetime] = None) -> datetime:
        if override is not None:
            return now_bkk(override)
        return now_bkk(self._clock_fn() if self._clock_fn else None)

    def _next_sleep_seconds(self) -> float:
        base = float(self.interval_sec)
        jitter = float(min(self.jitter_sec, max(0, int(base * 0.4))))
        if jitter <= 0:
            return base
        return max(30.0, base + random.uniform(-jitter, jitter))

    def _default_state(self, today_str: Optional[str] = None) -> Dict[str, Any]:
        return {
            "date": today_str,
            "brokers": {
                "kss": _default_broker_entry(),
                "lib": _default_broker_entry(),
            },
            "last_checked_at": None,
            "last_result": None,
            "history": [],
        }

    def _load_state(self, today_str: str) -> Dict[str, Any]:
        path = self.state_path
        if not path.exists():
            return self._default_state(today_str)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if data.get("date") != today_str:
                    # Roll over daily incident tracking cleanly while preserving recent history
                    fresh = self._default_state(today_str)
                    fresh["history"] = list(data.get("history") or [])[:30]
                    return fresh
                brokers = data.setdefault("brokers", {})
                for slug in ("kss", "lib"):
                    entry = brokers.get(slug)
                    if not isinstance(entry, dict):
                        brokers[slug] = _default_broker_entry()
                    else:
                        for k, v in _default_broker_entry().items():
                            entry.setdefault(k, v)
                data.setdefault("history", [])
                return data
        except Exception as exc:
            logger.warning("[BrokerHealthWatchdog] Failed loading state %s: %s", path, exc)
        return self._default_state(today_str)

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
        self._task = asyncio.create_task(self._loop(), name="broker_health_watchdog_loop")
        logger.info(
            "Broker Health Watchdog started (enabled=%s, window=%s-%s BKK, interval=%ss ±%ss).",
            getattr(settings, "BROKER_HEALTH_WATCHDOG_ENABLED", True),
            getattr(settings, "BROKER_HEALTH_WATCHDOG_START", "09:30"),
            getattr(settings, "BROKER_HEALTH_WATCHDOG_END", "17:15"),
            self.interval_sec,
            self.jitter_sec,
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
        logger.info("Broker Health Watchdog stopped.")

    async def _loop(self) -> None:
        # Initial grace delay so gateway startup settles before first probe
        await asyncio.sleep(min(20.0, float(self.interval_sec)))
        while self._running:
            try:
                await self.tick_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("[BrokerHealthWatchdog] tick failed: %s", exc)
            await asyncio.sleep(self._next_sleep_seconds())

    async def _probe_brokers_readonly(self) -> Dict[str, Dict[str, Any]]:
        targets = (("kss", "streaming"), ("lib", "portfolio"))
        results = await asyncio.gather(
            *(session_probe.cdp_session_status(b, purpose=p, active_check=True) for b, p in targets),
            return_exceptions=True,
        )
        out: Dict[str, Dict[str, Any]] = {}
        for (broker, _), res in zip(targets, results):
            if isinstance(res, Exception):
                out[broker] = {
                    "available": False,
                    "state": "UNKNOWN",
                    "waf_cooldown": False,
                    "write_revoked": False,
                    "read_alive": False,
                    "token_hash": None,
                    "drop_reason": f"Probe error: {res}",
                    "verified_by": "probe_error",
                }
            elif isinstance(res, dict):
                st = str(res.get("state") or "UNKNOWN").upper()
                ok = st == "AUTHENTICATED"
                waf_cd = bool((res.get("waf_cooldown") or {}).get("active"))
                out[broker] = {
                    "available": ok,
                    "state": st,
                    "waf_cooldown": waf_cd,
                    "write_revoked": bool(res.get("write_revoked")),
                    "read_alive": bool(res.get("read_alive")),
                    "token_hash": res.get("token_hash"),
                    "drop_reason": None if ok else (res.get("drop_reason") or res.get("reason") or f"CDP session {st}"),
                    "verified_by": res.get("verified_by") or "url_only",
                }
            else:
                out[broker] = {
                    "available": False,
                    "state": "UNKNOWN",
                    "waf_cooldown": False,
                    "write_revoked": False,
                    "read_alive": False,
                    "token_hash": None,
                    "drop_reason": "Invalid probe result",
                    "verified_by": "probe_error",
                }
        return out

    async def check_now(
        self,
        *,
        force: bool = False,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Run a read-only broker health check and dispatch 1:1 Admin LINE alert on drops."""
        async with self._lock:
            cur = self._now(now)
            today_str = cur.strftime("%Y-%m-%d")
            checked_at = cur.isoformat(timespec="seconds")
            state = self._load_state(today_str)

            if not force and kill_switch_service.is_active():
                rec = {
                    "date": today_str,
                    "checked": True,
                    "notified": False,
                    "reminder": False,
                    "status": "kill_switch_active",
                    "dropped": [],
                    "broker_states": {},
                    "checked_at": checked_at,
                }
                state["last_checked_at"] = checked_at
                state["last_result"] = rec
                self._save_state(state)
                return rec

            broker_states = await self._probe_brokers_readonly()
            newly_dropped: List[Tuple[str, Dict[str, Any]]] = []
            reminder_due: List[Tuple[str, Dict[str, Any]]] = []

            for slug in ("kss", "lib"):
                prev = state["brokers"].get(slug) or _default_broker_entry()
                probe = broker_states[slug]
                cur_st = str(probe.get("state") or "UNKNOWN").upper()
                prev_st = prev.get("last_state")

                prev["last_checked_at"] = checked_at

                if cur_st == "AUTHENTICATED":
                    prev["was_authenticated"] = True
                    prev["alerted_for_current_drop"] = False
                    prev["dropped_since_at"] = None
                    prev["reminder_sent_for_current_drop"] = False
                    prev["split_brain_active"] = False
                    prev["alerted_revoked_token_hash"] = None
                    prev["last_drop_reason"] = None
                    prev["last_state"] = cur_st
                    state["brokers"][slug] = prev
                    continue

                if slug == "lib" and probe.get("waf_cooldown"):
                    # Intentional 3.5-min Chrome :9334 quiet pause after HTTP 403; skip duplicate DAEMON_DOWN alert
                    prev["last_drop_reason"] = probe.get("drop_reason")
                    prev["last_state"] = cur_st
                    state["brokers"][slug] = prev
                    continue

                is_split_brain = bool(
                    slug == "lib"
                    and probe.get("write_revoked")
                    and probe.get("read_alive")
                )
                cur_tok_hash = probe.get("token_hash")
                prev_rev_hash = prev.get("alerted_revoked_token_hash")
                is_new_revoked_token = bool(
                    is_split_brain
                    and cur_tok_hash
                    and prev_rev_hash
                    and cur_tok_hash != prev_rev_hash
                )

                prev["last_drop_reason"] = probe.get("drop_reason")
                was_up = bool(prev.get("was_authenticated")) or prev_st == "AUTHENTICATED"
                is_stale_expired = cur_st in _STALE_EXPIRED_STATES
                if is_new_revoked_token:
                    already_alerted = False
                    already_reminded = False
                    prev["dropped_since_at"] = checked_at
                else:
                    already_alerted = bool(prev.get("alerted_for_current_drop"))
                    already_reminded = bool(prev.get("reminder_sent_for_current_drop"))

                prev["split_brain_active"] = is_split_brain
                if is_split_brain and already_alerted and not is_new_revoked_token:
                    prev["reminder_sent_for_current_drop"] = True
                    already_reminded = True
                    if cur_tok_hash and not prev.get("alerted_revoked_token_hash"):
                        prev["alerted_revoked_token_hash"] = cur_tok_hash

                if was_up or is_stale_expired:
                    if not prev.get("dropped_since_at"):
                        prev["dropped_since_at"] = checked_at

                should_alert = (was_up or is_stale_expired) and (force or not already_alerted)
                should_remind = False
                if (
                    not should_alert
                    and not is_split_brain
                    and (was_up or is_stale_expired)
                    and already_alerted
                    and not already_reminded
                    and self.reminder_sec > 0
                    and prev.get("dropped_since_at")
                ):
                    try:
                        dropped_dt = datetime.fromisoformat(str(prev["dropped_since_at"]))
                        if dropped_dt.tzinfo is None:
                            dropped_dt = dropped_dt.replace(tzinfo=cur.tzinfo)
                        if (cur - dropped_dt).total_seconds() >= float(self.reminder_sec):
                            should_remind = True
                    except Exception:
                        should_remind = False

                prev["last_state"] = cur_st
                state["brokers"][slug] = prev

                if should_alert:
                    newly_dropped.append((slug, probe))
                elif should_remind:
                    reminder_due.append((slug, probe))

            if not newly_dropped and not reminder_due:
                all_ok = all(broker_states[b]["available"] for b in ("kss", "lib"))
                rec = {
                    "date": today_str,
                    "checked": True,
                    "notified": False,
                    "reminder": False,
                    "status": "all_healthy" if all_ok else "no_new_drop",
                    "dropped": [],
                    "broker_states": broker_states,
                    "checked_at": checked_at,
                }
                state["last_checked_at"] = checked_at
                state["last_result"] = rec
                self._save_state(state)
                return rec

            is_followup_reminder = not newly_dropped and bool(reminder_due)
            target_items = reminder_due if is_followup_reminder else newly_dropped
            dropped_slugs = [slug for slug, _ in target_items]
            lib_probe = broker_states["lib"]
            is_lib_split_brain = bool(
                lib_probe.get("write_revoked") and lib_probe.get("read_alive")
            )
            is_passive_lib_split_brain_only = bool(
                not is_followup_reminder
                and dropped_slugs == ["lib"]
                and is_lib_split_brain
            )

            from app.services.broker_cdp.trading_facade import build_miniapp_url

            brokers_url = build_miniapp_url(tab="brokers")

            if is_passive_lib_split_brain_only:
                lib_tok_hash = lib_probe.get("token_hash")
                title, body, action_label, _ = _build_split_brain_alert_content(
                    cur,
                    str(lib_probe.get("drop_reason") or ""),
                )
                dedup_key = (
                    None
                    if force
                    else f"lib_write_revoked:{today_str}:{lib_tok_hash or 'session'}"
                )
                dispatch_kwargs: Dict[str, Any] = {
                    "event_key": "broker_session_drop",
                    "category": "broker",
                    "severity": "critical",
                    "broker": "lib",
                    "title": title,
                    "body": body,
                    "action_tab": "brokers",
                    "action_label": action_label,
                    "action_url": brokers_url,
                    "dedup_key": dedup_key,
                    "dedup_ttl_sec": 43200,
                    "meta": {
                        "date": today_str,
                        "dropped_brokers": dropped_slugs,
                        "broker_states": broker_states,
                        "watchdog": True,
                        "reminder": False,
                        "write_revoked": True,
                        "read_alive": True,
                        "token_hash": lib_tok_hash,
                    },
                }
            else:
                dropped_lbl = " + ".join("KSS" if s == "kss" else "LIB" for s in dropped_slugs)
                if is_followup_reminder:
                    mins = max(1, int(round(self.reminder_sec / 60)))
                    title = f"⏰ เตือนซ้ำ (หลุดเกิน {mins} นาที): ยังไม่ได้ต่อเซสชัน ({dropped_lbl})"
                else:
                    title = f"🚨 แจ้งเตือนด่วน: Session โบรกเกอร์หลุด ({dropped_lbl})"

                detail_lines = []
                for slug in ("kss", "lib"):
                    st = broker_states[slug]["state"]
                    reason = broker_states[slug].get("drop_reason")
                    label = _broker_display_name(slug)
                    if slug == "lib" and is_lib_split_brain:
                        line = f"{label}: 🟠 ถูกยึดสิทธิ์ส่งคำสั่งจากมือถือ (อ่านพอร์ตได้)"
                    else:
                        line = f"{label}: {_format_state_th(st)}"
                    if reason and st != "AUTHENTICATED":
                        line += f" — {reason}"
                    detail_lines.append(line)

                cta_line = (
                    "หากใช้งานบนมือถือเสร็จแล้ว กรุณากด 'ต่อเซสชันกลับ' ใน MiniApp เพื่อคืนการทำงานฝั่ง Homelab"
                    if is_followup_reminder
                    else "กรุณาเปิดแท็บโบรกเกอร์ใน MiniApp เพื่อต่อเซสชันกลับเมื่อพร้อม (Re-login)"
                )
                body = (
                    f"ตรวจพบเวลา {cur.strftime('%H:%M')} น.\n"
                    + "\n".join(detail_lines)
                    + f"\n{cta_line}"
                )
                dedup_prefix = "broker_session_drop_reminder" if is_followup_reminder else "broker_session_drop"
                dedup_key = None if force else f"{dedup_prefix}:{today_str}:{','.join(dropped_slugs)}:{cur.strftime('%H%M')}"
                action_label = (
                    "🔑 ขอ OTP ดึงสิทธิ์กลับ"
                    if (not is_followup_reminder and "lib" in dropped_slugs and is_lib_split_brain)
                    else "เปิดหน้าโบรกเกอร์"
                )
                dispatch_kwargs = {
                    "event_key": "broker_session_drop",
                    "category": "broker",
                    "severity": "critical",
                    "title": title,
                    "body": body,
                    "action_tab": "brokers",
                    "action_label": action_label,
                    "action_url": brokers_url,
                    "dedup_key": dedup_key,
                    "meta": {
                        "date": today_str,
                        "dropped_brokers": dropped_slugs,
                        "broker_states": broker_states,
                        "watchdog": True,
                        "reminder": is_followup_reminder,
                    },
                }

            dispatch_res = await notification_dispatcher.dispatch(**dispatch_kwargs)

            pushed = bool(dispatch_res.get("pushed"))
            skip_reason = dispatch_res.get("skip_reason") or dispatch_res.get("skipped_reason")
            should_mark_alerted = pushed or (skip_reason in _TERMINAL_SKIP_REASONS)

            for slug in dropped_slugs:
                if should_mark_alerted:
                    if is_followup_reminder:
                        state["brokers"][slug]["reminder_sent_for_current_drop"] = True
                        state["brokers"][slug]["last_reminded_at"] = checked_at
                    else:
                        state["brokers"][slug]["alerted_for_current_drop"] = True
                        state["brokers"][slug]["last_alerted_at"] = checked_at
                        if not state["brokers"][slug].get("dropped_since_at"):
                            state["brokers"][slug]["dropped_since_at"] = checked_at
                        if slug == "lib" and is_lib_split_brain:
                            state["brokers"][slug]["reminder_sent_for_current_drop"] = True
                            state["brokers"][slug]["split_brain_active"] = True
                            state["brokers"][slug]["alerted_revoked_token_hash"] = lib_probe.get("token_hash")

            rec = {
                "date": today_str,
                "checked": True,
                "notified": pushed,
                "reminder": is_followup_reminder,
                "status": (
                    ("reminded" if is_followup_reminder else "alerted")
                    if pushed
                    else ("alert_skipped" if should_mark_alerted else "dispatch_failed")
                ),
                "dropped": dropped_slugs,
                "broker_states": broker_states,
                "channel": dispatch_res.get("channel"),
                "skip_reason": skip_reason,
                "checked_at": checked_at,
            }
            state["last_checked_at"] = checked_at
            state["last_result"] = rec
            state["history"] = [rec, *(state.get("history") or [])][:30]
            self._save_state(state)
            return rec

    async def notify_reactive_write_revoked(
        self,
        slug: str = "lib",
        *,
        token_hash: Optional[str] = None,
        reason: str = "",
    ) -> Dict[str, Any]:
        """Send 1 immediate LINE + Inbox alert (with MiniApp Brokers CTA) when OMS write authority is revoked,
        and mark the current drop alerted + reminder-suppressed so the watchdog never double-alerts."""
        async with self._lock:
            cur = self._now()
            today_str = cur.strftime("%Y-%m-%d")
            checked_at = cur.isoformat(timespec="seconds")
            state = self._load_state(today_str)
            entry = state["brokers"].get(slug) or _default_broker_entry()

            last_rev_hash = entry.get("alerted_revoked_token_hash")
            if entry.get("alerted_for_current_drop") and (
                not token_hash
                or last_rev_hash == token_hash
                or (entry.get("split_brain_active") and not last_rev_hash)
            ):
                if (
                    (token_hash and not last_rev_hash)
                    or not entry.get("reminder_sent_for_current_drop")
                ):
                    if token_hash and not last_rev_hash:
                        entry["alerted_revoked_token_hash"] = token_hash
                    entry["reminder_sent_for_current_drop"] = True
                    entry["split_brain_active"] = True
                    state["brokers"][slug] = entry
                    self._save_state(state)
                return {
                    "notified": False,
                    "skipped_reason": "already_alerted_for_token",
                    "skip_reason": "already_alerted_for_token",
                }

            title, body, action_label, clean_reason = _build_split_brain_alert_content(
                cur,
                reason,
            )
            from app.services.broker_cdp.trading_facade import build_miniapp_url

            brokers_url = build_miniapp_url(tab="brokers")
            dedup_key = f"lib_write_revoked:{today_str}:{token_hash or 'session'}"
            dispatch_res = await notification_dispatcher.dispatch(
                event_key="broker_session_drop",
                category="broker",
                severity="critical",
                broker=slug,
                title=title,
                body=body,
                action_tab="brokers",
                action_label=action_label,
                action_url=brokers_url,
                dedup_key=dedup_key,
                dedup_ttl_sec=43200,
                meta={
                    "date": today_str,
                    "dropped_brokers": [slug],
                    "write_revoked": True,
                    "read_alive": True,
                    "token_hash": token_hash,
                },
            )
            pushed = bool(dispatch_res.get("pushed"))
            skip_reason = dispatch_res.get("skip_reason") or dispatch_res.get("skipped_reason")
            if pushed or (skip_reason in _TERMINAL_SKIP_REASONS):
                entry["was_authenticated"] = True
                entry["alerted_for_current_drop"] = True
                entry["reminder_sent_for_current_drop"] = True
                entry["split_brain_active"] = True
                entry["alerted_revoked_token_hash"] = token_hash
                entry["last_alerted_at"] = checked_at
                entry["last_state"] = "SESSION_EXPIRED"
                entry["last_drop_reason"] = clean_reason
                if not entry.get("dropped_since_at"):
                    entry["dropped_since_at"] = checked_at
                state["brokers"][slug] = entry
                self._save_state(state)
            return {
                "notified": pushed,
                "channel": dispatch_res.get("channel"),
                "skipped_reason": skip_reason,
                "skip_reason": skip_reason,
            }

    async def tick_once(self, *, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        """Run one scheduler tick; strictly scoped to SET trading days 09:30–17:15 BKK."""
        if not getattr(settings, "BROKER_HEALTH_WATCHDOG_ENABLED", True):
            return None
        cur = self._now(now)
        if not is_trading_day(cur, holidays_path=self._holidays_path_override):
            return None

        start_t = _parse_hhmm(getattr(settings, "BROKER_HEALTH_WATCHDOG_START", "09:30"), (9, 30))
        end_t = _parse_hhmm(getattr(settings, "BROKER_HEALTH_WATCHDOG_END", "17:15"), (17, 15))
        now_t = cur.time().replace(second=0, microsecond=0)
        if not (start_t <= now_t <= end_t):
            return None

        return await self.check_now(force=False, now=cur)

    def get_status(self, *, now: Optional[datetime] = None) -> Dict[str, Any]:
        cur = self._now(now)
        today_str = cur.strftime("%Y-%m-%d")
        state = self._load_state(today_str)
        day_info = market_day_status(cur, holidays_path=self._holidays_path_override)
        start_str = str(getattr(settings, "BROKER_HEALTH_WATCHDOG_START", "09:30") or "09:30")
        end_str = str(getattr(settings, "BROKER_HEALTH_WATCHDOG_END", "17:15") or "17:15")
        enabled = bool(getattr(settings, "BROKER_HEALTH_WATCHDOG_ENABLED", True))
        event_enabled = bool(notification_dispatcher.is_event_enabled("broker_session_drop"))

        return {
            "enabled": enabled and event_enabled,
            "service_enabled": enabled,
            "event_enabled": event_enabled,
            "running": bool(self._running),
            "window_start": start_str,
            "window_end": end_str,
            "interval_sec": self.interval_sec,
            "jitter_sec": self.jitter_sec,
            "reminder_sec": self.reminder_sec,
            "today": today_str,
            "is_trading_day": bool(day_info.get("is_trading_day")),
            "brokers": state.get("brokers") or {},
            "last_checked_at": state.get("last_checked_at"),
            "last_result": state.get("last_result"),
        }


broker_health_watchdog = BrokerHealthWatchdogService()
