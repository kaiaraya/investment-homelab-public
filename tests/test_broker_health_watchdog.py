"""Tests for Cards 1, 2, 3:
- Card 1 (P8n3wq4o): Portfolio partial/offline Information Unavailable & anti-BBL-leak
- Card 2 (jBrntwXp): 2-layer CDP liveness probe (DOM modal / JWT / read-only API / fail-safe / piggyback / stop-on-expired)
- Card 3 (uSuZUdzl): BrokerHealthWatchdogService (09:30-17:15 SET trading days, transition/stale alerts, batching, zero-spam, P0 toggle)
"""

from __future__ import annotations

import base64
from datetime import datetime
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from app.services.broker_cdp import session_probe
from app.services.broker_cdp.session_probe import cdp_session_status as real_cdp_session_status
from app.services.broker_health_watchdog import BrokerHealthWatchdogService
from app.services.notification_dispatcher import EVENT_CATALOG


_BKK = ZoneInfo("Asia/Bangkok")


def _make_jwt(exp: int) -> str:
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "HS256"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp, "sub": "tester"}).encode()).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


class _FakePage:
    def __init__(self, url: str, dom_payload: dict, api_payload: dict | None = None):
        self.url = url
        self._dom_payload = dom_payload
        self._api_payload = api_payload
        self.api_calls = 0

    async def evaluate(self, script: str, arg=None):
        if "modalSelectors" in script:
            return dict(self._dom_payload)
        self.api_calls += 1
        return dict(self._api_payload or {"ok": True, "http_status": 200, "error_code": 0})


def _patch_cdp_connect(page: _FakePage):
    pw = MagicMock()
    pw.stop = AsyncMock()
    ctx = MagicMock()
    return (
        patch("app.services.broker_cdp.session_probe.is_cdp_available", return_value=True),
        patch("app.services.broker_cdp.session_probe.connect_cdp", AsyncMock(return_value=(pw, MagicMock(), ctx))),
        patch("app.services.broker_cdp.session_probe.resolve_target_tab", AsyncMock(return_value=page)),
    )


# ─────────────────────────────────────────────────────────────────────────────
# Card 2: 2-Layer Human-Like Liveness Probe
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_liveness_detects_kss_duplicate_login_modal_passively():
    session_probe.invalidate_liveness_cache()
    page = _FakePage(
        "https://wma1.settrade.com/realtime/streaming7/StreamingPage",
        dom_payload={
            "ok": True,
            "matched_phrase": "logged in from another",
            "modal_excerpt": "You have logged in from another device. Please login again.",
            "has_login_form": False,
            "api_token": None,
            "kss_account_no": "9000001",
        },
    )
    p1, p2, p3 = _patch_cdp_connect(page)
    with p1, p2, p3:
        res = await real_cdp_session_status("kss", purpose="streaming", active_check=True)
    assert res["state"] == "SESSION_EXPIRED"
    assert res["verified_by"] == "passive_dom"
    assert res["drop_reason"]
    assert page.api_calls == 0  # Layer 1 caught it with 0 extra network requests


@pytest.mark.asyncio
async def test_liveness_detects_lib_expired_jwt_passively():
    session_probe.invalidate_liveness_cache()
    expired_jwt = _make_jwt(int(time.time()) - 120)
    page = _FakePage(
        "https://webtrade.liberator.co.th/Portfolio",
        dom_payload={
            "ok": True,
            "matched_phrase": None,
            "modal_excerpt": "",
            "has_login_form": False,
            "api_token": expired_jwt,
            "kss_account_no": None,
        },
    )
    p1, p2, p3 = _patch_cdp_connect(page)
    with p1, p2, p3:
        res = await real_cdp_session_status("lib", purpose="portfolio", active_check=True)
    assert res["state"] == "SESSION_EXPIRED"
    assert res["verified_by"] == "passive_jwt"
    assert page.api_calls == 0


