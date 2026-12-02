"""Single source of truth for the negotiation (ต่อราคา) time window.

The SET negotiation window differs from the plain trading-hours window: price
negotiation is only legal between 09:55–12:30 and 14:00–16:30 (+07, Mon–Fri),
i.e. it excludes the ATO/ATC auctions at the open/close. Every caller that needs
to gate a ``/nego``-style action must ask this module, never re-derive the clock.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from app.services.set_calendar import format_thai_short_date, is_trading_day, next_trading_day

_BKK = ZoneInfo("Asia/Bangkok")

#: (start, end) for the two negotiation sessions, in Bangkok local time.
_NEGO_SESSIONS = (
    (time(9, 55), time(12, 30)),
    (time(14, 0), time(16, 30)),
)


def _now_bkk(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(_BKK)
    if now.tzinfo is None:
        # A naive datetime is treated as already-Bangkok (tests pass local wall time).
        return now.replace(tzinfo=_BKK)
    return now.astimezone(_BKK)


def is_nego_window(now: Optional[datetime] = None) -> bool:
    """True when ``now`` falls inside a negotiation session on a SET trading day (+07)."""
    bkk = _now_bkk(now)
    if not is_trading_day(bkk):
        return False
    t = bkk.time()
    return any(start <= t < end for start, end in _NEGO_SESSIONS)


def next_open_window(now: Optional[datetime] = None) -> str:
    """Human-readable Thai string naming the next negotiation window.

    Used by the "ตลาดปิด" card so the user knows when to come back without the
    caller having to compute it.
    """
    bkk = _now_bkk(now)
    t = bkk.time()

    if is_trading_day(bkk):
        for start, _end in _NEGO_SESSIONS:
            if t < start:
                return f"เปิดอีกครั้ง {start.strftime('%H:%M')}"

    nxt = next_trading_day(bkk.date())
    open_hhmm = _NEGO_SESSIONS[0][0].strftime("%H:%M")
    if nxt == bkk.date() + timedelta(days=1):
        return f"พรุ่งนี้ {open_hhmm}"
    return f"วันทำการถัดไป ({format_thai_short_date(nxt)}) {open_hhmm}"


__all__ = ["is_nego_window", "next_open_window"]
