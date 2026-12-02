"""Shared SET trading calendar backed by ``settings.SET_HOLIDAYS_PATH``.

Single source of truth for Bangkok wall-clock date checks, SET holidays,
weekday/weekend classification, and next trading day calculation across
schedulers, market clock, and MiniApp API payloads.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union
from zoneinfo import ZoneInfo

from app.core.config import settings

_BKK = ZoneInfo("Asia/Bangkok")
_DEFAULT_HOLIDAYS_PATH = "/home/araya-sawasdichai/trading-runbook/data/reference/holidays/holidays_index.json"
_THAI_WEEKDAYS = ("จ.", "อ.", "พ.", "พฤ.", "ศ.", "ส.", "อา.")
_EN_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_THAI_MONTHS = (
    "",
    "ม.ค.",
    "ก.พ.",
    "มี.ค.",
    "เม.ย.",
    "พ.ค.",
    "มิ.ย.",
    "ก.ค.",
    "ส.ค.",
    "ก.ย.",
    "ต.ค.",
    "พ.ย.",
    "ธ.ค.",
)
_EN_MONTHS = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

# Cache keyed by resolved path string -> (mtime_ns, size, dates_dict)
_HOLIDAY_CACHE: Dict[str, Tuple[int, int, Dict[str, str]]] = {}


def now_bkk(override: Optional[datetime] = None) -> datetime:
    """Return timezone-aware Bangkok (+07) datetime. Naive inputs are treated as BKK."""
    if override is not None:
        return override.astimezone(_BKK) if override.tzinfo else override.replace(tzinfo=_BKK)
    return datetime.now(_BKK)


def _to_date(value: Union[date, datetime, str]) -> date:
    """Normalize date, datetime, or YYYY-MM-DD string to a ``datetime.date`` in BKK."""
    if isinstance(value, datetime):
        return (value.astimezone(_BKK) if value.tzinfo else value.replace(tzinfo=_BKK)).date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if "T" in raw or " " in raw:
        raw = raw.replace("Z", "").split("T")[0].split(" ")[0]
    return date.fromisoformat(raw[:10])


def _resolve_holidays_path(holidays_path: Optional[Union[str, Path]] = None) -> Optional[Path]:
    if holidays_path is not None:
        raw = str(holidays_path).strip()
        return Path(raw) if raw else None
    raw_cfg = getattr(settings, "SET_HOLIDAYS_PATH", None)
    if raw_cfg is None:
        return Path(_DEFAULT_HOLIDAYS_PATH)
    raw = str(raw_cfg).strip()
    return Path(raw) if raw else None


def _load_holiday_dates(
    holidays_path: Optional[Union[str, Path]] = None,
) -> Tuple[Dict[str, str], Optional[str]]:
    """Load SET holiday map (YYYY-MM-DD -> name) with (path, mtime_ns, size) caching."""
    path = _resolve_holidays_path(holidays_path)
    if path is None:
        return {}, "ไม่ได้กำหนด SET_HOLIDAYS_PATH"
    if not path.is_file():
        return {}, f"ไม่พบไฟล์วันหยุด SET: {path}"

    key = str(path)
    try:
        st = os.stat(path)
        cached = _HOLIDAY_CACHE.get(key)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2], None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {}, f"อ่านไฟล์วันหยุด SET ไม่สำเร็จ: {exc}"

    dates = raw.get("dates") if isinstance(raw, dict) else None
    if not isinstance(dates, dict):
        return {}, "รูปแบบ holidays_index.json ไม่ถูกต้อง"

    clean = {str(k): str(v) for k, v in dates.items() if v is not None}
    _HOLIDAY_CACHE[key] = (st.st_mtime_ns, st.st_size, clean)
    return clean, None


def read_holiday_info(
    date_or_str: Union[date, datetime, str],
    *,
    holidays_path: Optional[Union[str, Path]] = None,
) -> Tuple[bool, Optional[str], Optional[str]]:
    """Return ``(is_holiday, holiday_name, calendar_error)`` for the given Bangkok date."""
    date_str = _to_date(date_or_str).isoformat()
    dates, err = _load_holiday_dates(holidays_path=holidays_path)
    if err:
        return False, None, err
    name = dates.get(date_str)
    if name:
        return True, str(name), None
    return False, None, None


def is_set_holiday(
    date_or_str: Union[date, datetime, str],
    *,
    holidays_path: Optional[Union[str, Path]] = None,
) -> bool:
    """Return True when the given date appears in SET holidays_index.json (fail-open)."""
    is_hol, _, _ = read_holiday_info(date_or_str, holidays_path=holidays_path)
    return is_hol


def is_trading_day(
    date_or_dt: Union[date, datetime, str],
    *,
    holidays_path: Optional[Union[str, Path]] = None,
) -> bool:
    """Return True for Mon-Fri dates that are NOT a SET holiday."""
    d = _to_date(date_or_dt)
    if d.weekday() >= 5:
        return False
    return not is_set_holiday(d, holidays_path=holidays_path)


def next_trading_day(
    from_date: Union[date, datetime, str],
    *,
    holidays_path: Optional[Union[str, Path]] = None,
    max_lookahead: int = 30,
) -> date:
    """Find the first SET trading day strictly after ``from_date``."""
    base = _to_date(from_date)
    for offset in range(1, max(1, int(max_lookahead)) + 1):
        cand = base + timedelta(days=offset)
        if is_trading_day(cand, holidays_path=holidays_path):
            return cand
    # Fallback past lookahead (defensive — avoids throwing during prolonged closures)
    cand = base + timedelta(days=1)
    while cand.weekday() >= 5:
        cand += timedelta(days=1)
    return cand


def format_thai_short_date(d: Union[date, datetime, str]) -> str:
    """Format a date compactly in Thai, e.g. ``จ. 2 พ.ย.``."""
    dt_val = _to_date(d)
    wd = _THAI_WEEKDAYS[dt_val.weekday()]
    mo = _THAI_MONTHS[dt_val.month]
    return f"{wd} {dt_val.day} {mo}"


def format_en_short_date(d: Union[date, datetime, str]) -> str:
    """Format a date compactly in English, e.g. ``Mon 2 Nov``."""
    dt_val = _to_date(d)
    wd = _EN_WEEKDAYS[dt_val.weekday()]
    mo = _EN_MONTHS[dt_val.month]
    return f"{wd} {dt_val.day} {mo}"


def next_week_market_schedule(
    now: Optional[Union[date, datetime, str]] = None,
    *,
    holidays_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Compute next week's Mon-Fri SET market open/holiday schedule."""
    d = _to_date(now) if now is not None else now_bkk().date()
    next_monday = d - timedelta(days=d.weekday()) + timedelta(days=7)
    next_friday = next_monday + timedelta(days=4)

    days: list[Dict[str, Any]] = []
    holidays_list: list[Dict[str, Any]] = []
    open_dates: list[str] = []

    for offset in range(5):
        cur = next_monday + timedelta(days=offset)
        is_hol, h_name, _ = read_holiday_info(cur, holidays_path=holidays_path)
        is_open = cur.weekday() < 5 and not is_hol
        wd_th = _THAI_WEEKDAYS[cur.weekday()]
        wd_en = _EN_WEEKDAYS[cur.weekday()]
        short_th = format_thai_short_date(cur)
        short_en = format_en_short_date(cur)
        token_th = f"{wd_th}{cur.day}🟢" if is_open else f"{wd_th}{cur.day}🔴"
        token_en = f"{wd_en} {cur.day}"
        entry: Dict[str, Any] = {
            "date": cur.isoformat(),
            "weekday_th": wd_th,
            "weekday_en": wd_en,
            "short_th": short_th,
            "short_en": short_en,
            "is_open": bool(is_open),
            "holiday_name": h_name if not is_open else None,
            "token_th": token_th,
            "token_en": token_en,
        }
        days.append(entry)
        if is_open:
            open_dates.append(entry["date"])
        else:
            holidays_list.append(
                {
                    "date": entry["date"],
                    "short_th": short_th,
                    "short_en": short_en,
                    "holiday_name": h_name,
                }
            )

    if next_monday.month == next_friday.month:
        range_label_th = f"{next_monday.day}–{next_friday.day} {_THAI_MONTHS[next_friday.month]}"
        range_label_en = f"{next_monday.day}–{next_friday.day} {_EN_MONTHS[next_friday.month]}"
    else:
        range_label_th = (
            f"{next_monday.day} {_THAI_MONTHS[next_monday.month]}–"
            f"{next_friday.day} {_THAI_MONTHS[next_friday.month]}"
        )
        range_label_en = (
            f"{next_monday.day} {_EN_MONTHS[next_monday.month]}–"
            f"{next_friday.day} {_EN_MONTHS[next_friday.month]}"
        )

    first_open = next((item for item in days if item["is_open"]), None)
    compact_line_th = " ".join(item["token_th"] for item in days)
    open_count = len(open_dates)
    if holidays_list:
        hol_txt = ", ".join(
            f"{h['short_th']} ({h['holiday_name'] or 'วันหยุดตลาด'})" for h in holidays_list
        )
        summary_th = f"{range_label_th}: เปิด {open_count}/5 วัน (หยุด {hol_txt})"
        hol_txt_en = ", ".join(
            f"{h['short_en']} ({h['holiday_name'] or 'Market Holiday'})" for h in holidays_list
        )
        summary_en = f"{range_label_en}: {open_count}/5 open (Closed: {hol_txt_en})"
    else:
        summary_th = f"{range_label_th}: เปิด {open_count}/5 วัน (เปิดครบทุกวัน)"
        summary_en = f"{range_label_en}: {open_count}/5 open (Full week)"

    return {
        "ref_date": d.isoformat(),
        "week_start": next_monday.isoformat(),
        "week_end": next_friday.isoformat(),
        "range_label_th": range_label_th,
        "range_label_en": range_label_en,
        "open_count": open_count,
        "total_weekdays": 5,
        "open_dates": open_dates,
        "first_open_date": first_open["date"] if first_open else None,
        "first_open_label_th": first_open["short_th"] if first_open else None,
        "first_open_label_en": first_open["short_en"] if first_open else None,
        "days": days,
        "holidays": holidays_list,
        "compact_line_th": compact_line_th,
        "summary_th": summary_th,
        "summary_en": summary_en,
    }


