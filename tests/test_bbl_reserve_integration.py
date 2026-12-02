"""Verify BBL Cash Reserve integration leaves 7-slot broker sizing untouched."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_bbl_reserve_absent_leaves_overview_unchanged(tmp_path, monkeypatch):
    from app.services.bbl_reserve_reader import read_bbl_reserve_account
    from app.services.broker_cdp import trading_facade

    monkeypatch.delenv("BBL_SNAPSHOT_PATH", raising=False)
    assert read_bbl_reserve_account() is None

    monkeypatch.setattr(trading_facade.settings, "STREAMING_ACCOUNT_NO_MARGIN", "1000001")
    monkeypatch.setattr(trading_facade.settings, "STREAMING_ACCOUNT_NO_CASH", "1000002")

    async def fake_scrape(broker: str):
        if broker == "kss":
            return {
                "account_no": "1000001",
                "account_type": "CREDIT_BALANCE",
                "cash_balance": 200000.0,
                "line_available": 400000.0,
                "excess_equity": 200000.0,
                "holdings": [],
            }
        return {
            "account_no": "8000001",
            "account_type": "CASH_BALANCE",
            "cash_balance": 100000.0,
            "line_available": 100000.0,
            "holdings": [],
        }

    monkeypatch.setattr(trading_facade, "scrape_portfolio_from_cdp", fake_scrape)
    monkeypatch.setattr(trading_facade.krungsri_sbl_driver, "scrape_sbl_lots", AsyncMock(return_value=[]))
    monkeypatch.setattr(trading_facade, "get_active_kss_account", lambda: "1000001")
    monkeypatch.setattr(trading_facade, "get_active_kss_account_type", lambda: "CREDIT_BALANCE")
    monkeypatch.setattr(
        trading_facade.account_routing,
        "get_account_routing",
        lambda: {"short_broker": "kss", "short_account": "margin", "long_broker": "lib", "long_account": "cash"},
    )

    overview = await trading_facade.fetch_portfolio_overview(broker="all")
    assert overview["summary"]["bbl_cash_reserve"] is None
    assert overview["summary"]["total_net_equity"] == 300000.0
    assert overview["summary"]["total_fund_value"] == 300000.0
    assert all(a.get("key") != "bbl_cash" for a in overview["accounts"])


@pytest.mark.asyncio
async def test_bbl_reserve_snapshot_displays_total_fund_without_altering_7slot_sizing(tmp_path, monkeypatch):
    from app.services import suggest_entry_service as se_mod
    from app.services.broker_cdp import trading_facade
    from app.services.suggest_entry_service import SuggestEntryService

    snap_file = tmp_path / "bbl_cash_snapshot.json"
    snap_file.write_text(
        json.dumps(
            {
                "account_key": "bbl_cash",
                "bank": "BBL",
                "label": "Bangkok Bank · Cash Reserve",
                "account_no_masked": "123-4-56789-0",
                "balance_thb": 71246.46,
                "as_of": "2026-11-22T20:00:00+07:00",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BBL_SNAPSHOT_PATH", str(snap_file))

    monkeypatch.setattr(trading_facade.settings, "STREAMING_ACCOUNT_NO_MARGIN", "1000001")
    monkeypatch.setattr(trading_facade.settings, "STREAMING_ACCOUNT_NO_CASH", "1000002")
    se_svc = SuggestEntryService(state_path=str(tmp_path / "se_state.json"))
    monkeypatch.setattr(se_mod, "suggest_entry_service", se_svc)
    monkeypatch.setattr(
        se_svc,
        "_build_ledger",
        lambda _cur: {
            "ledger_available": True,
            "quota": {"cap_unique_tickers": 7, "effective_long": 2, "effective_short": 0, "effective_total": 2, "model_long": 2, "model_short": 0},
            "pools": {"long_top8": [], "short_top8": []},
        },
    )

    async def fake_scrape(broker: str):
        if broker == "kss":
            return {
                "account_no": "1000001",
                "account_type": "CREDIT_BALANCE",
                "cash_balance": 350000.0,
                "line_available": 900000.0,
                "excess_equity": 350000.0,
                "holdings": [],
            }
        return {
            "account_no": "8000001",
            "account_type": "CASH_BALANCE",
            "cash_balance": 210000.0,
            "line_available": 210000.0,
            "holdings": [],
        }

    monkeypatch.setattr(trading_facade, "scrape_portfolio_from_cdp", fake_scrape)
    monkeypatch.setattr(trading_facade.krungsri_sbl_driver, "scrape_sbl_lots", AsyncMock(return_value=[]))
    monkeypatch.setattr(trading_facade, "get_active_kss_account", lambda: "1000001")
    monkeypatch.setattr(trading_facade, "get_active_kss_account_type", lambda: "CREDIT_BALANCE")
    monkeypatch.setattr(
        trading_facade.account_routing,
        "get_account_routing",
        lambda: {"short_broker": "kss", "short_account": "margin", "long_broker": "lib", "long_account": "cash"},
    )

    overview = await trading_facade.fetch_portfolio_overview(broker="all")
    assert overview["summary"]["total_net_equity"] == 560000.0
    assert overview["summary"]["bbl_cash_reserve"] == 71246.46
    assert overview["summary"]["total_fund_value"] == 631246.46

    bbl_rows = [a for a in overview["accounts"] if a.get("key") == "bbl_cash"]
    assert len(bbl_rows) == 1
    assert bbl_rows[0]["selected_in_routing"] is False
    assert bbl_rows[0]["routing_roles"] == ["LIQUIDITY_RESERVE"]
    assert bbl_rows[0]["cash_balance"] == 71246.46
    assert "bbl" not in bbl_rows[0]["label"].lower()
    assert "bangkok bank" not in bbl_rows[0]["label"].lower()

    # 7-slot budget continues dividing ONLY 560,000 (90% broker equity), NOT 631,246.46
    hub = se_svc.get_hub_summary()
    assert hub["suggest_entry"]["budget_per_slot_thb"] == 80000.0
    assert hub["suggest_entry"]["sizing_reference"]["net_equity_thb"] == 560000.0