@pytest.mark.asyncio
async def test_liveness_layer2_api_401_marks_expired_and_stops_polling():
    session_probe.invalidate_liveness_cache()
    valid_jwt = _make_jwt(int(time.time()) + 3600)
    page = _FakePage(
        "https://webtrade.liberator.co.th/Portfolio",
        dom_payload={
            "ok": True,
            "matched_phrase": None,
            "modal_excerpt": "",
            "has_login_form": False,
            "api_token": valid_jwt,
            "kss_account_no": None,
        },
        api_payload={"ok": True, "http_status": 401, "error_code": None, "message": "Unauthorized"},
    )
    p1, p2, p3 = _patch_cdp_connect(page)
    with p1, p2, p3:
        res1 = await real_cdp_session_status("lib", purpose="portfolio", active_check=True)
        res2 = await real_cdp_session_status("lib", purpose="portfolio", active_check=True)

    assert res1["state"] == "SESSION_EXPIRED"
    assert res1["verified_by"] == "live_api"
    assert res2["state"] == "SESSION_EXPIRED"
    assert res2["verified_by"] == "cached_expired"
    assert page.api_calls == 1  # Stop-on-expired: no repeated 401 bursts


@pytest.mark.asyncio
async def test_liveness_layer2_failsafe_keeps_authenticated_on_5xx_or_timeout():
    session_probe.invalidate_liveness_cache()
    page = _FakePage(
        "https://wma1.settrade.com/realtime/streaming7/StreamingPage",
        dom_payload={
            "ok": True,
            "matched_phrase": None,
            "modal_excerpt": "",
            "has_login_form": False,
            "api_token": None,
            "kss_account_no": "9000001",
        },
        api_payload={"ok": True, "http_status": 503, "error_code": None, "message": "Service Unavailable"},
    )
    p1, p2, p3 = _patch_cdp_connect(page)
    with p1, p2, p3:
        res = await real_cdp_session_status("kss", purpose="streaming", active_check=True)

    assert res["state"] == "AUTHENTICATED"
    assert res["verified_by"] == "passive_dom_failsafe"


@pytest.mark.asyncio
async def test_liveness_piggyback_skips_redundant_api_ping():
    session_probe.invalidate_liveness_cache()
    session_probe.record_liveness_activity("kss", source="portfolio_scrape")
    page = _FakePage(
        "https://wma1.settrade.com/realtime/streaming7/StreamingPage",
        dom_payload={
            "ok": True,
            "matched_phrase": None,
            "modal_excerpt": "",
            "has_login_form": False,
            "api_token": None,
            "kss_account_no": "9000001",
        },
        api_payload={"ok": True, "http_status": 401},
    )
    p1, p2, p3 = _patch_cdp_connect(page)
    with p1, p2, p3:
        res = await real_cdp_session_status("kss", purpose="streaming", active_check=True)

    assert res["state"] == "AUTHENTICATED"
    assert res["verified_by"] == "piggyback"
    assert page.api_calls == 0


# ─────────────────────────────────────────────────────────────────────────────
# Card 3: BrokerHealthWatchdogService & Notification Event Catalog
# ─────────────────────────────────────────────────────────────────────────────


def test_broker_session_drop_event_registered_as_p0():
    by_key = {item["key"]: item for item in EVENT_CATALOG}
    assert "broker_session_drop" in by_key
    ev = by_key["broker_session_drop"]
    assert ev["priority"] == "P0"
    assert ev["default_enabled"] is True
    assert ev["action_tab"] == "brokers"


@pytest.mark.asyncio
async def test_watchdog_window_enforces_trading_days_and_hours(tmp_path):
    svc = BrokerHealthWatchdogService(state_path=str(tmp_path / "wd.json"))

    # Saturday 10:30 -> skipped
    sat = datetime(2026, 11, 21, 10, 30, tzinfo=_BKK)
    assert await svc.tick_once(now=sat) is None

    # Trading day Tuesday 09:15 (before 09:30) -> skipped
    early = datetime(2026, 11, 24, 9, 15, tzinfo=_BKK)
    assert await svc.tick_once(now=early) is None

    # Trading day Tuesday 17:30 (after 17:15) -> skipped
    late = datetime(2026, 11, 24, 17, 30, tzinfo=_BKK)
    assert await svc.tick_once(now=late) is None