def week_market_calendar(
    now: Optional[Union[date, datetime, str]] = None,
    *,
    week_offset: int = 0,
    holidays_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Return a 7-day Mon-Sun calendar with day types (Trading Day, Weekend, SET Holiday)."""
    today = _to_date(now) if now is not None else now_bkk().date()
    offset_int = int(week_offset)
    base_monday = today - timedelta(days=today.weekday())
    week_monday = base_monday + timedelta(days=7 * offset_int)
    week_sunday = week_monday + timedelta(days=6)

    days: list[Dict[str, Any]] = []
    holidays_list: list[Dict[str, Any]] = []
    trading_days_count = 0
    weekend_count = 0
    holiday_count = 0

    for idx in range(7):
        cur = week_monday + timedelta(days=idx)
        wd = cur.weekday()
        is_weekend = wd >= 5
        is_hol_raw, h_name, _ = read_holiday_info(cur, holidays_path=holidays_path)
        is_holiday = (not is_weekend) and is_hol_raw
        is_trading = (not is_weekend) and (not is_holiday)
        if is_holiday:
            day_type = "MARKET_HOLIDAY"
            holiday_count += 1
        elif is_weekend:
            day_type = "WEEKEND"
            weekend_count += 1
        else:
            day_type = "TRADING_DAY"
            trading_days_count += 1

        short_th = format_thai_short_date(cur)
        short_en = format_en_short_date(cur)
        entry: Dict[str, Any] = {
            "date": cur.isoformat(),
            "day_num": cur.day,
            "weekday": wd,
            "weekday_th": _THAI_WEEKDAYS[wd],
            "weekday_en": _EN_WEEKDAYS[wd],
            "short_th": short_th,
            "short_en": short_en,
            "day_type": day_type,
            "is_today": cur == today,
            "is_trading_day": is_trading,
            "is_weekend": is_weekend,
            "is_holiday": is_holiday,
            "has_weekly_job": wd == 5,
            "holiday_name": h_name if is_holiday else None,
        }
        days.append(entry)
        if is_holiday:
            holidays_list.append(
                {
                    "date": entry["date"],
                    "short_th": short_th,
                    "short_en": short_en,
                    "holiday_name": h_name,
                }
            )

    if week_monday.month == week_sunday.month:
        range_label_th = f"{week_monday.day}–{week_sunday.day} {_THAI_MONTHS[week_sunday.month]}"
        range_label_en = f"{week_monday.day}–{week_sunday.day} {_EN_MONTHS[week_sunday.month]}"
    else:
        range_label_th = (
            f"{week_monday.day} {_THAI_MONTHS[week_monday.month]}–"
            f"{week_sunday.day} {_THAI_MONTHS[week_sunday.month]}"
        )
        range_label_en = (
            f"{week_monday.day} {_EN_MONTHS[week_monday.month]}–"
            f"{week_sunday.day} {_EN_MONTHS[week_sunday.month]}"
        )

    return {
        "ref_date": today.isoformat(),
        "week_offset": offset_int,
        "is_current_week": offset_int == 0,
        "week_start": week_monday.isoformat(),
        "week_end": week_sunday.isoformat(),
        "range_label_th": range_label_th,
        "range_label_en": range_label_en,
        "trading_days_count": trading_days_count,
        "weekend_count": weekend_count,
        "holiday_count": holiday_count,
        "days": days,
        "holidays": holidays_list,
    }


def market_day_status(
    now: Optional[datetime] = None,
    *,
    holidays_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Return structured SET trading-day status for schedulers and UI."""
    cur = now_bkk(now)
    d = cur.date()
    weekday = d.weekday()
    is_weekday = weekday < 5
    is_holiday, holiday_name, calendar_error = read_holiday_info(d, holidays_path=holidays_path)
    trading = is_weekday and not is_holiday
    if trading:
        day_type = "TRADING_DAY"
        today_schedule_scope = "daily"
        closed_reason: Optional[str] = None
        closed_reason_en: Optional[str] = None
        day_label_th = "วันทำการตลาด SET"
        day_label_en = "SET Trading Day"
    elif is_holiday:
        day_type = "MARKET_HOLIDAY"
        today_schedule_scope = "closed"
        closed_reason = f"วันหยุดตลาด SET ({holiday_name})" if holiday_name else "วันหยุดตลาด SET"
        closed_reason_en = f"SET Market Holiday ({holiday_name})" if holiday_name else "SET Market Holiday"
        day_label_th = closed_reason
        day_label_en = closed_reason_en
    elif weekday == 5:
        day_type = "SATURDAY"
        today_schedule_scope = "weekly"
        closed_reason = "วันเสาร์ · ตลาดปิด"
        closed_reason_en = "Saturday · Market Closed"
        day_label_th = "วันเสาร์ (รอบรายสัปดาห์)"
        day_label_en = "Saturday (Weekly Cycle)"
    else:
        day_type = "SUNDAY"
        today_schedule_scope = "closed"
        closed_reason = "วันอาทิตย์ · ตลาดปิด"
        closed_reason_en = "Sunday · Market Closed"
        day_label_th = "วันอาทิตย์ (ตลาดปิด)"
        day_label_en = "Sunday (Market Closed)"
    nxt = next_trading_day(d, holidays_path=holidays_path)
    return {
        "date": d.isoformat(),
        "weekday": weekday,
        "day_type": day_type,
        "today_schedule_scope": today_schedule_scope,
        "day_label_th": day_label_th,
        "day_label_en": day_label_en,
        "is_weekday": is_weekday,
        "is_holiday": is_holiday,
        "holiday_name": holiday_name,
        "is_trading_day": trading,
        "closed_reason": closed_reason,
        "closed_reason_en": closed_reason_en,
        "next_trading_day": nxt.isoformat(),
        "next_trading_day_label": format_thai_short_date(nxt),
        "next_trading_day_label_en": format_en_short_date(nxt),
        "calendar_error": calendar_error,
    }


__all__ = [
    "format_en_short_date",
    "format_thai_short_date",
    "is_set_holiday",
    "is_trading_day",
    "market_day_status",
    "next_trading_day",
    "next_week_market_schedule",
    "now_bkk",
    "read_holiday_info",
    "week_market_calendar",
]
