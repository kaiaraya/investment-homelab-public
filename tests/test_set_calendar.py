"""Unit tests for shared SET trading calendar (``app/services/set_calendar.py``)."""

from __future__ import annotations

from datetime import date, datetime
import json
import os
from zoneinfo import ZoneInfo

import pytest

from app.core.config import settings
from app.services import set_calendar as sc


@pytest.fixture
def tmp_holidays(tmp_path, monkeypatch):
    p = tmp_path / "holidays_index.json"
    p.write_text(
        json.dumps(
            {
                "market": "SET",
                "dates": {
                    "2026-12-07": "ชดเชยวันพ่อแห่งชาติ",
                    "2026-12-10": "วันรัฐธรรมนูญ",
                    "2026-12-11": "วันหยุดพิเศษทดสอบ",
                    "2026-12-31": "วันสิ้นปี",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "SET_HOLIDAYS_PATH", str(p))
    return p


def test_trading_day_weekday_weekend_and_set_holiday(tmp_holidays):
    assert sc.is_trading_day(date(2026, 12, 4)) is True  # Friday
    assert sc.is_trading_day(date(2026, 12, 5)) is False  # Saturday
    assert sc.is_trading_day(date(2026, 12, 6)) is False  # Sunday
    assert sc.is_trading_day(date(2026, 12, 7)) is False  # Mon holiday
    assert sc.is_trading_day("2026-12-08") is True  # Tuesday

    is_hol, name, err = sc.read_holiday_info("2026-12-07")
    assert is_hol is True
    assert name == "ชดเชยวันพ่อแห่งชาติ"
    assert err is None


def test_next_trading_day_skips_weekend_and_consecutive_holidays(tmp_holidays):
    # Fri 2026-12-04 -> skips Sat 5, Sun 6, Mon 7 (holiday) -> Tue 2026-12-08
    assert sc.next_trading_day(date(2026, 12, 4)) == date(2026, 12, 8)
    # Wed 2026-12-09 -> skips Thu 10, Fri 11, Sat 12, Sun 13 -> Mon 2026-12-14
    assert sc.next_trading_day(date(2026, 12, 9)) == date(2026, 12, 14)
    assert sc.format_thai_short_date(date(2026, 12, 8)) == "อ. 8 ธ.ค."


def test_market_day_status_and_timezone_normalization(tmp_holidays):
    # UTC 2026-12-06 18:00 == BKK 2026-12-07 01:00 (Monday holiday in Bangkok)
    utc_dt = datetime(2026, 12, 6, 18, 0, tzinfo=ZoneInfo("UTC"))
    st = sc.market_day_status(utc_dt)
    assert st["date"] == "2026-12-07"
    assert st["is_weekday"] is True
    assert st["is_holiday"] is True
    assert st["holiday_name"] == "ชดเชยวันพ่อแห่งชาติ"
    assert st["is_trading_day"] is False
    assert "วันหยุดตลาด SET" in st["closed_reason"]
    assert st["next_trading_day"] == "2026-12-08"
    assert st["next_trading_day_label"] == "อ. 8 ธ.ค."


def test_missing_or_corrupt_holiday_file_fails_open_with_error(tmp_path, monkeypatch):
    missing = tmp_path / "does_not_exist.json"
    monkeypatch.setattr(settings, "SET_HOLIDAYS_PATH", str(missing))
    is_hol, name, err = sc.read_holiday_info("2026-12-07")
    assert is_hol is False
    assert name is None
    assert "ไม่พบไฟล์วันหยุด SET" in err
    assert sc.is_trading_day("2026-12-07") is True  # fail-open for weekday

    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    monkeypatch.setattr(settings, "SET_HOLIDAYS_PATH", str(bad))
    is_hol2, name2, err2 = sc.read_holiday_info("2026-12-07")
    assert is_hol2 is False
    assert name2 is None
    assert "อ่านไฟล์วันหยุด SET ไม่สำเร็จ" in err2


def test_cache_refreshes_when_file_updates(tmp_holidays):
    assert sc.is_set_holiday("2026-12-15") is False
    tmp_holidays.write_text(
        json.dumps({"dates": {"2026-12-15": "วันหยุดใหม่"}}),
        encoding="utf-8",
    )
    # Bump mtime explicitly in case filesystem clock resolution matches within the same tick
    st = os.stat(tmp_holidays)
    os.utime(tmp_holidays, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert sc.is_set_holiday("2026-12-15") is True


def test_next_week_market_schedule_all_open_and_with_holidays(tmp_holidays):
    # Saturday 2026-11-21 -> Mon 2026-11-23 .. Fri 2026-11-27 (5/5 open)
    nw_open = sc.next_week_market_schedule(date(2026, 11, 21))
    assert nw_open["week_start"] == "2026-11-23"
    assert nw_open["week_end"] == "2026-11-27"
    assert nw_open["open_count"] == 5
    assert nw_open["total_weekdays"] == 5
    assert nw_open["first_open_date"] == "2026-11-23"
    assert nw_open["holidays"] == []
    assert "เปิด 5/5 วัน" in nw_open["summary_th"]

    # Saturday 2026-12-05 -> Mon 2026-12-07 (holiday), Thu 10 (holiday), Fri 11 (holiday) -> 2/5 open
    nw_hol = sc.next_week_market_schedule(date(2026, 12, 5))
    assert nw_hol["week_start"] == "2026-12-07"
    assert nw_hol["week_end"] == "2026-12-11"
    assert nw_hol["open_count"] == 2
    assert nw_hol["first_open_date"] == "2026-12-08"
    assert nw_hol["open_dates"] == ["2026-12-08", "2026-12-09"]
    assert [h["date"] for h in nw_hol["holidays"]] == ["2026-12-07", "2026-12-10", "2026-12-11"]
    assert nw_hol["holidays"][0]["holiday_name"] == "ชดเชยวันพ่อแห่งชาติ"


def test_market_day_status_classifies_all_four_day_types(tmp_holidays):
    bkk = ZoneInfo("Asia/Bangkok")
    # Trading weekday: Mon 2026-11-23
    tr = sc.market_day_status(datetime(2026, 11, 23, 10, 0, tzinfo=bkk))
    assert tr["day_type"] == "TRADING_DAY"
    assert tr["today_schedule_scope"] == "daily"
    assert tr["weekday"] == 0
    assert tr["is_trading_day"] is True

    # Saturday: 2026-11-21
    sat = sc.market_day_status(datetime(2026, 11, 21, 10, 0, tzinfo=bkk))
    assert sat["day_type"] == "SATURDAY"
    assert sat["today_schedule_scope"] == "weekly"
    assert sat["weekday"] == 5
    assert sat["is_trading_day"] is False

    # Sunday: 2026-11-22
    sun = sc.market_day_status(datetime(2026, 11, 22, 10, 0, tzinfo=bkk))
    assert sun["day_type"] == "SUNDAY"
    assert sun["today_schedule_scope"] == "closed"
    assert sun["weekday"] == 6
    assert sun["is_trading_day"] is False

    # SET Market Holiday on weekday: Mon 2026-12-07
    hol = sc.market_day_status(datetime(2026, 12, 7, 10, 0, tzinfo=bkk))
    assert hol["day_type"] == "MARKET_HOLIDAY"
    assert hol["today_schedule_scope"] == "closed"
    assert hol["is_holiday"] is True
    assert hol["holiday_name"] == "ชดเชยวันพ่อแห่งชาติ"
    assert hol["next_trading_day"] == "2026-12-08"
    assert hol["next_trading_day_label_en"] == "Tue 8 Dec"


def test_week_market_calendar_7day_types_offsets_and_holidays(tmp_holidays):
    # Anchor on Sunday 2026-11-22 -> current week Mon 16..Sun 22 Nov 2026
    w0 = sc.week_market_calendar(date(2026, 11, 22), week_offset=0)
    assert w0["week_offset"] == 0
    assert w0["is_current_week"] is True
    assert w0["week_start"] == "2026-11-16"
    assert w0["week_end"] == "2026-11-22"
    assert w0["range_label_th"] == "16–22 พ.ย."
    assert w0["range_label_en"] == "16–22 Nov"
    assert len(w0["days"]) == 7
    assert w0["trading_days_count"] == 5
    assert w0["weekend_count"] == 2
    assert w0["holiday_count"] == 0

    by_date = {d["date"]: d for d in w0["days"]}
    assert by_date["2026-11-16"]["day_type"] == "TRADING_DAY"
    assert by_date["2026-11-21"]["day_type"] == "WEEKEND"
    assert by_date["2026-11-21"]["has_weekly_job"] is True
    assert by_date["2026-11-22"]["day_type"] == "WEEKEND"
    assert by_date["2026-11-22"]["is_today"] is True

    # Cross-month week_offset=2 -> Nov 30..Dec 6 (crosses Nov->Dec)
    w2 = sc.week_market_calendar(date(2026, 11, 22), week_offset=2)
    assert w2["week_start"] == "2026-11-30"
    assert w2["week_end"] == "2026-12-06"
    assert w2["range_label_th"] == "30 พ.ย.–6 ธ.ค."
    assert w2["range_label_en"] == "30 Nov–6 Dec"

    # week_offset=3 -> Dec 7..13 includes SET Holidays (Dec 7, 10, 11) + Weekends
    w3 = sc.week_market_calendar(date(2026, 11, 22), week_offset=3)
    assert w3["is_current_week"] is False
    assert w3["holiday_count"] == 3
    assert w3["trading_days_count"] == 2
    assert w3["weekend_count"] == 2
    b3 = {d["date"]: d for d in w3["days"]}
    assert b3["2026-12-07"]["day_type"] == "MARKET_HOLIDAY"
    assert b3["2026-12-07"]["holiday_name"] == "ชดเชยวันพ่อแห่งชาติ"
    assert b3["2026-12-08"]["day_type"] == "TRADING_DAY"
    assert b3["2026-12-12"]["day_type"] == "WEEKEND"

    # Previous week offset=-1
    wm1 = sc.week_market_calendar(date(2026, 11, 22), week_offset=-1)
    assert wm1["week_start"] == "2026-11-09"
    assert wm1["week_end"] == "2026-11-15"
