"""Unit tests for Liberator CDP API-first portfolio/order scraping & T+0 Cash Balance net equity."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Dict, List

import pytest

from app.services.broker_cdp import sync_service, trading_facade


class _FakePage:
    def __init__(self, responses: List[Any]):
        self._responses = list(responses)
        self.calls: List[tuple] = []

    async def evaluate(self, script: str, *args: Any) -> Any:
        self.calls.append((script, args))
        if not self._responses:
            return {}
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


@pytest.mark.asyncio
async def test_scrape_liberator_api_first_returns_bec_and_avoids_t0_double_count() -> None:
    """When Liberator tab is on /Market, /va/portfolio returns BEC and T+0 Net Equity is exact."""
    page = _FakePage([
        {
            "ok": True,
            "api_account_no": "80000012",
            "account_type": "CASH BALANCE",
            "line_available": 100419.49,
            "cash_balance": 224661.09,
            "credit_limit": 500000.0,
            "stocks": [
                {
                    "symbol": "BEC",
                    "symbolDisplay": "BEC",
                    "avaiVol": 68600,
                    "actualVol": 68600,
                    "avg": 1.81,
                    "marketPrice": 1.83,
                    "marketVal": 125538.0,
                    "unrealizedPL": 1296.4,
                    "unrealizedPLPercent": 1.04345,
                }
            ],
            "orders": [
                {
                    "orderNo": "10193",
                    "side": "B",
                    "sideShow": "BUY",
                    "price": "1.81",
                    "volume": 68600,
                    "matched": 68600,
                    "balance": 0,
                    "cancelled": 0,
                    "status": "M",
                    "statusShow": "M",
                }
            ],
        }
    ])

    snap = await sync_service._scrape_liberator(page)

    assert snap["account_type"] == "CASH_BALANCE"
    assert snap["cash_balance"] == 224661.09
    assert snap["line_available"] == 100419.49
    assert snap["effective_cash"] == 100419.49
    assert snap["total_equity"] == 225957.49
    assert len(snap["holdings"]) == 1
    h = snap["holdings"][0]
    assert h["symbol"] == "BEC"
    assert h["volume"] == 68600
    assert h["available_volume"] == 68600
    assert h["avg_cost"] == 1.81
    assert h["current_price"] == 1.83
    assert h["market_value"] == 125538.0
    assert h["unrealized_pnl"] == 1296.4


@pytest.mark.asyncio
async def test_scrape_liberator_preserves_open_buy_reserved_in_effective_cash() -> None:
    """An unfilled BUY order reduces lineAvailable but must not reduce Net Equity."""
    page = _FakePage([
        {
            "ok": True,
            "api_account_no": "80000012",
            "account_type": "CASH BALANCE",
            "line_available": 50419.49,
            "cash_balance": 224661.09,
            "credit_limit": 500000.0,
            "stocks": [
                {
                    "symbol": "BEC",
                    "avaiVol": 68600,
                    "actualVol": 68600,
                    "avg": 1.81,
                    "marketPrice": 1.83,
                    "marketVal": 125538.0,
                    "unrealizedPL": 1296.4,
                    "unrealizedPLPercent": 1.04,
                }
            ],
            "orders": [
                {
                    "orderNo": "10200",
                    "side": "B",
                    "sideShow": "BUY",
                    "price": "5.00",
                    "volume": 10000,
                    "matched": 0,
                    "balance": 10000,
                    "cancelled": 0,
                    "status": "O",
                    "statusShow": "O",
                }
            ],
        }
    ])

    snap = await sync_service._scrape_liberator(page)

    assert snap["effective_cash"] == 100419.49
    assert snap["total_equity"] == 225957.49


@pytest.mark.asyncio
async def test_scrape_liberator_falls_back_to_dom_when_api_token_missing() -> None:
    page = _FakePage([
        {"ok": False, "error": "NO_API_TOKEN"},
        {
            "account_type": "CASH BALANCE",
            "line_available": 100000.0,
            "cash_balance": 100000.0,
            "credit_limit": 500000.0,
            "holdings": [
                {
                    "symbol": "PTT",
                    "available_volume": 1000,
                    "volume": 1000,
                    "avg_cost": 30.0,
                    "current_price": 31.0,
                    "market_value": 31000.0,
                    "unrealized_pnl": 1000.0,
                    "unrealized_pnl_pct": 3.33,
                }
            ],
        },
    ])

    snap = await sync_service._scrape_liberator(page)

    assert len(page.calls) == 2
    assert snap["holdings"][0]["symbol"] == "PTT"
    assert snap["effective_cash"] == 100000.0
    assert snap["total_equity"] == 131000.0


@pytest.mark.asyncio
async def test_scrape_orders_from_cdp_liberator_api_first(monkeypatch: pytest.MonkeyPatch) -> None:
    page = _FakePage([
        {
            "ok": True,
            "api_account_no": "80000012",
            "orders": [
                {
                    "orderNo": "10193",
                    "entryTime": "2026-11-23T03:15:52.000Z",
                    "symbol": "BEC",
                    "side": "B",
                    "sideShow": "BUY",
                    "price": "1.81",
                    "volume": 68600,
                    "matched": 68600,
                    "balance": 0,
                    "cancelled": 0,
                    "status": "M",
                    "statusShow": "M",
                }
            ],
        }
    ])

    @asynccontextmanager
    async def _fake_get_tab(cdp: str, target: str):
        yield page

    monkeypatch.setattr(sync_service, "get_tab", _fake_get_tab)

    res = await sync_service.scrape_orders_from_cdp("lib")
    assert res["broker"] == "LIBERATOR"
    assert len(res["orders"]) == 1
    row = res["orders"][0]
    assert row["broker_order_no"] == "10193"
    assert row["time"] == "10:15:52"
    assert row["symbol"] == "BEC"
    assert row["side"] == "BUY"
    assert row["matched_volume"] == 68600
    assert row["status"] == "Matched"


@pytest.mark.asyncio
async def test_fetch_portfolio_overview_uses_effective_cash_for_liberator_net_equity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_scrape(broker: str, target_account: Any = None) -> Dict[str, Any]:
        return {
            "broker": "LIBERATOR",
            "account_no": "8000001",
            "account_type": "CASH_BALANCE",
            "cash_balance": 224661.09,
            "line_available": 100419.49,
            "effective_cash": 100419.49,
            "total_equity": 225957.49,
            "_from_live_cdp": True,
            "holdings": [
                {
                    "symbol": "BEC",
                    "position_type": "LONG",
                    "volume": 68600,
                    "available_volume": 68600,
                    "avg_cost": 1.81,
                    "current_price": 1.83,
                    "market_value": 125538.0,
                    "unrealized_pnl": 1296.4,
                    "unrealized_pnl_pct": 1.04,
                }
            ],
        }

    monkeypatch.setattr(trading_facade, "scrape_portfolio_from_cdp", _fake_scrape)
    monkeypatch.setattr(trading_facade, "_selected_accounts_from_routing", lambda: (["lib_cash"], {"lib_cash": ["long"]}))

    res = await trading_facade.fetch_portfolio_overview(broker="lib")
    lib = res["brokers"]["lib"]
    assert lib["cash_balance"] == 224661.09
    assert lib["line_available"] == 100419.49
    assert lib["net_equity"] == 225957.49
    assert [r["symbol"] for r in lib["rows"]] == ["BEC"]
