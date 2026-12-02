"""Unit tests for EOD Net Equity metrics (Return, CAGR guard, Max Drawdown) and history slicing."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

import json

from app.core.config import settings
from app.services.net_equity_history import (
    NetEquityHistoryService,
    compute_equity_metrics,
    compute_fund_nav_metrics,
)


def test_compute_equity_metrics_empty_and_single_point():
    empty = compute_equity_metrics([])
    assert empty["points_count"] == 0
    assert empty["return_pct"] is None
    assert empty["cagr_pct"] is None
    assert empty["cagr_ready"] is False
    assert empty["max_drawdown_pct"] is None

    single = compute_equity_metrics([{"date": "2026-11-20", "total_net_equity": 641218.11}])
    assert single["points_count"] == 1
    assert single["calendar_days"] == 0
    assert single["return_pct"] is None
    assert single["cagr_ready"] is False
    assert single["max_drawdown_pct"] is None


def test_compute_equity_metrics_short_span_guards_cagr_and_calculates_max_dd():
    entries = [
        {"date": "2026-11-18", "total_net_equity": 635402.67},
        {"date": "2026-11-19", "total_net_equity": 634951.92},
        {"date": "2026-11-20", "total_net_equity": 641218.11},
    ]
    metrics = compute_equity_metrics(entries, min_cagr_days=30)
    assert metrics["points_count"] == 3
    assert metrics["calendar_days"] == 2
    assert metrics["return_thb"] == pytest.approx(5815.44)
    assert metrics["return_pct"] == pytest.approx(0.92)
    assert metrics["cagr_ready"] is False
    assert metrics["cagr_pct"] is None
    assert metrics["cagr_days_elapsed"] == 2
    assert metrics["max_drawdown_pct"] == pytest.approx(-0.07)
    assert metrics["max_dd_peak_date"] == "2026-11-18"
    assert metrics["max_dd_trough_date"] == "2026-11-19"


def test_compute_equity_metrics_long_span_cagr_and_peak_to_trough():
    entries = [
        {"date": "2026-10-01", "total_net_equity": 1000000.0},
        {"date": "2026-10-15", "total_net_equity": 1100000.0},
        {"date": "2026-10-25", "total_net_equity": 990000.0},  # -10.00% from Oct 15 peak
        {"date": "2026-11-15", "total_net_equity": 1150000.0},
    ]
    cal_days = (date(2026, 11, 15) - date(2026, 10, 1)).days
    expected_cagr = round(((1.15 ** (365.25 / cal_days)) - 1.0) * 100.0, 2)

    metrics = compute_equity_metrics(entries, min_cagr_days=30)
    assert metrics["calendar_days"] == cal_days
    assert metrics["return_thb"] == pytest.approx(150000.0)
    assert metrics["return_pct"] == pytest.approx(15.0)
    assert metrics["cagr_ready"] is True
    assert metrics["cagr_pct"] == pytest.approx(expected_cagr)
    assert metrics["max_drawdown_pct"] == pytest.approx(-10.0)
    assert metrics["max_dd_peak_date"] == "2026-10-15"
    assert metrics["max_dd_trough_date"] == "2026-10-25"


def test_compute_equity_metrics_monotonic_uptrend_has_zero_drawdown():
    entries = [
        {"date": (date(2026, 10, 1) + timedelta(days=i)).isoformat(), "total_net_equity": 100000.0 + i * 1000.0}
        for i in range(40)
    ]
    metrics = compute_equity_metrics(entries)
    assert metrics["max_drawdown_pct"] == 0.0
    assert metrics["max_dd_peak_date"] is None
    assert metrics["max_dd_trough_date"] is None
    assert metrics["cagr_ready"] is True


def test_net_equity_history_service_get_history_all_limit_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "NET_EQUITY_HISTORY_JSON_PATH", str(tmp_path / "hist.json"))
    monkeypatch.setattr(settings, "NET_EQUITY_HISTORY_CSV_PATH", str(tmp_path / "hist.csv"))
    monkeypatch.setattr(settings, "NET_EQUITY_MIRROR_CSV_PATH", "")

    svc = NetEquityHistoryService()
    for i in range(5):
        d_str = (date(2026, 10, 1) + timedelta(days=i * 10)).isoformat()
        svc.record_daily_net_equity(
            date_str=d_str,
            overview={
                "summary": {"total_net_equity": 500000.0 + i * 10000.0, "partial": False},
                "accounts": [],
            },
        )

    limited = svc.get_history(limit=2)
    assert limited["count"] == 2
    assert limited["total_entries"] == 5

    full = svc.get_history(limit=0)
    assert full["count"] == 5
    assert full["total_entries"] == 5
    assert full["metrics"]["calendar_days"] == 40
    assert full["metrics"]["cagr_ready"] is True
    assert full["metrics"]["max_drawdown_pct"] == 0.0


def test_compute_fund_nav_metrics_ignores_deposits_and_withdrawals():
    # Live cutover + deposit scenario: +100k deposit on 11-24 with zero new PnL
    entries = [
        {
            "date": "2026-11-23",
            "total_fund_thb": 644008.24,
            "cumulative_net_principal_thb": 638961.84,
            "net_cashflow_thb": 0.0,
            "daily_gain_thb": 0.0,
            "cumulative_net_gain_thb": 5046.40,
            "daily_return_pct": None,
            "fund_nav": 10.0790,
            "cumulative_twr_pct": 0.79,
        },
        {
            "date": "2026-11-24",
            "total_fund_thb": 744008.24,
            "cumulative_net_principal_thb": 738961.84,
            "net_cashflow_thb": 100000.0,
            "daily_gain_thb": 0.0,
            "cumulative_net_gain_thb": 5046.40,
            "daily_return_pct": 0.0,
            "fund_nav": 10.0790,
            "cumulative_twr_pct": 0.79,
        },
        {
            # Heavy -300k withdrawal + +7,440.08 (+1%) investment gain -> V = 451,448.32, NAV rises to 10.1798
            "date": "2026-11-25",
            "total_fund_thb": 451448.32,
            "cumulative_net_principal_thb": 438961.84,
            "net_cashflow_thb": -300000.0,
            "daily_gain_thb": 7440.08,
            "cumulative_net_gain_thb": 12486.48,
            "daily_return_pct": 1.0,
            "fund_nav": 10.1798,
            "cumulative_twr_pct": 1.798,
        },
    ]
    m_all = compute_fund_nav_metrics(entries, from_inception=True, base_nav=10.0)
    assert m_all["return_pct"] == pytest.approx(1.80)
    assert m_all["return_thb"] == pytest.approx(12486.48)
    # Huge -300k withdrawal did NOT trigger a fake drawdown!
    assert m_all["max_drawdown_pct"] == 0.0
    assert m_all["total_net_cashflow_thb"] == pytest.approx(-200000.0)

    # Sub-range (11-24 -> 11-25) only measures +1.00% gain and +7,440.08 THB (excluding -300k withdrawal)
    m_sub = compute_fund_nav_metrics(entries[1:], from_inception=False, base_nav=10.0)
    assert m_sub["return_pct"] == pytest.approx(1.0)
    assert m_sub["return_thb"] == pytest.approx(7440.08)
    assert m_sub["max_drawdown_pct"] == 0.0


def test_net_equity_history_loads_trust_fund_nav_and_flags_pending_reconcile(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "NET_EQUITY_HISTORY_JSON_PATH", str(tmp_path / "net_equity_history.json"))
    monkeypatch.setattr(settings, "NET_EQUITY_HISTORY_CSV_PATH", str(tmp_path / "net_equity_history.csv"))
    monkeypatch.setattr(settings, "NET_EQUITY_MIRROR_CSV_PATH", "")
    trust_path = tmp_path / "trust_fund_summary.json"
    trust_path.write_text(
        json.dumps(
            {
                "has_data": True,
                "as_of": "2026-11-24",
                "total_fund_thb": 744008.24,
                "fund_performance": {
                    "available": True,
                    "method": "TWR_EOD_NAV",
                    "base_nav": 10.0,
                    "inception_date": "2026-11-23",
                    "as_of": "2026-11-24",
                    "entries": [
                        {
                            "date": "2026-11-23",
                            "total_fund_thb": 644008.24,
                            "cumulative_net_principal_thb": 638961.84,
                            "net_cashflow_thb": 0.0,
                            "daily_gain_thb": 0.0,
                            "cumulative_net_gain_thb": 5046.40,
                            "daily_return_pct": None,
                            "fund_nav": 10.0790,
                            "cumulative_twr_pct": 0.79,
                            "is_zero_diff": True,
                        },
                        {
                            "date": "2026-11-24",
                            "total_fund_thb": 744008.24,
                            "cumulative_net_principal_thb": 738961.84,
                            "net_cashflow_thb": 100000.0,
                            "daily_gain_thb": 0.0,
                            "cumulative_net_gain_thb": 5046.40,
                            "daily_return_pct": 0.0,
                            "fund_nav": 10.0790,
                            "cumulative_twr_pct": 0.79,
                            "is_zero_diff": True,
                        },
                    ],
                },
            }
        ),
        encoding="utf-8",
    )

    svc = NetEquityHistoryService()
    # Broker EOD already closed 2026-11-25 while a14s-trust is still at 2026-11-24
    svc.record_daily_net_equity(
        date_str="2026-11-25",
        overview={"summary": {"total_net_equity": 645000.0, "partial": False}, "accounts": []},
    )
    hist = svc.get_history(limit=0)
    assert hist["fund_nav_status"]["available"] is True
    assert hist["fund_nav_status"]["as_of"] == "2026-11-24"
    assert hist["fund_nav_status"]["latest_broker_date"] == "2026-11-25"
    assert hist["fund_nav_status"]["pending_eod_reconcile"] is True
    assert hist["fund_metrics"]["return_pct"] == pytest.approx(0.79)
    assert hist["fund_metrics"]["return_thb"] == pytest.approx(5046.40)

    # Rich Menu hero uses cashflow-adjusted TWR daily delta (0.00% on +100k deposit day, NOT +15.5%)
    from app.services.line_cli.rich_menu import get_latest_eod_hero_summary

    hero = get_latest_eod_hero_summary()
    assert hero["has_data"] is True
    assert hero["net_equity"] == pytest.approx(744008.24)
    assert hero["delta_pct"] == pytest.approx(0.0)
    assert hero["delta_label"] == "0.00%"


def test_record_daily_net_equity_persists_per_account_settled_cash_and_mv(tmp_path, monkeypatch):
    json_path = tmp_path / "hist.json"
    csv_path = tmp_path / "hist.csv"
    monkeypatch.setattr(settings, "NET_EQUITY_HISTORY_JSON_PATH", str(json_path))
    monkeypatch.setattr(settings, "NET_EQUITY_HISTORY_CSV_PATH", str(csv_path))
    monkeypatch.setattr(settings, "NET_EQUITY_MIRROR_CSV_PATH", "")

    svc = NetEquityHistoryService()
    rec = svc.record_daily_net_equity(
        date_str="2026-11-27",
        overview={
            "summary": {
                "total_net_equity": 651016.43,
                "total_cash_balance": 515700.39,
                "total_long_market_value": 124525.0,
                "total_short_liability": 249010.0,
                "selected_accounts": ["kss_margin", "lib_cash"],
                "partial": False,
            },
            "accounts": [
                {
                    "key": "kss_margin",
                    "available": True,
                    "selected_in_routing": True,
                    "net_equity": 215977.02,
                    "cash_balance": 464987.02,
                    "long_market_value": 0.0,
                    "short_liability": 249010.0,
                },
                {
                    "key": "lib_cash",
                    "available": True,
                    "selected_in_routing": True,
                    "net_equity": 435039.41,
                    "cash_balance": 50713.37,
                    "line_available": 310514.41,
                    "long_market_value": 124525.0,
                    "short_liability": 0.0,
                },
            ],
        },
        counts={"matched": 3, "open": 0},
        source="eod_auto",
    )

    assert rec["lib_cash_net_equity"] == 435039.41
    assert rec["lib_cash_balance"] == 50713.37
    assert rec["lib_line_available"] == 310514.41
    assert rec["lib_long_mv"] == 124525.0
    assert rec["kss_margin_cash_balance"] == 464987.02
    assert rec["kss_margin_long_mv"] == 0.0
    assert rec["kss_margin_short_liability"] == 249010.0

    raw = json.loads(json_path.read_text(encoding="utf-8"))
    saved = raw["entries"][0]
    assert saved["lib_cash_balance"] == 50713.37
    assert saved["lib_long_mv"] == 124525.0
    assert saved["kss_margin_cash_balance"] == 464987.02

    # CSV header stays backward-compatible for InvestorPerformance mirror consumers
    header = csv_path.read_text(encoding="utf-8").splitlines()[0]
    assert header == (
        "date,total_net_equity,kss_margin_net_equity,kss_cash_net_equity,"
        "lib_cash_net_equity,total_cash_balance,total_long_mv,total_short_liability,"
        "selected_accounts,partial,matched_orders,open_orders,source,recorded_at"
    )

