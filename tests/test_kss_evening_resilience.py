"""Tests for KSS Settrade Streaming evening modal auto-dismiss, non-blocking clicks, and off-hours EOD cache fallback."""
from __future__ import annotations

import asyncio
from datetime import datetime
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from app.services.broker_cdp import sync_service, trading_facade
from app.services.suggest_entry_service import _load_in_transit_broker_cash

BKK_TZ = ZoneInfo("Asia/Bangkok")


@pytest.mark.asyncio
async def test_dismiss_kss_blocking_modals_and_skip_evening_refresh(monkeypatch: Any) -> None:
    eval_calls: list[tuple[str, Any]] = []

    class _FakePage:
        async def evaluate(self, js: str, arg: Any = None) -> Any:
            eval_calls.append((js, arg))
            if js is sync_service._DISMISS_KSS_MODAL_JS:
                return 1
            return True

        async def wait_for_timeout(self, ms: int) -> None:
            return None

        async def query_selector(self, sel: str) -> Any:
            raise AssertionError("Must not call blocking Playwright query_selector/el.click in _ensure_kss_portfolio_tab")

    page = _FakePage()
    dismissed = await sync_service.dismiss_kss_blocking_modals(page)
    assert dismissed == 1

    monkeypatch.setattr(
        sync_service,
        "ensure_kss_active_account",
        AsyncMock(return_value={"expected": "9000001", "active": "9000001", "switched": False, "error": None}),
    )

    # Off-hours (18:15 ICT): shouldRefresh arg passed to evaluate MUST be False
    monkeypatch.setattr(sync_service, "is_set_live_trading_window", lambda cur=None: False)
    eval_calls.clear()
    await sync_service._ensure_kss_portfolio_tab(page, target_account="9000001")
    tab_calls = [arg for js, arg in eval_calls if "shouldRefresh" in js]
    assert tab_calls == [False]

    # Intraday (10:30 ICT): shouldRefresh arg MUST be True
    monkeypatch.setattr(sync_service, "is_set_live_trading_window", lambda cur=None: True)
    eval_calls.clear()
    await sync_service._ensure_kss_portfolio_tab(page, target_account="9000001")
    tab_calls_live = [arg for js, arg in eval_calls if "shouldRefresh" in js]
    assert tab_calls_live == [True]


