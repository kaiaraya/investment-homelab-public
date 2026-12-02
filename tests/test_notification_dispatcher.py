"""Unit tests for 1:1 Dual-OA LINE Notification Dispatcher."""

from __future__ import annotations

import json
import pytest

from app.core.config import settings
from app.services.miniapp_inbox import miniapp_inbox
from app.services.notification_dispatcher import (
    EVENT_CATALOG,
    NotificationDispatcher,
    is_valid_1to1_user_id,
)


def test_1to1_user_id_validator_rejects_groups_rooms_and_empty():
    assert is_valid_1to1_user_id("U" + "a" * 32) is True
    assert is_valid_1to1_user_id("U_ADMIN") is True
    assert is_valid_1to1_user_id("C1234567890abcdef") is False
    assert is_valid_1to1_user_id("R1234567890abcdef") is False
    assert is_valid_1to1_user_id("") is False
    assert is_valid_1to1_user_id(None) is False
    assert is_valid_1to1_user_id("U bad id") is False


@pytest.mark.asyncio
async def test_settings_persistence_and_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "NOTIFICATION_SETTINGS_PATH", str(tmp_path / "notif_settings.json"))
    d = NotificationDispatcher()
    cur = d.get_settings()
    assert cur["master_enabled"] is True
    assert cur["quota_saver_pct"] == 85.0
    assert cur["channel_order"] == "primary_first"
    assert cur["events"]["order_matched"] is True
    assert cur["events"]["critical_error"] is True
    assert cur["events"]["daily_manual"] is True
    assert cur["events"]["daily_morning"] is True
    assert cur["events"]["weekly_run"] is True
    assert cur["events"]["snapshot_hitl_ready"] is True
    assert cur["events"]["premarket_login_reminder"] is True
    assert cur["events"]["runbook_exit"] is True
    assert cur["events"]["suggest_entry_ready"] is True
    assert cur["events"]["post_close_sbl"] is True
    assert cur["events"]["eod_summary"] is False
    assert cur["events"]["daily_eod_sync_ok"] is False
    assert cur["events"]["auto_nego_amended"] is False
    assert cur["events"]["trust_admin"] is True
    assert cur["events"]["broker_session_drop"] is True
    assert len(EVENT_CATALOG) == 16
    bsd_spec = next(e for e in EVENT_CATALOG if e["key"] == "broker_session_drop")
    assert bsd_spec["priority"] == "P0"
    assert bsd_spec["default_enabled"] is True
    assert bsd_spec["action_tab"] == "brokers"
    pm_spec = next(e for e in EVENT_CATALOG if e["key"] == "premarket_login_reminder")
    assert pm_spec["priority"] == "P1"
    assert pm_spec["default_enabled"] is True
    assert pm_spec["action_tab"] == "brokers"
    trust_spec = next(e for e in EVENT_CATALOG if e["key"] == "trust_admin")
    assert trust_spec["priority"] == "P1"
    assert trust_spec["default_enabled"] is True
    assert trust_spec["action_tab"] == "portfolio"

    updated = await d.update_settings(
        master_enabled=True,
        quota_saver_pct=90.0,
        events={"eod_summary": True, "daily_morning": False, "unknown_key": True},
    )
    assert updated["quota_saver_pct"] == 90.0
    assert updated["events"]["eod_summary"] is True
    assert updated["events"]["daily_morning"] is False
    assert "unknown_key" not in updated["events"]

    # Fresh instance reads persisted file
    d2 = NotificationDispatcher()
    assert d2.is_event_enabled("eod_summary") is True
    assert d2.is_event_enabled("daily_morning") is False


