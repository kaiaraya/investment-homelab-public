"""Unit tests for the zero-risk 09:30 Pre-Market Broker Login Reminder."""

from __future__ import annotations

from datetime import datetime
import json
from zoneinfo import ZoneInfo

import pytest

from app.core.config import settings
from app.services import premarket_reminder as mod
from app.services.kill_switch_service import kill_switch_service
from app.services.premarket_reminder import PremarketLoginReminderService

_BKK = ZoneInfo("Asia/Bangkok")


def _bkk(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=_BKK)


@pytest.fixture
def isolated_reminder(tmp_path, monkeypatch):
    hol_file = tmp_path / "holidays_index.json"
    hol_file.write_text(
        json.dumps({"dates": {"2026-12-07": "ชดเชยวันพ่อแห่งชาติ"}}, ensure_ascii=False),
        encoding="utf-8",
    )
    state_file = tmp_path / "premarket_reminder_state.json"
    monkeypatch.setattr(settings, "SET_HOLIDAYS_PATH", str(hol_file))
    monkeypatch.setattr(settings, "PREMARKET_LOGIN_REMINDER_ENABLED", True)
    monkeypatch.setattr(settings, "PREMARKET_LOGIN_REMINDER_TIME", "09:30")
    monkeypatch.setattr(settings, "PREMARKET_LOGIN_REMINDER_WINDOW_END", "09:55")
    monkeypatch.setattr(settings, "PREMARKET_LOGIN_REMINDER_STATE_PATH", str(state_file))
    monkeypatch.setattr(settings, "LIFF_ID", "2012540531-S5Ozs4US")
    monkeypatch.setattr(kill_switch_service, "is_active", lambda: False)
    return state_file, hol_file


@pytest.mark.asyncio
async def test_skips_weekend_holiday_and_outside_window(isolated_reminder, monkeypatch):
    state_file, _ = isolated_reminder
    probe_calls = []
    dispatch_calls = []

    async def fake_probe(broker, purpose=None):
        probe_calls.append((broker, purpose))
        return {"broker": broker, "state": "DAEMON_DOWN"}

    async def fake_dispatch(**kwargs):
        dispatch_calls.append(kwargs)
        return {"pushed": True, "channel": "primary"}

    monkeypatch.setattr(mod.session_probe, "cdp_session_status", fake_probe)
    monkeypatch.setattr(mod.notification_dispatcher, "dispatch", fake_dispatch)

    svc = PremarketLoginReminderService(state_path=str(state_file))

    # Weekend (Sat 09:35)
    assert await svc.tick_once(now=_bkk(2026, 12, 5, 9, 35)) is None
    # SET Weekday Holiday (Mon 2026-12-07 09:35)
    assert await svc.tick_once(now=_bkk(2026, 12, 7, 9, 35)) is None
    # Before 09:30 on trading day
    assert await svc.tick_once(now=_bkk(2026, 12, 8, 9, 29)) is None
    # At/after 09:55 on trading day
    assert await svc.tick_once(now=_bkk(2026, 12, 8, 9, 55)) is None

    assert probe_calls == []
    assert dispatch_calls == []


@pytest.mark.asyncio
async def test_silent_when_both_brokers_authenticated_and_dedups_day(isolated_reminder, monkeypatch):
    state_file, _ = isolated_reminder
    probe_calls = []
    dispatch_calls = []

    async def fake_probe(broker, purpose=None):
        probe_calls.append((broker, purpose))
        return {"broker": broker, "state": "AUTHENTICATED"}

    async def fake_dispatch(**kwargs):
        dispatch_calls.append(kwargs)
        return {"pushed": True, "channel": "primary"}

    monkeypatch.setattr(mod.session_probe, "cdp_session_status", fake_probe)
    monkeypatch.setattr(mod.notification_dispatcher, "dispatch", fake_dispatch)

    svc = PremarketLoginReminderService(state_path=str(state_file))
    res = await svc.tick_once(now=_bkk(2026, 12, 8, 9, 30))
    assert res is not None
    assert res["status"] == "all_ready"
    assert res["notified"] is False
    assert res["missing"] == []
    assert set(probe_calls) == {("kss", "streaming"), ("lib", "portfolio")}
    assert dispatch_calls == []

    # Subsequent tick same day does NOT re-probe or notify
    assert await svc.tick_once(now=_bkk(2026, 12, 8, 9, 35)) is None
    assert len(probe_calls) == 2

    snap = svc.get_status(now=_bkk(2026, 12, 8, 9, 36))
    assert snap["today_status"] == "all_ready"