@pytest.mark.asyncio
async def test_off_hours_portfolio_and_orders_fallback_vs_intraday_fail_closed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    cache_dir = tmp_path / "data"
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "last_live_portfolio_cache.json").write_text(
        json.dumps(
            {
                "accounts": {
                    "9000001": {
                        "broker": "KRUNGSRI",
                        "account_no": "9000001",
                        "account_type": "CREDIT_BALANCE",
                        "cash_balance": 464987.02,
                        "line_available": 116926.04,
                        "excess_equity": 58463.02,
                        "margin_required": 157884.0,
                        "total_equity": 216347.02,
                        "holdings": [
                            {
                                "symbol": "DOHOME",
                                "position_type": "SHORT",
                                "volume": 27000,
                                "available_volume": 27000,
                                "avg_cost": 3.33,
                                "current_price": 3.32,
                                "market_value": 89640.0,
                                "unrealized_pnl": 388.5,
                            }
                        ],
                        "cached_as_of": "2026-11-24T17:05:00+07:00",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (cache_dir / "last_live_orders_cache.json").write_text(
        json.dumps(
            {
                "entries": {
                    "kss:9000001": {
                        "broker": "KRUNGSRI",
                        "account_no": "9000001",
                        "cached_as_of": "2026-11-24T17:05:00+07:00",
                        "orders": [
                            {
                                "broker_order_no": "11099999",
                                "symbol": "DOHOME",
                                "side": "SHORT",
                                "volume": 27000,
                                "matched_volume": 0,
                                "balance": 27000,
                                "price": 3.40,
                                "status": "Open",
                                "time": "16:20:00",
                            }
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    async def _failing_port(broker: str, target_account: Any = None) -> dict[str, Any]:
        if broker == "kss":
            raise asyncio.TimeoutError("Settrade modal blocked")
        return {
            "_from_live_cdp": True,
            "broker": "LIBERATOR",
            "account_no": "8000001",
            "account_type": "CASH_BALANCE",
            "cash_balance": 324661.09,
            "effective_cash": 197286.57,
            "line_available": 57566.57,
            "holdings": [
                {
                    "symbol": "BEC",
                    "position_type": "LONG",
                    "volume": 68600,
                    "available_volume": 68600,
                    "avg_cost": 1.81,
                    "current_price": 1.84,
                    "market_value": 126224.0,
                    "unrealized_pnl": 1982.4,
                }
            ],
        }

    async def _failing_orders(broker: str, target_account: Any = None) -> dict[str, Any]:
        if broker == "kss":
            raise RuntimeError("Information: Something went wrong. Please try again")
        return {"broker": "LIBERATOR", "account_no": "8000001", "orders": []}

    monkeypatch.setattr(trading_facade, "scrape_portfolio_from_cdp", _failing_port)
    monkeypatch.setattr(trading_facade, "scrape_orders_from_cdp", _failing_orders)
    monkeypatch.setattr(trading_facade.krungsri_sbl_driver, "scrape_sbl_lots", AsyncMock(return_value=[]))
    monkeypatch.setattr(trading_facade.settings, "STREAMING_ACCOUNT_NO_MARGIN", "9000001")
    monkeypatch.setattr(
        trading_facade.account_routing,
        "get_account_routing",
        lambda: {"short_broker": "kss", "short_account": "margin", "long_broker": "lib", "long_account": "cash"},
    )
    monkeypatch.setattr(trading_facade, "_OFF_HOURS_CACHE_DIR", cache_dir)

    # 1. Evening 18:15 ICT on Tuesday Nov 24 -> off-hours EOD cache activates cleanly!
    monkeypatch.setattr(
        trading_facade,
        "_OFF_HOURS_CLOCK_FN",
        lambda: datetime(2026, 11, 24, 18, 15, tzinfo=BKK_TZ),
    )
    ov_eve = await trading_facade.fetch_portfolio_overview("all")
    assert ov_eve["brokers"]["kss"]["available"] is True
    assert ov_eve["brokers"]["kss"]["stale_cached"] is True
    assert ov_eve["brokers"]["kss"]["cash_balance"] == 464987.02
    assert ov_eve["summary"]["partial"] is False
    assert ov_eve["summary"]["stale_cached"] is True
    assert ov_eve["summary"]["cached_as_of"] == "2026-11-24T17:05:00+07:00"
    assert len(ov_eve["brokers"]["kss"]["rows"]) == 1
    assert ov_eve["brokers"]["kss"]["rows"][0]["symbol"] == "DOHOME"

    ord_eve = await trading_facade.fetch_orders_overview("all")
    assert ord_eve["brokers"]["kss"]["available"] is True
    assert ord_eve["brokers"]["kss"]["stale_cached"] is True
    assert ord_eve["stale_cached"] is True
    assert len(ord_eve["orders"]) == 1
    assert ord_eve["orders"][0]["cancellable"] is False
    assert ord_eve["orders"][0]["kind"] == "expired"

    # 2. Intraday 11:00 ICT on Tuesday Nov 24 -> MUST FAIL-CLOSED (never serve stale cache during live trading!)
    monkeypatch.setattr(
        trading_facade,
        "_OFF_HOURS_CLOCK_FN",
        lambda: datetime(2026, 11, 24, 11, 0, tzinfo=BKK_TZ),
    )
    ov_live = await trading_facade.fetch_portfolio_overview("all")
    assert ov_live["brokers"]["kss"]["available"] is False
    assert ov_live["brokers"]["kss"]["line_available"] is None
    assert ov_live["summary"]["partial"] is True
    assert ov_live["summary"]["stale_cached"] is False

    ord_live = await trading_facade.fetch_orders_overview("all")
    assert ord_live["brokers"]["kss"]["available"] is False
    assert ord_live["stale_cached"] is False


def test_in_transit_unassigned_bbl_keeps_slot_sizing_total_without_inflating_broker_power(tmp_path: Path) -> None:
    summary_file = tmp_path / "trust_fund_summary.json"
    summary_file.write_text(
        json.dumps(
            {
                "in_transit_broker_cash": {
                    "kss_margin": 0.0,
                    "lib_cash": 0.0,
                    "unassigned_bbl": 200000.0,
                    "total": 200000.0,
                    "count": 1,
                    "items": [{"transfer_id": "XFR-cd419978d9", "amount_thb": 200000.0}],
                }
            }
        ),
        encoding="utf-8",
    )
    itc = _load_in_transit_broker_cash(summary_file)
    assert itc["kss_margin"] == 0.0
    assert itc["lib_cash"] == 0.0
    assert itc["total"] == 200000.0
    assert itc["count"] == 1