@pytest.mark.asyncio
async def test_dual_oa_auto_failover_on_429_and_quota_saver(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "NOTIFICATION_SETTINGS_PATH", str(tmp_path / "notif_settings.json"))
    monkeypatch.setattr(settings, "MINIAPP_INBOX_STATE_PATH", str(tmp_path / "inbox.json"))
    monkeypatch.setattr(settings, "ALERTS_DB_PATH", str(tmp_path / "alerts.db"))
    monkeypatch.setattr(settings, "AUTOMATED_LINE_PUSH_ENABLED", True)
    monkeypatch.setattr(settings, "LINE_SIMULATION_MODE", False)
    monkeypatch.setattr(settings, "LINE_NOTIFY_CHANNEL_ACCESS_TOKEN", "tok_notify_live")
    monkeypatch.setattr(settings, "LINE_NOTIFY_TARGET_USER_ID", "U_NOTIFY_TARGET")
    monkeypatch.setattr(settings, "LINE_NOTIFY_FAILOVER_ENABLED", True)
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", "tok_primary_live")
    monkeypatch.setattr(settings, "LINE_ADMIN_USER_ID", "U_PRIMARY_ADMIN")
    monkeypatch.setattr(settings, "LINE_GROUP_ID", "C_GROUP_NEVER_USED")

    from app.services.line_service import line_service
    line_service._push_quota_exhausted = False

    notify_used = {"val": 50}
    primary_used = {"val": 100}
    push_calls = []

    class _Resp:
        def __init__(self, code, data=None, text="ok"):
            self.status_code = code
            self._data = data or {}
            self.text = text

        def json(self):
            return self._data

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            tok = (headers or {}).get("Authorization", "")
            used = notify_used["val"] if "tok_notify_live" in tok else primary_used["val"]
            if url.endswith("/consumption"):
                return _Resp(200, {"totalUsage": used})
            return _Resp(200, {"type": "limited", "value": 300})

        async def post(self, url, headers=None, json=None):
            tok = (headers or {}).get("Authorization", "")
            push_calls.append({"tok": tok, "to": (json or {}).get("to"), "msgs": (json or {}).get("messages")})
            if "tok_primary_live" in tok:
                return _Resp(429, text="Monthly limit reached")
            return _Resp(200)

    monkeypatch.setattr("app.services.notification_dispatcher.httpx.AsyncClient", _FakeClient)
    monkeypatch.setattr("app.services.miniapp_inbox.httpx.AsyncClient", _FakeClient)

    d = NotificationDispatcher()
    # Default order is primary_first (@678clhio -> @177ltsrq).
    # 1. Primary @678clhio returns 429 -> fails over to Homelab Alerts (@177ltsrq)
    r1 = await d.dispatch(
        event_key="order_matched",
        title="✅ Order Matched: PTT",
        body="BUY PTT 1,000 @ 34.50",
        severity="success",
        action_url="https://miniapp.line.me/2012540531-S5Ozs4US?tab=orders",
    )
    assert r1["pushed"] is True
    assert r1["channel"] == "notify"
    assert len(push_calls) == 2
    assert push_calls[0]["to"] == "U_PRIMARY_ADMIN"
    assert push_calls[1]["to"] == "U_NOTIFY_TARGET"
    assert len(push_calls[1]["msgs"]) == 1  # single message = 1 quota unit

    # 2. Next P1 event when primary is exhausted (300/300) and failover notify quota is at 90% (>= 85% Quota Saver) -> muted to Inbox
    primary_used["val"] = 300
    notify_used["val"] = 270
    await d.get_channels_quota_status(force_refresh=True)
    r_p1 = await d.dispatch(event_key="daily_morning", title="Morning Ready", body="All set")
    assert r_p1["pushed"] is False
    assert r_p1["skip_reason"] == "quota_saver_mode"

    # 3. P0 event STILL goes through even in Quota Saver mode
    r_p0 = await d.dispatch(event_key="critical_error", title="🚨 SBL Fail", body="PTG fail", dedup_key="k1", dedup_ttl_sec=60)
    assert r_p0["pushed"] is True
    assert r_p0["channel"] == "notify"

    # 4. Dedup prevents immediate repeat
    r_dup = await d.dispatch(event_key="critical_error", title="🚨 SBL Fail", body="PTG fail", dedup_key="k1", dedup_ttl_sec=60)
    assert r_dup["pushed"] is False
    assert r_dup["skip_reason"] == "deduped"

    # Verify Inbox mirrored non-deduped events
    inbox = await miniapp_inbox.list_items()
    assert inbox["total"] == 3