@pytest.mark.asyncio
async def test_watchdog_alerts_once_on_drop_batches_and_resets_on_recovery(tmp_path):
    svc = BrokerHealthWatchdogService(state_path=str(tmp_path / "wd.json"))
    t1 = datetime(2026, 11, 24, 10, 15, tzinfo=_BKK)
    t2 = datetime(2026, 11, 24, 10, 20, tzinfo=_BKK)
    t3 = datetime(2026, 11, 24, 10, 25, tzinfo=_BKK)
    t4 = datetime(2026, 11, 24, 10, 30, tzinfo=_BKK)
    t5 = datetime(2026, 11, 24, 10, 35, tzinfo=_BKK)

    dispatch_mock = AsyncMock(return_value={"pushed": True, "channel": "primary_failover"})

    with (
        patch("app.services.broker_health_watchdog.notification_dispatcher.dispatch", dispatch_mock),
        patch("app.services.broker_health_watchdog.kill_switch_service.is_active", return_value=False),
    ):
        # Tick 1: Both online -> no alert
        with patch.object(
            svc,
            "_probe_brokers_readonly",
            AsyncMock(
                return_value={
                    "kss": {"available": True, "state": "AUTHENTICATED", "drop_reason": None},
                    "lib": {"available": True, "state": "AUTHENTICATED", "drop_reason": None},
                }
            ),
        ):
            r1 = await svc.tick_once(now=t1)
        assert r1["status"] == "all_healthy"
        assert dispatch_mock.call_count == 0

        # Tick 2: Both drop in same tick -> 1 combined LINE OA alert
        with patch.object(
            svc,
            "_probe_brokers_readonly",
            AsyncMock(
                return_value={
                    "kss": {"available": False, "state": "SESSION_EXPIRED", "drop_reason": "KSS โดนเตะจากมือถือ"},
                    "lib": {"available": False, "state": "SESSION_EXPIRED", "drop_reason": "LIB HTTP 401"},
                }
            ),
        ):
            r2 = await svc.tick_once(now=t2)
        assert r2["status"] == "alerted"
        assert r2["dropped"] == ["kss", "lib"]
        assert dispatch_mock.call_count == 1
        assert dispatch_mock.call_args.kwargs["event_key"] == "broker_session_drop"
        assert dispatch_mock.call_args.kwargs["action_tab"] == "brokers"

        # Tick 3: Still expired -> zero spam (no second alert)
        with patch.object(
            svc,
            "_probe_brokers_readonly",
            AsyncMock(
                return_value={
                    "kss": {"available": False, "state": "SESSION_EXPIRED", "drop_reason": "KSS โดนเตะจากมือถือ"},
                    "lib": {"available": False, "state": "SESSION_EXPIRED", "drop_reason": "LIB HTTP 401"},
                }
            ),
        ):
            r3 = await svc.tick_once(now=t3)
        assert r3["status"] == "no_new_drop"
        assert dispatch_mock.call_count == 1

        # Tick 4: KSS recovers to AUTHENTICATED -> resets KSS incident flag
        with patch.object(
            svc,
            "_probe_brokers_readonly",
            AsyncMock(
                return_value={
                    "kss": {"available": True, "state": "AUTHENTICATED", "drop_reason": None},
                    "lib": {"available": False, "state": "SESSION_EXPIRED", "drop_reason": "LIB HTTP 401"},
                }
            ),
        ):
            r4 = await svc.tick_once(now=t4)
        assert r4["notified"] is False
        assert dispatch_mock.call_count == 1

        # Tick 5: KSS drops again -> alerts for KSS only (LIB still suppressed)
        with patch.object(
            svc,
            "_probe_brokers_readonly",
            AsyncMock(
                return_value={
                    "kss": {"available": False, "state": "DAEMON_DOWN", "drop_reason": "Chrome closed"},
                    "lib": {"available": False, "state": "SESSION_EXPIRED", "drop_reason": "LIB HTTP 401"},
                }
            ),
        ):
            r5 = await svc.tick_once(now=t5)
        assert r5["status"] == "alerted"
        assert r5["dropped"] == ["kss"]
        assert dispatch_mock.call_count == 2


