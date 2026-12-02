"""Tests for 2-File Auto-Exit + Member-Exit integration and Suggest Entry reserved withdrawal cash."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from app.services.runbook_exit_service import RunbookExitService
from app.services.suggest_entry_service import SuggestEntryService, _build_account_power

BKK = ZoneInfo("Asia/Bangkok")


def test_two_file_member_exit_merge_skip_and_scale_out(tmp_path: Path) -> None:
    auto_path = tmp_path / "positions_ledger.json"
    member_path = tmp_path / "member_exit_ledger.json"
    state_path = tmp_path / "runbook_exit_state.json"

    # Auto-Exit ledger on 2026-11-24:
    # - PTG SHORT 10,000 shares: FULL Auto-Exit COVER 10,000 (S026 -> must supersede Member-Exit!)
    # - OR LONG 5,000 shares: PARTIAL Scale-Out SELL 2,000 (S027 -> must merge with Member-Exit 500 -> 2,500!)
    # - VGI SHORT 20,000 shares: HOLD (must execute Member-Exit COVER 1,200 alone!)
    auto_path.write_text(
        json.dumps(
            {
                "as_of": "2026-11-24",
                "positions": [
                    {
                        "segment": "managed",
                        "broker": "KSS",
                        "symbol": "PTG",
                        "trade_type": "SHORT",
                        "action": "COVER",
                        "volume": 10000,
                        "shares": 10000,
                        "exit_reason": "TRAILING_STOP",
                    },
                    {
                        "segment": "managed",
                        "broker": "LIBERATOR",
                        "symbol": "OR",
                        "trade_type": "LONG",
                        "action": "SELL",
                        "volume": 5000,
                        "shares": 2000,
                        "exit_reason": "SCALE_OUT_HALF",
                    },
                    {
                        "segment": "managed",
                        "broker": "KSS",
                        "symbol": "VGI",
                        "trade_type": "SHORT",
                        "action": "HOLD",
                        "volume": 20000,
                        "shares": 0,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    member_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "exit_kind": "member_exit",
                "as_of": "2026-11-23",
                "target_trade_date": "2026-11-24",
                "positions": [
                    {
                        "segment": "managed",
                        "broker": "KSS",
                        "symbol": "PTG",
                        "trade_type": "SHORT",
                        "action": "COVER",
                        "shares": 800,
                        "target_trade_date": "2026-11-24",
                    },
                    {
                        "segment": "managed",
                        "broker": "LIBERATOR",
                        "symbol": "OR",
                        "trade_type": "LONG",
                        "action": "SELL",
                        "shares": 500,
                        "target_trade_date": "2026-11-24",
                    },
                    {
                        "segment": "managed",
                        "broker": "KSS",
                        "symbol": "VGI",
                        "trade_type": "SHORT",
                        "action": "COVER",
                        "shares": 1200,
                        "target_trade_date": "2026-11-24",
                    },
                    {
                        "segment": "managed",
                        "broker": "LIBERATOR",
                        "symbol": "ADVANC",
                        "trade_type": "LONG",
                        "action": "SELL",
                        "shares": 300,
                        "target_trade_date": "2026-11-25",  # Future T+1 date -> NOT due today!
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    now = datetime(2026, 11, 24, 10, 5, tzinfo=BKK)
    svc = RunbookExitService(
        ledger_path=str(auto_path),
        member_ledger_path=str(member_path),
        state_path=str(state_path),
        clock_fn=lambda: now,
    )
    res = svc._read_ledger_exits(now)
    assert res["ledger_available"] is True
    assert res["is_today"] is True
    by_sym = {it["symbol"]: it for it in res["items"]}
    assert set(by_sym.keys()) == {"PTG", "OR", "VGI"}

    # S026: PTG full Auto-Exit (10,000) supersedes Member-Exit (800) without exceeding 10,000
    assert by_sym["PTG"]["runbook_volume"] == 10000
    assert by_sym["PTG"]["superseded_member_exit_volume"] == 800

    # S027: OR Scale-Out (2,000) + Member-Exit (500) = 2,500
    assert by_sym["OR"]["runbook_volume"] == 2500
    assert by_sym["OR"]["exit_source"] == "merged_exit"
    assert by_sym["OR"]["has_member_exit"] is True

    # VGI HOLD in Auto-Exit -> Member-Exit queues 1,200 COVER
    assert by_sym["VGI"]["runbook_volume"] == 1200
    assert by_sym["VGI"]["exit_source"] == "member_exit"
    assert by_sym["VGI"]["side"] == "cover"


def test_suggest_entry_subtracts_reserved_withdrawal_broker_cash(tmp_path: Path) -> None:
    trust_summary = tmp_path / "trust_fund_summary.json"
    state_path = tmp_path / "suggest_entry_state.json"

    trust_summary.write_text(
        json.dumps(
            {
                "has_data": True,
                "total_fund_thb": 700000.0,
                "reserved_withdrawal_cash_thb": 100000.0,
                "reserved_broker_cash": {
                    "kss_margin": 30000.0,
                    "lib_cash": 60000.0,
                    "total": 90000.0,
                },
            }
        ),
        encoding="utf-8",
    )

    svc = SuggestEntryService(
        state_path=str(state_path),
        trust_summary_path=str(trust_summary),
        clock_fn=lambda: datetime(2026, 11, 24, 10, 0, tzinfo=BKK),
    )
    svc.record_portfolio_equity_snapshot(
        total_net_equity=700000.0,
        partial=False,
        accounts=[
            {
                "key": "kss_margin",
                "broker": "kss",
                "available": True,
                "excess_equity": 130000.0,
                "line_available": 260000.0,
                "net_equity": 400000.0,
            },
            {
                "key": "lib_cash",
                "broker": "lib",
                "available": True,
                "cash_balance": 100000.0,
                "line_available": 100000.0,
                "net_equity": 300000.0,
            },
        ],
    )

    state = svc._load_state()
    eff_budget, _, rec_budget, eq_snap, _ = svc._resolve_effective_budget(state, {"quota": {"cap_unique_tickers": 7}})
    # Net equity 700,000 - 90,000 reserved = 610,000 -> 610,000 / 7 = 87,142 -> rounded 87,000 (instead of 100,000!)
    assert rec_budget == 87000
    assert eff_budget == 87000.0

    power = _build_account_power(
        eq_snap["accounts"],
        short_route=("kss", "margin"),
        long_route=("lib", "cash"),
        budget_thb=eff_budget,
        reserved_by_key=svc._reserved_broker_cash(),
    )
    assert power["short"]["excess_equity"] == 100000.0
    assert power["short"]["reserved_withdrawal_thb"] == 30000.0
    assert power["long"]["cash_balance"] == 40000.0
    assert power["long"]["line_available"] == 40000.0
    assert power["long"]["reserved_withdrawal_thb"] == 60000.0