@pytest.mark.asyncio
async def test_channel_order_switch_notify_first_and_simulation_no_http(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "NOTIFICATION_SETTINGS_PATH", str(tmp_path / "notif_settings.json"))
    monkeypatch.setattr(settings, "MINIAPP_INBOX_STATE_PATH", str(tmp_path / "inbox.json"))
    monkeypatch.setattr(settings, "ALERTS_DB_PATH", str(tmp_path / "alerts.db"))
    monkeypatch.setattr(settings, "AUTOMATED_LINE_PUSH_ENABLED", True)
    monkeypatch.setattr(settings, "LINE_NOTIFY_CHANNEL_ACCESS_TOKEN", "tok_real_should_not_call_api")
    monkeypatch.setattr(settings, "LINE_NOTIFY_TARGET_USER_ID", "U_NOTIFY_TARGET")
    monkeypatch.setattr(settings, "LINE_NOTIFY_FAILOVER_ENABLED", True)
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", "tok_primary_live")
    monkeypatch.setattr(settings, "LINE_ADMIN_USER_ID", "U_PRIMARY_ADMIN")

    # 1. Simulation mode with a real-looking token must NEVER hit httpx.AsyncClient
    monkeypatch.setattr(settings, "LINE_SIMULATION_MODE", True)

    class _ExplodingClient:
        def __init__(self, *a, **k):
            raise AssertionError("httpx.AsyncClient must not be called in simulation mode")

    monkeypatch.setattr("app.services.notification_dispatcher.httpx.AsyncClient", _ExplodingClient)
    d = NotificationDispatcher()
    sim_q = await d._probe_notify_quota(force_refresh=True)
    assert sim_q["source"] == "simulation"

    # 2. Switch channel_order to notify_first -> tries notify first, fails over to primary_failover on 429
    monkeypatch.setattr(settings, "LINE_SIMULATION_MODE", False)
    push_calls = []

    class _Resp:
        def __init__(self, code, data=None, text="ok"):
            self.status_code = code
            self._data = data or {}
            self.text = text

        def json(self):
            return self._data

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            if url.endswith("/consumption"):
                return _Resp(200, {"totalUsage": 10})
            return _Resp(200, {"type": "limited", "value": 300})

        async def post(self, url, headers=None, json=None):
            tok = (headers or {}).get("Authorization", "")
            push_calls.append({"tok": tok, "to": (json or {}).get("to")})
            if "tok_real_should_not_call_api" in tok:
                return _Resp(429, text="Monthly limit reached")
            return _Resp(200)

    monkeypatch.setattr("app.services.notification_dispatcher.httpx.AsyncClient", _FakeClient)
    monkeypatch.setattr("app.services.miniapp_inbox.httpx.AsyncClient", _FakeClient)

    updated = await d.update_settings(channel_order="notify_first")
    assert updated["channel_order"] == "notify_first"

    res = await d.dispatch(event_key="order_matched", title="Matched", body="PTT")
    assert res["pushed"] is True
    assert res["channel"] == "primary_failover"
    assert [c["to"] for c in push_calls] == ["U_NOTIFY_TARGET", "U_PRIMARY_ADMIN"]


@pytest.mark.asyncio
async def test_rejects_group_target_even_when_token_set(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "NOTIFICATION_SETTINGS_PATH", str(tmp_path / "notif_settings.json"))
    monkeypatch.setattr(settings, "MINIAPP_INBOX_STATE_PATH", str(tmp_path / "inbox.json"))
    monkeypatch.setattr(settings, "ALERTS_DB_PATH", str(tmp_path / "alerts.db"))
    monkeypatch.setattr(settings, "AUTOMATED_LINE_PUSH_ENABLED", True)
    monkeypatch.setattr(settings, "LINE_SIMULATION_MODE", True)
    monkeypatch.setattr(settings, "LINE_NOTIFY_TARGET_USER_ID", "C_GROUP_ID_NOT_ALLOWED")
    monkeypatch.setattr(settings, "LINE_ADMIN_USER_ID", "")

    d = NotificationDispatcher()
    res = await d.dispatch(event_key="order_matched", title="Match", body="PTT")
    assert res["pushed"] is False
    assert res["skip_reason"] == "missing_1to1_target"
    assert res["inbox_id"] is not None