@pytest.mark.asyncio
async def test_watchdog_ignores_unstarted_daemon_down_but_alerts_stale_expired(tmp_path):
    svc = BrokerHealthWatchdogService(state_path=str(tmp_path / "wd.json"))
    t = datetime(2026, 11, 24, 10, 0, tzinfo=_BKK)
    dispatch_mock = AsyncMock(return_value={"pushed": True, "channel": "primary_failover"})

    with (
        patch("app.services.broker_health_watchdog.notification_dispatcher.dispatch", dispatch_mock),
        patch("app.services.broker_health_watchdog.kill_switch_service.is_active", return_value=False),
    ):
        # Never logged in yet (DAEMON_DOWN) -> do not double-alert on top of 09:30 reminder
        with patch.object(
            svc,
            "_probe_brokers_readonly",
            AsyncMock(
                return_value={
                    "kss": {"available": False, "state": "DAEMON_DOWN", "drop_reason": "not running"},
                    "lib": {"available": False, "state": "DAEMON_DOWN", "drop_reason": "not running"},
                }
            ),
        ):
            r1 = await svc.tick_once(now=t)
        assert r1["notified"] is False
        assert dispatch_mock.call_count == 0

        # Daemon running in SESSION_EXPIRED -> alerts immediately
        with patch.object(
            svc,
            "_probe_brokers_readonly",
            AsyncMock(
                return_value={
                    "kss": {"available": False, "state": "SESSION_EXPIRED", "drop_reason": "Expired overnight"},
                    "lib": {"available": False, "state": "DAEMON_DOWN", "drop_reason": "not running"},
                }
            ),
        ):
            r2 = await svc.tick_once(now=t)
        assert r2["status"] == "alerted"
        assert r2["dropped"] == ["kss"]
        assert dispatch_mock.call_count == 1


# ─────────────────────────────────────────────────────────────────────────────
# Card 1: Portfolio Overview Partial/Offline & Zero BBL Reserve Leak
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_portfolio_overview_marks_unavailable_without_bbl_leak():
    from app.services.broker_cdp import trading_facade

    bbl_reserve = {
        "key": "bbl_cash",
        "broker": "bbl",
        "label": "BBL · Cash Reserve",
        "available": True,
        "selected_in_routing": False,
        "routing_roles": ["RESERVE"],
        "account_no": "BBL-RESERVE",
        "account_type": "BANK_SAVINGS",
        "cash_balance": 2153.73,
        "line_available": None,
        "net_equity": 2153.73,
        "unrealized_pnl": None,
        "rows": [],
    }

    with (
        patch.object(trading_facade, "scrape_portfolio_from_cdp", AsyncMock(side_effect=RuntimeError("DAEMON_DOWN"))),
        patch("app.services.bbl_reserve_reader.read_bbl_reserve_account", return_value=bbl_reserve),
    ):
        res = await trading_facade.fetch_portfolio_overview("all")

    summary = res["summary"]
    assert summary["partial"] is True
    assert summary["aggregate_available"] is False
    assert summary["total_net_equity"] is None  # BBL 2,153.73 must NOT leak into total_net_equity
    assert summary["bbl_cash_reserve"] == 2153.73
    assert len(summary["offline_brokers"]) >= 2
    assert summary["unavailable_reason"]


