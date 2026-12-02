"""Unit tests for Suggest Entry in-transit broker cash sizing shield (Card 7)."""
from __future__ import annotations

import json
from pathlib import Path

from app.services.suggest_entry_service import (
    SuggestEntryService,
    _build_account_power,
    _load_in_transit_broker_cash,
)


def test_in_transit_broker_cash_stabilizes_slot_budget_without_inflating_buying_power(tmp_path: Path) -> None:
    trust_summary = tmp_path / "trust_fund_summary.json"
    trust_summary.write_text(
        json.dumps(
            {
                "reserved_broker_cash": {"kss_margin": 0.0, "lib_cash": 0.0, "total": 0.0},
                "in_transit_broker_cash": {
                    "kss_margin": 0.0,
                    "lib_cash": 100000.0,
                    "total": 100000.0,
                    "count": 1,
                    "items": [
                        {
                            "transfer_id": "XFR-REBAL-01",
                            "from_account_id": "kss_margin",
                            "final_to_account_id": "lib_cash",
                            "amount_thb": 100000.0,
                            "transit_stage": "BROKER_TO_BBL",
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )

    loaded = _load_in_transit_broker_cash(trust_summary)
    assert loaded["lib_cash"] == 100000.0
    assert loaded["total"] == 100000.0

    # Portfolio snapshot reflects KSS already deducted by 100k (total_net_equity dropped from 700k -> 600k)
    eq_path = tmp_path / "portfolio_equity_snapshot.json"
    accounts = [
        {
            "key": "kss_margin",
            "broker": "kss",
            "account_type": "MARGIN",
            "available": True,
            "excess_equity": 200000.0,
            "line_available": 400000.0,
            "cash_balance": 200000.0,
            "net_equity": 350000.0,
        },
        {
            "key": "lib_cash",
            "broker": "lib",
            "account_type": "CASH_BALANCE",
            "available": True,
            "line_available": 250000.0,
            "cash_balance": 250000.0,
            "net_equity": 250000.0,
        },
    ]
    eq_path.write_text(
        json.dumps({"as_of": "2026-11-23T15:00:00+07:00", "total_net_equity": 600000.0, "accounts": accounts}),
        encoding="utf-8",
    )

    svc = SuggestEntryService()
    svc._state_path_override = str(tmp_path / "suggest_entry_state.json")
    svc._trust_summary_override = str(trust_summary)

    eff_budget, mode, rec_budget, _snap, cap_slots = svc._resolve_effective_budget(
        {"budget_mode": "recommended", "budget_per_slot_thb": 50000.0},
        ledger={"quota": {"cap_unique_tickers": 7}},
    )
    # 600k raw + 100k in-transit = 700k / 7 = 100,000 THB per slot (NOT shrunk to 86,000!)
    assert cap_slots == 7
    assert mode == "recommended"
    assert rec_budget == 100000
    assert eff_budget == 100000.0

    # Live buying power for LIB must remain strictly 250,000 (2 lots at 100k), NOT 350,000!
    power = _build_account_power(
        accounts,
        short_route=("kss", "margin"),
        long_route=("lib", "cash"),
        budget_thb=100000.0,
        reserved_by_key={"kss_margin": 0.0, "lib_cash": 0.0, "total": 0.0},
        in_transit_by_key=loaded,
    )
    assert power["long"]["buying_power"] == 250000.0
    assert power["long"]["max_lots"] == 2
    assert power["long"]["pending_inbound_thb"] == 100000.0
    assert power["short"]["pending_inbound_thb"] == 0.0