@pytest.mark.asyncio
async def test_suggest_entry_ready_event_toggle_and_quota_saver(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "NOTIFICATION_SETTINGS_PATH", str(tmp_path / "notif_settings.json"))
    monkeypatch.setattr(settings, "MINIAPP_INBOX_STATE_PATH", str(tmp_path / "inbox.json"))
    monkeypatch.setattr(settings, "ALERTS_DB_PATH", str(tmp_path / "alerts.db"))
    monkeypatch.setattr(settings, "AUTOMATED_LINE_PUSH_ENABLED", True)
    monkeypatch.setattr(settings, "LINE_SIMULATION_MODE", False)
    monkeypatch.setattr(settings, "LINE_NOTIFY_CHANNEL_ACCESS_TOKEN", "tok_notify_live")
    monkeypatch.setattr(settings, "LINE_NOTIFY_TARGET_USER_ID", "U_NOTIFY_TARGET")
    monkeypatch.setattr(settings, "LINE_NOTIFY_FAILOVER_ENABLED", False)
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", "")
    monkeypatch.setattr(settings, "LINE_ADMIN_USER_ID", "")

    d = NotificationDispatcher()
    assert d.is_event_enabled("suggest_entry_ready") is True
    cat_entry = {e["key"]: e for e in d.get_catalog()}["suggest_entry_ready"]
    assert cat_entry["priority"] == "P1"
    assert cat_entry["action_tab"] == "trade"

    class _Resp:
        def __init__(self, code, data=None):
            self.status_code = code
            self._data = data or {}
            self.text = "ok"

        def json(self):
            return self._data

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            if url.endswith("/consumption"):
                return _Resp(200, {"totalUsage": 270})
            return _Resp(200, {"type": "limited", "value": 300})

        async def post(self, *a, **k):
            raise AssertionError("P1 suggest_entry_ready must be muted in Quota Saver >= 85%")

    monkeypatch.setattr("app.services.notification_dispatcher.httpx.AsyncClient", _FakeClient)
    await d.update_settings(channel_order="notify_first")
    await d.get_channels_quota_status(force_refresh=True)

    r_muted = await d.dispatch(
        event_key="suggest_entry_ready",
        title="Suggest Entry Ready",
        body="PTT",
        action_url="https://miniapp.line.me/test?tab=trade&open=suggest_entry",
    )
    assert r_muted["pushed"] is False
    assert r_muted["skip_reason"] == "quota_saver_mode"
    assert r_muted["inbox_id"] is not None

    await d.update_settings(events={"suggest_entry_ready": False})
    assert d.is_event_enabled("suggest_entry_ready") is False
    r_disabled = await d.dispatch(event_key="suggest_entry_ready", title="T", body="B")
    assert r_disabled["pushed"] is False
    assert r_disabled["skip_reason"] == "event_disabled"


@pytest.mark.asyncio
async def test_automated_line_push_default_false_skips_line_and_mirrors_trade_pwa(tmp_path, monkeypatch):
    from app.alerts.store import alerts_store

    monkeypatch.setattr(settings, "NOTIFICATION_SETTINGS_PATH", str(tmp_path / "notif_settings.json"))
    monkeypatch.setattr(settings, "MINIAPP_INBOX_STATE_PATH", str(tmp_path / "inbox.json"))
    monkeypatch.setattr(settings, "ALERTS_DB_PATH", str(tmp_path / "alerts.db"))
    monkeypatch.setattr(settings, "AUTOMATED_LINE_PUSH_ENABLED", False)
    monkeypatch.setattr(settings, "LINE_SIMULATION_MODE", False)
    monkeypatch.setattr(settings, "LINE_NOTIFY_CHANNEL_ACCESS_TOKEN", "tok_notify_live")
    monkeypatch.setattr(settings, "LINE_NOTIFY_TARGET_USER_ID", "U_NOTIFY_TARGET")
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", "tok_primary_live")
    monkeypatch.setattr(settings, "LINE_ADMIN_USER_ID", "U_PRIMARY_ADMIN")
    monkeypatch.setattr("app.alerts.service._charter_list_room_recipient_uids", lambda room: ["U_PRIMARY_ADMIN"] if room == "trade" else [])

    class _ExplodingClient:
        def __init__(self, *a, **k):
            raise AssertionError("Automated LINE OA push must NOT be called when AUTOMATED_LINE_PUSH_ENABLED is False")

    monkeypatch.setattr("app.services.notification_dispatcher.httpx.AsyncClient", _ExplodingClient)
    d = NotificationDispatcher()
    res = await d.dispatch(
        event_key="order_matched",
        title="Order Matched: PTT",
        body="BUY PTT 1,000 @ 34.50",
        severity="success",
        action_url="https://miniapp.line.me/test?tab=orders",
    )
    assert res["pushed"] is False
    assert res["skip_reason"] == "automated_line_push_disabled"
    assert res["inbox_id"] is not None
    assert res["pwa_alert_id"] is not None

    inbox = await miniapp_inbox.list_items()
    assert inbox["total"] == 1
    trade_msgs = alerts_store.list_room_messages("trade")
    assert len(trade_msgs) == 1
    assert trade_msgs[0]["title"] == "Order Matched: PTT"
    assert trade_msgs[0]["severity"] == "info"
    assert trade_msgs[0]["room"] == "trade"