@pytest.mark.asyncio
async def test_portfolio_overview_includes_in_transit_without_double_counting(tmp_path, monkeypatch):
    from app.services.broker_cdp import trading_facade
    from app.services.suggest_entry_service import SuggestEntryService

    trust_summary = tmp_path / "trust_fund_summary.json"
    trust_summary.write_text(
        json.dumps(
            {
                "in_transit_broker_cash": {
                    "kss_margin": 0.0,
                    "lib_cash": 200000.0,
                    "total": 200000.0,
                    "count": 1,
                    "items": [{"transfer_id": "XFR-TEST", "amount_thb": 200000.0}],
                },
                "reserved_broker_cash": {"kss_margin": 0.0, "lib_cash": 0.0, "total": 0.0},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("TRUST_FUND_SUMMARY_PATH", str(trust_summary))

    bbl_reserve = {
        "key": "bbl_cash",
        "broker": "bbl",
        "label": "Cash Reserve",
        "available": True,
        "selected_in_routing": False,
        "routing_roles": ["LIQUIDITY_RESERVE"],
        "account_no": "043-7-xxx473",
        "account_type": "BANK_SAVINGS",
        "cash_balance": 2153.73,
        "line_available": None,
        "net_equity": 2153.73,
        "unrealized_pnl": 0.0,
        "rows": [],
    }

    async def _fake_scrape(b: str):
        if b == "kss":
            return {
                "broker": "KRUNGSRI",
                "account_no": "9000001",
                "account_type": "CREDIT_BALANCE",
                "cash_balance": 212727.02,
                "line_available": 104942.04,
                "total_equity": 212727.02,
                "holdings": [],
            }
        return {
            "broker": "LIBERATOR",
            "account_no": "8000001",
            "account_type": "CASH_BALANCE",
            "cash_balance": 326643.49,
            "effective_cash": 326643.49,
            "line_available": 200419.49,
            "total_equity": 326643.49,
            "holdings": [],
        }

    recorded_snaps = []

    def _capture_snap(**kwargs):
        recorded_snaps.append(kwargs)

    with (
        patch.object(trading_facade, "scrape_portfolio_from_cdp", AsyncMock(side_effect=_fake_scrape)),
        patch("app.services.bbl_reserve_reader.read_bbl_reserve_account", return_value=bbl_reserve),
        patch("app.services.suggest_entry_service.suggest_entry_service.record_portfolio_equity_snapshot", side_effect=_capture_snap),
        patch.object(trading_facade, "_selected_accounts_from_routing", return_value=(["kss_margin", "lib_cash"], {"kss_margin": ["SHORT"], "lib_cash": ["LONG"]})),
    ):
        res = await trading_facade.fetch_portfolio_overview("all")

    summary = res["summary"]
    assert summary["broker_net_equity"] == pytest.approx(539370.51)
    assert summary["in_transit_broker_thb"] == pytest.approx(200000.0)
    assert summary["total_net_equity"] == pytest.approx(739370.51)
    assert summary["total_fund_value"] == pytest.approx(741524.24)

    # Verify suggest_entry_service adds in_transit ONCE (never double-counted!)
    se = SuggestEntryService(
        state_path=str(tmp_path / "se_state.json"),
        trust_summary_path=str(trust_summary),
    )
    se.record_portfolio_equity_snapshot(
        total_net_equity=summary["broker_net_equity"],
        partial=False,
        accounts=res["accounts"],
    )
    budget, mode, rec, _snap, cap = se._resolve_effective_budget(
        {"budget_mode": "recommended", "budget_per_slot_thb": 70000.0},
        ledger={"quota": {"cap_unique_tickers": 7}},
    )
    assert cap == 7
    assert rec == 106000  # round((539370.51 + 200000) / 7, -3) = 106,000 (NOT 134,000 double-counted!)
    assert budget == 106000.0

    # Single-broker fetch (e.g. LONG-only lib_cash) must NEVER overwrite full 2-broker total_net_equity
    se.record_portfolio_equity_snapshot(
        total_net_equity=326643.49,
        partial=False,
        accounts=[a for a in res["accounts"] if a.get("key") == "lib_cash"],
    )
    budget2, _m2, rec2, snap2, _c2 = se._resolve_effective_budget(
        {"budget_mode": "recommended", "budget_per_slot_thb": 70000.0},
        ledger={"quota": {"cap_unique_tickers": 7}},
    )
    assert snap2["total_net_equity"] == pytest.approx(539370.51)
    assert rec2 == 106000
    assert budget2 == 106000.0



# ─────────────────────────────────────────────────────────────────────────────
# Card zdR0IjGa: Mobile Duplicate-Login Kickout Detection, [CACHED] & Reminder
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_kss_error_modal_escalates_passive_probe_to_live_api_401():
    """When Streaming7 pops a generic 'Something went wrong' modal, even passive check verifies DGW API."""
    session_probe.invalidate_liveness_cache()
    page = _FakePage(
        "https://wme1.settrade.com/realtime/streaming7/StreamingPage.jsp",
        dom_payload={
            "ok": True,
            "matched_phrase": None,
            "modal_excerpt": "",
            "has_error_modal": True,
            "has_login_form": False,
            "api_token": None,
            "kss_account_no": "9000001",
        },
        api_payload={"ok": True, "http_status": 401, "error_code": None, "message": "Unauthorized", "auth_invalid": True},
    )
    p1, p2, p3 = _patch_cdp_connect(page)
    with p1, p2, p3:
        res = await real_cdp_session_status("kss", purpose="streaming", active_check=False)

    assert res["state"] == "SESSION_EXPIRED"
    assert res["verified_by"] == "live_api"
    assert page.api_calls == 1


def test_dom_only_piggyback_cannot_resurrect_expired_session():
    """Once marked SESSION_EXPIRED, background piggyback scrapes cannot clear the expired marker."""
    session_probe.invalidate_liveness_cache()
    session_probe.mark_session_expired("kss", "Kicked by mobile")

    session_probe.record_liveness_activity("kss", source="portfolio_scrape", api_verified=True)
    snap1 = session_probe.get_liveness_cache_snapshot("kss")
    assert snap1["expired"] is True

    session_probe.record_liveness_activity("kss", source="live_api", api_verified=False)
    snap2 = session_probe.get_liveness_cache_snapshot("kss")
    assert snap2["expired"] is True

    session_probe.record_liveness_activity("kss", source="sso_heal", api_verified=True)
    snap3 = session_probe.get_liveness_cache_snapshot("kss")
    assert snap3["expired"] is False


@pytest.mark.asyncio
async def test_liberator_profile_err_marks_session_expired_without_dom_fallback():
    """Liberator HTTP 200 with non-zero errorCode (PROFILE_ERR_1001) fails closed instead of reading stale DOM."""
    from app.services.broker_cdp import sync_service

    session_probe.invalidate_liveness_cache()

    class _RevokedLibPage:
        def __init__(self):
            self.dom_fallback_called = False

        async def evaluate(self, script: str, arg=None):
            if "/va/profile" in script:
                return {"ok": False, "error": "PROFILE_ERR_1001"}
            self.dom_fallback_called = True
            return {"account_type": "CASH_BALANCE", "cash_balance": 999999.0, "holdings": []}

    page = _RevokedLibPage()
    with pytest.raises(sync_service.SessionExpiredError) as exc_info:
        await sync_service._scrape_liberator(page)

    assert "PROFILE_ERR_1001" in str(exc_info.value)
    assert page.dom_fallback_called is False
    assert session_probe.get_liveness_cache_snapshot("lib")["expired"] is True


@pytest.mark.asyncio
async def test_watchdog_sends_single_30min_reminder_and_resets_on_recovery(tmp_path):
    """Watchdog alerts once at drop, stays quiet at +15m, sends 1 reminder at +31m, then resets on recovery."""
    holidays_file = tmp_path / "holidays.json"
    holidays_file.write_text(json.dumps({"2026": []}), encoding="utf-8")
    state_file = tmp_path / "watchdog_state.json"

    wd = BrokerHealthWatchdogService(
        state_path=str(state_file),
        holidays_path=str(holidays_file),
        reminder_sec=1800,
    )

    probe_state = {"kss": "AUTHENTICATED", "lib": "AUTHENTICATED"}

    async def _fake_probe(broker: str, purpose: str = "streaming", active_check: bool = False):
        st = probe_state[broker]
        return {
            "state": st,
            "drop_reason": None if st == "AUTHENTICATED" else f"{broker.upper()} kicked by mobile",
            "verified_by": "live_api",
        }

    dispatched = []

    async def _fake_dispatch(**kwargs):
        dispatched.append(kwargs)
        return {"pushed": True, "channel": "notify", "skipped_reason": None}

    with (
        patch.object(session_probe, "cdp_session_status", side_effect=_fake_probe),
        patch("app.services.broker_health_watchdog.notification_dispatcher.dispatch", side_effect=_fake_dispatch),
        patch("app.services.broker_health_watchdog.kill_switch_service.is_active", return_value=False),
    ):
        # 13:00 — healthy baseline
        await wd.check_now(now=datetime(2026, 11, 25, 13, 0, tzinfo=_BKK))
        assert len(dispatched) == 0

        # 13:05 — KSS kicked out -> immediate alert #1
        probe_state["kss"] = "SESSION_EXPIRED"
        r_drop = await wd.check_now(now=datetime(2026, 11, 25, 13, 5, tzinfo=_BKK))
        assert r_drop["notified"] is True
        assert r_drop["reminder"] is False
        assert len(dispatched) == 1
        assert "🚨" in dispatched[0]["title"]

        # 13:20 (+15m) — still dropped, before 30m -> silent
        r_mid = await wd.check_now(now=datetime(2026, 11, 25, 13, 20, tzinfo=_BKK))
        assert r_mid["notified"] is False
        assert len(dispatched) == 1

        # 13:36 (+31m) — 1 single follow-up reminder
        r_rem = await wd.check_now(now=datetime(2026, 11, 25, 13, 36, tzinfo=_BKK))
        assert r_rem["notified"] is True
        assert r_rem["reminder"] is True
        assert r_rem["status"] == "reminded"
        assert len(dispatched) == 2
        assert "⏰ เตือนซ้ำ" in dispatched[1]["title"]

        # 13:45 (+40m) — no second reminder spam
        r_after = await wd.check_now(now=datetime(2026, 11, 25, 13, 45, tzinfo=_BKK))
        assert r_after["notified"] is False
        assert len(dispatched) == 2

        # 13:50 — KSS reconnected -> flags reset cleanly
        probe_state["kss"] = "AUTHENTICATED"
        r_rec = await wd.check_now(now=datetime(2026, 11, 25, 13, 50, tzinfo=_BKK))
        assert r_rec["status"] == "all_healthy"
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        assert saved["brokers"]["kss"]["alerted_for_current_drop"] is False
        assert saved["brokers"]["kss"]["reminder_sent_for_current_drop"] is False
        assert saved["brokers"]["kss"]["dropped_since_at"] is None


@pytest.mark.asyncio
async def test_intraday_session_expired_serves_cached_portfolio_and_orders_without_losing_equity(tmp_path, monkeypatch):
    """During live market hours, a kicked-out broker serves pre-drop [CACHED] data with session_expired=True."""
    from app.services.broker_cdp import sync_service, trading_facade
    from app.services.set_calendar import now_bkk

    today_cached_iso = f"{now_bkk().strftime('%Y-%m-%d')}T13:20:00+07:00"
    session_probe.invalidate_liveness_cache()
    monkeypatch.setattr(trading_facade, "_OFF_HOURS_CACHE_DIR", tmp_path)
    monkeypatch.setattr(trading_facade, "_is_off_hours_cache_eligible", lambda: False)
    monkeypatch.setattr(trading_facade.settings, "STREAMING_ACCOUNT_NO_MARGIN", "9000001")

    (tmp_path / "last_live_portfolio_cache.json").write_text(
        json.dumps(
            {
                "accounts": {
                    "9000001": {
                        "broker": "KRUNGSRI",
                        "broker_slug": "kss",
                        "account_no": "9000001",
                        "account_type": "CREDIT_BALANCE",
                        "cash_balance": 464987.02,
                        "line_available": 122014.04,
                        "total_equity": 520000.00,
                        "holdings": [],
                        "cached_as_of": today_cached_iso,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "last_live_orders_cache.json").write_text(
        json.dumps(
            {
                "entries": {
                    "kss:9000001": {
                        "broker": "KRUNGSRI",
                        "account_no": "9000001",
                        "cached_as_of": today_cached_iso,
                        "orders": [
                            {
                                "broker_order_no": "998877",
                                "symbol": "KBANK",
                                "side": "Short",
                                "volume": 1000,
                                "matched_volume": 0,
                                "balance": 1000,
                                "price": 150.0,
                                "status": "Queuing(O)",
                                "time": "13:15:00",
                            }
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    async def _fake_port_scrape(broker: str, target_account=None):
        if broker == "kss":
            raise sync_service.SessionExpiredError("kss", "KSS kicked by mobile (HTTP 401)")
        return {
            "_from_live_cdp": True,
            "broker": "LIBERATOR",
            "account_no": "8000001",
            "account_type": "CASH_BALANCE",
            "cash_balance": 300000.00,
            "effective_cash": 300000.00,
            "line_available": 300000.00,
            "total_equity": 300000.00,
            "holdings": [],
        }

    async def _fake_ord_scrape(broker: str, target_account=None):
        if broker == "kss":
            raise sync_service.SessionExpiredError("kss", "KSS kicked by mobile (HTTP 401)")
        return {"broker": "LIBERATOR", "account_no": "8000001", "orders": []}

    with (
        patch.object(trading_facade, "scrape_portfolio_from_cdp", AsyncMock(side_effect=_fake_port_scrape)),
        patch.object(trading_facade, "scrape_orders_from_cdp", AsyncMock(side_effect=_fake_ord_scrape)),
        patch.object(trading_facade.krungsri_sbl_driver, "scrape_sbl_lots", AsyncMock(return_value=[])),
        patch("app.services.bbl_reserve_reader.read_bbl_reserve_account", return_value=None),
        patch.object(
            trading_facade,
            "_selected_accounts_from_routing",
            return_value=(["kss_margin", "lib_cash"], {"kss_margin": ["SHORT"], "lib_cash": ["LONG"]}),
        ),
    ):
        port_res = await trading_facade.fetch_portfolio_overview("all")
        ord_res = await trading_facade.fetch_orders_overview("all")

    assert port_res["summary"]["aggregate_available"] is True
    assert port_res["summary"]["broker_net_equity"] == pytest.approx(764987.02)
    assert port_res["summary"]["session_expired"] is True
    assert port_res["summary"]["off_hours_cached"] is False
    assert port_res["brokers"]["kss"]["session_expired"] is True
    assert port_res["brokers"]["kss"]["stale_cached"] is True

    assert ord_res["session_expired"] is True
    assert ord_res["off_hours_cached"] is False
    assert len(ord_res["orders"]) == 1
    kss_ord = ord_res["orders"][0]
    assert kss_ord["symbol"] == "KBANK"
    assert kss_ord["kind"] == "open"  # NOT rewritten to expired/EXPIRED_EOD during market hours
    assert kss_ord["cancellable"] is False
    assert kss_ord["nego_match_allowed"] is False
    assert kss_ord["session_expired"] is True


@pytest.mark.asyncio
async def test_order_executor_blocks_live_amend_and_cancel_when_session_expired():
    """Live order cancel/amend immediately refuses with E_SESSION_EXPIRED when broker is kicked."""
    from app.services.broker_cdp import order_executor

    session_probe.invalidate_liveness_cache()
    session_probe.mark_session_expired("kss", "KSS kicked by mobile")
    session_probe.mark_session_expired("lib", "LIB kicked by mobile")

    res_kss = await order_executor.execute_streaming_cancel_js("12345", pin="654321")
    assert res_kss["success"] is False
    assert res_kss["error_code"] == "E_SESSION_EXPIRED"

    res_lib = await order_executor.execute_liberator_change_js("67890", 10.5, 100, pin="654321")
    assert res_lib["success"] is False
    assert res_lib["error_code"] == "E_SESSION_EXPIRED"


@pytest.mark.asyncio
async def test_watchdog_skips_duplicate_daemon_down_alert_during_lib_403_cooldown(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import app.services.broker_health_watchdog as mod

    bkk = ZoneInfo("Asia/Bangkok")
    monkeypatch.setattr(mod, "is_trading_day", lambda *_a, **_kw: True)
    monkeypatch.setattr(mod.kill_switch_service, "is_active", lambda: False)

    state_file = tmp_path / "wd_state.json"
    svc = mod.BrokerHealthWatchdogService(state_path=str(state_file))

    calls = {"idx": 0}

    async def fake_probe(broker, purpose=None, active_check=False):
        if broker == "kss":
            return {"state": "AUTHENTICATED", "daemon_up": True, "verified_by": "piggyback"}
        calls["idx"] += 1
        if calls["idx"] == 1:
            return {"state": "AUTHENTICATED", "daemon_up": True, "verified_by": "piggyback"}
        return {
            "state": "DAEMON_DOWN",
            "daemon_up": False,
            "waf_cooldown": {"active": True, "remaining_seconds": 195},
            "reason": "Liberator อยู่ในช่วงพักทราฟฟิกแก้ HTTP 403",
        }

    dispatched = []

    async def fake_dispatch(**kw):
        dispatched.append(kw)
        return {"pushed": True, "channel": "notify"}

    monkeypatch.setattr(mod.session_probe, "cdp_session_status", fake_probe)
    monkeypatch.setattr(mod.notification_dispatcher, "dispatch", fake_dispatch)

    r1 = await svc.check_now(now=datetime(2026, 11, 26, 10, 5, tzinfo=bkk))
    assert r1["status"] == "all_healthy"
    r2 = await svc.check_now(now=datetime(2026, 11, 26, 10, 10, tzinfo=bkk))
    assert r2["notified"] is False
    assert dispatched == []

    session_probe.invalidate_liveness_cache()