@pytest.mark.asyncio
async def test_pushes_once_when_missing_broker_with_safe_deeplink(isolated_reminder, monkeypatch):
    state_file, _ = isolated_reminder
    dispatch_calls = []

    async def fake_probe(broker, purpose=None):
        if broker == "kss":
            return {"broker": broker, "state": "DAEMON_DOWN", "reason": "not running"}
        return {"broker": broker, "state": "AUTHENTICATED"}

    async def fake_dispatch(**kwargs):
        dispatch_calls.append(kwargs)
        return {"pushed": True, "channel": "primary", "skip_reason": None}

    monkeypatch.setattr(mod.session_probe, "cdp_session_status", fake_probe)
    monkeypatch.setattr(mod.notification_dispatcher, "dispatch", fake_dispatch)

    svc = PremarketLoginReminderService(state_path=str(state_file))
    res = await svc.tick_once(now=_bkk(2026, 12, 8, 9, 31))
    assert res is not None
    assert res["status"] == "reminded"
    assert res["notified"] is True
    assert res["missing"] == ["kss"]
    assert len(dispatch_calls) == 1

    call = dispatch_calls[0]
    assert call["event_key"] == "premarket_login_reminder"
    assert "KSS" in call["title"] and "LIB" not in call["title"]
    assert "KSS: 🔴" in call["body"]
    assert "LIB: 🟢" in call["body"]
    assert call["action_tab"] == "brokers"
    assert call["action_url"] == "https://miniapp.line.me/2012540531-S5Ozs4US?tab=brokers"
    assert "autologin" not in call["action_url"]

    # Restarting service on same trading day loads persisted JSON and skips duplicate alert
    svc_restarted = PremarketLoginReminderService(state_path=str(state_file))
    assert await svc_restarted.tick_once(now=_bkk(2026, 12, 8, 9, 45)) is None
    assert len(dispatch_calls) == 1

    # Next trading day fires fresh if still not logged in
    res_next = await svc_restarted.tick_once(now=_bkk(2026, 12, 9, 9, 30))
    assert res_next is not None
    assert res_next["status"] == "reminded"
    assert len(dispatch_calls) == 2


@pytest.mark.asyncio
async def test_both_missing_kill_switch_and_terminal_skip(isolated_reminder, monkeypatch):
    state_file, _ = isolated_reminder
    dispatch_calls = []

    async def fake_probe(broker, purpose=None):
        return {"broker": broker, "state": "LOGIN_PAGE"}

    async def fake_dispatch(**kwargs):
        dispatch_calls.append(kwargs)
        return {"pushed": False, "channel": None, "skip_reason": "quota_saver_mode"}

    monkeypatch.setattr(mod.session_probe, "cdp_session_status", fake_probe)
    monkeypatch.setattr(mod.notification_dispatcher, "dispatch", fake_dispatch)

    # Kill-switch blocks check_now without probing or dispatching
    monkeypatch.setattr(kill_switch_service, "is_active", lambda: True)
    svc = PremarketLoginReminderService(state_path=str(state_file))
    res_ks = await svc.tick_once(now=_bkk(2026, 12, 8, 9, 32))
    assert res_ks["status"] == "kill_switch_active"
    assert dispatch_calls == []

    # Next day without kill-switch, quota_saver_mode marks today handled so it does not spin
    monkeypatch.setattr(kill_switch_service, "is_active", lambda: False)
    res_skip = await svc.tick_once(now=_bkk(2026, 12, 9, 9, 32))
    assert res_skip["status"] == "reminder_skipped"
    assert res_skip["notified"] is False
    assert "KSS + LIB" in dispatch_calls[0]["title"]
    assert await svc.tick_once(now=_bkk(2026, 12, 9, 9, 35)) is None
    assert len(dispatch_calls) == 1


@pytest.mark.asyncio
async def test_premarket_reminder_warns_when_liberator_jwt_expires_before_close(tmp_path, monkeypatch):
    import app.services.premarket_reminder as mod

    state_file = tmp_path / "premarket_state_exp.json"
    monkeypatch.setattr(mod, "is_trading_day", lambda *_a, **_kw: True)
    monkeypatch.setattr(mod.kill_switch_service, "is_active", lambda: False)

    async def fake_probe(broker, purpose=None):
        if broker == "kss":
            return {"state": "AUTHENTICATED", "daemon_up": True}
        return {
            "state": "AUTHENTICATED",
            "daemon_up": True,
            "expires_before_market_close": True,
            "token_expires_hhmm": "11:00",
        }

    dispatch_calls = []

    async def fake_dispatch(**kwargs):
        dispatch_calls.append(kwargs)
        return {"pushed": True, "channel": "notify", "skip_reason": None}

    monkeypatch.setattr(mod.session_probe, "cdp_session_status", fake_probe)
    monkeypatch.setattr(mod.notification_dispatcher, "dispatch", fake_dispatch)

    svc = PremarketLoginReminderService(state_path=str(state_file))
    res = await svc.tick_once(now=_bkk(2026, 12, 10, 9, 31))
    assert res is not None
    assert res["notified"] is True
    assert res["missing"] == ["lib"]
    assert len(dispatch_calls) == 1
    assert "11:00" in dispatch_calls[0]["title"]
    assert "11:00" in dispatch_calls[0]["body"]
    assert "ก่อนปิดตลาด 17:15" in dispatch_calls[0]["body"]

