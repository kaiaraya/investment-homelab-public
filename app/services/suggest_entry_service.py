"""On-Demand Model 19 Suggest Entry Service (Zero-DB Pure-CDP).

Replaces autonomous entry scheduling with an explicit human-in-the-loop
workflow inside MiniApp Tab Trade:
  1. Fast local hub summary (``<50ms``, zero CDP calls) for the split Trade view.
  2. On-demand live Poll across Top-8 Merge Long / Short pools using live CDP
     quotes (``last`` & ``prior_close``), live broker purchasing power, live
     holdings / same-day orders, and KSS SBL borrow pool / XD checks.
  3. User-confirmed Multiple-Choice execution (``BUY`` Lure/Match or SBL Borrow
     + SET-Uptick ``SHORT`` Lure with 1 uptick re-quote retry).
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import uuid

from app.core.config import settings
from app.services import account_routing, trading_rules
from app.services.broker_cdp import trading_facade
from app.services.entry_ledger_service import (
    _atomic_write_json,
    _now_bkk,
    build_entry_ledger,
    extract_managed_exit_summary,
)
from app.services.kill_switch_service import kill_switch_service
from app.services.miniapp_inbox import miniapp_inbox
from app.services.nego_scheduler import (
    format_error_line_status,
    notify_critical_error_once,
    probe_ready_brokers,
)
from app.services.runbook_exit_service import classify_market_phase, runbook_exit_service
from app.services.set_calendar import (
    format_en_short_date,
    format_thai_short_date,
    market_day_status,
)
from app.services.trade_dispatcher import trade_dispatcher
from app.services.validator import validator

logger = logging.getLogger(__name__)

_MIN_BUDGET_THB = 1000.0
_MAX_BUDGET_THB = 50_000_000.0
_POLL_CTX_TTL_S = 30.0
QUOTA_OVERSELECT_BUFFER = 2
SHORT_DEFAULT_IM_RATE = 0.50


def _to_float_or_none(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num != num:  # NaN
        return None
    return round(num, 2)


def _account_key(broker: str, account: str) -> str:
    b = str(broker or "").strip().lower()
    a = str(account or "").strip().lower()
    return f"{b}_{a}" if (b and a) else b


def _route_label(broker: str, account: str) -> str:
    b = "KSS" if str(broker or "").strip().lower() == "kss" else "LIB"
    a = "Margin" if str(account or "").strip().lower() == "margin" else "Cash"
    return f"{b} {a}"


def _infer_account_key(acc: Dict[str, Any]) -> str:
    key = str(acc.get("key") or "").strip().lower()
    if key:
        return key
    b = str(acc.get("broker") or "").strip().lower()
    at = str(acc.get("account_type") or "").strip().upper()
    if b == "lib":
        return "lib_cash"
    if "CREDIT" in at or "MARGIN" in at:
        return f"{b}_margin" if b else "kss_margin"
    if "CASH" in at:
        return f"{b}_cash" if b else "kss_cash"
    return b


def _compute_quota_caps(
    *,
    eff_long: int,
    eff_short: int,
    eff_total: int,
    used_long: int,
    used_short: int,
    used_total: int,
    free_slots: int,
    is_hold_cash: bool,
    override_quota: bool,
) -> Dict[str, Any]:
    """Compute recommended remaining quota and selectable caps (+2 backup buffer or override)."""
    del free_slots  # kept in signature for caller clarity; override removes 7-slot lock
    if is_hold_cash:
        rem_total = 0
        rem_long = 0
        rem_short = 0
    else:
        raw_rem_total = max(0, eff_total - used_total)
        rem_long = min(raw_rem_total, max(0, eff_long - used_long))
        rem_short = min(raw_rem_total, max(0, eff_short - used_short))
        rem_total = min(raw_rem_total, rem_long + rem_short)

    if override_quota:
        max_sel_total: Optional[int] = None
        max_sel_long: Optional[int] = None
        max_sel_short: Optional[int] = None
    elif is_hold_cash:
        max_sel_total = 0
        max_sel_long = 0
        max_sel_short = 0
    else:
        raw_max_total = max(0, (eff_total + QUOTA_OVERSELECT_BUFFER) - used_total) if eff_total > 0 else 0
        max_sel_long = (
            min(raw_max_total, max(0, (eff_long + QUOTA_OVERSELECT_BUFFER) - used_long))
            if eff_long > 0
            else 0
        )
        max_sel_short = (
            min(raw_max_total, max(0, (eff_short + QUOTA_OVERSELECT_BUFFER) - used_short))
            if eff_short > 0
            else 0
        )
        max_sel_total = min(raw_max_total, max_sel_long + max_sel_short)

    return {
        "remaining_total": rem_total,
        "remaining_long": rem_long,
        "remaining_short": rem_short,
        "max_selectable_total": max_sel_total,
        "max_selectable_long": max_sel_long,
        "max_selectable_short": max_sel_short,
        "overselect_buffer": QUOTA_OVERSELECT_BUFFER,
        "override_quota": bool(override_quota),
    }


def _load_reserved_broker_cash(trust_summary_path: Optional[Path] = None) -> Dict[str, float]:
    """Read `reserved_broker_cash` from `trust_fund_summary.json` so locked member withdrawals are excluded (S017)."""
    empty = {"kss_margin": 0.0, "lib_cash": 0.0, "total": 0.0}
    path = trust_summary_path
    if path is None:
        cfg_val = getattr(settings, "TRUST_FUND_SUMMARY_PATH", None)
        if "PYTEST_CURRENT_TEST" in os.environ and not cfg_val:
            return empty
        path = Path(cfg_val or "data/trust_fund_summary.json")
    if not path.is_file():
        return empty
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return empty
    rbc = (raw or {}).get("reserved_broker_cash")
    if not isinstance(rbc, dict):
        return empty
    kss = max(0.0, float(_to_float_or_none(rbc.get("kss_margin")) or 0.0))
    lib = max(0.0, float(_to_float_or_none(rbc.get("lib_cash")) or 0.0))
    tot_raw = _to_float_or_none(rbc.get("total"))
    tot = max(0.0, float(tot_raw)) if tot_raw is not None else round(kss + lib, 2)
    return {"kss_margin": round(kss, 2), "lib_cash": round(lib, 2), "total": round(tot, 2)}


def _load_in_transit_broker_cash(trust_summary_path: Optional[Path] = None) -> Dict[str, Any]:
    """Read `in_transit_broker_cash` from `trust_fund_summary.json` so T+1/T+2 broker transfers do not shrink 7-slot sizing."""
    empty: Dict[str, Any] = {"kss_margin": 0.0, "lib_cash": 0.0, "total": 0.0, "count": 0, "items": []}
    path = trust_summary_path
    if path is None:
        cfg_val = getattr(settings, "TRUST_FUND_SUMMARY_PATH", None)
        if "PYTEST_CURRENT_TEST" in os.environ and not cfg_val:
            return empty
        path = Path(cfg_val or "data/trust_fund_summary.json")
    if not path.is_file():
        return empty
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return empty
    itc = (raw or {}).get("in_transit_broker_cash")
    if not isinstance(itc, dict):
        return empty
    kss = max(0.0, float(_to_float_or_none(itc.get("kss_margin")) or 0.0))
    lib = max(0.0, float(_to_float_or_none(itc.get("lib_cash")) or 0.0))
    tot_raw = _to_float_or_none(itc.get("total"))
    tot = max(0.0, float(tot_raw)) if tot_raw is not None else round(kss + lib, 2)
    items = itc.get("items") if isinstance(itc.get("items"), list) else []
    return {
        "kss_margin": round(kss, 2),
        "lib_cash": round(lib, 2),
        "total": round(tot, 2),
        "count": int(itc.get("count") or len(items)),
        "items": items,
    }


def _build_account_power(
    accounts: Optional[List[Dict[str, Any]]],
    *,
    short_route: Tuple[str, str],
    long_route: Tuple[str, str],
    budget_thb: float,
    as_of: Optional[str] = None,
    reserved_by_key: Optional[Dict[str, float]] = None,
    in_transit_by_key: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build Short EE and Long Cash/Line + max affordable lots summary from accounts."""
    acct_by_key: Dict[str, Dict[str, Any]] = {}
    for acc in accounts or []:
        if not isinstance(acc, dict):
            continue
        k = _infer_account_key(acc)
        if k:
            acct_by_key[k] = acc
    res_map = reserved_by_key or {}
    transit_map = in_transit_by_key or {}

    def _fmt_entry(broker: str, account: str) -> Dict[str, Any]:
        key = _account_key(broker, account)
        acc = acct_by_key.get(key)
        avail = bool(acc.get("available")) if acc is not None else False
        res_thb = max(0.0, float(res_map.get(key) or 0.0))
        pending_in = max(0.0, float(_to_float_or_none(transit_map.get(key)) or 0.0))
        raw_ee = _to_float_or_none(acc.get("excess_equity")) if avail and acc else None
        raw_line = _to_float_or_none(acc.get("line_available")) if avail and acc else None
        raw_cash = _to_float_or_none(acc.get("cash_balance")) if avail and acc else None
        is_margin = (str(account or "").strip().lower() == "margin") or (raw_ee is not None)
        ee = round(max(0.0, raw_ee - res_thb), 2) if raw_ee is not None else None
        cash = round(max(0.0, raw_cash - res_thb), 2) if raw_cash is not None else None
        line_deduct = (res_thb / SHORT_DEFAULT_IM_RATE) if is_margin else res_thb
        line = round(max(0.0, raw_line - line_deduct), 2) if raw_line is not None else None
        short_power_50: Optional[float] = None
        max_lots: Optional[int] = None
        safe_max_lots: Optional[int] = None
        ee_per_slot_50_thb: Optional[float] = None
        if is_margin and ee is not None:
            short_power_50 = round(max(0.0, ee / SHORT_DEFAULT_IM_RATE), 2)
            bp = line if line is not None else short_power_50
            bp_source = "line_available" if line is not None else "excess_equity_50pct"
            if float(budget_thb) > 0:
                max_lots = max(0, int(short_power_50 // float(budget_thb))) if ee > 0 else 0
                safe_max_lots = max(0, int(max(0.0, ee) // float(budget_thb))) if ee > 0 else 0
                ee_per_slot_50_thb = round(float(budget_thb) * SHORT_DEFAULT_IM_RATE, 2)
        else:
            bp = line if line is not None else cash
            bp_source = "line_available" if line is not None else ("cash_balance" if cash is not None else None)
            if bp is not None and float(budget_thb) > 0:
                max_lots = max(0, int(bp // float(budget_thb)))
        return {
            "broker": broker,
            "account": account,
            "route": f"{broker}:{account}",
            "key": key,
            "label": (acc.get("label") if acc else None) or _route_label(broker, account),
            "account_no": acc.get("account_no") if acc else None,
            "available": avail,
            "error": acc.get("error") if (acc and not avail) else None,
            "excess_equity": ee,
            "line_available": line,
            "cash_balance": cash,
            "reserved_withdrawal_thb": round(res_thb, 2),
            "pending_inbound_thb": round(pending_in, 2),
            "buying_power": bp,
            "buying_power_source": bp_source,
            "short_power_50": short_power_50,
            "max_lots": max_lots,
            "safe_max_lots": safe_max_lots,
            "im_rate_pct": 50 if is_margin else None,
            "ee_per_slot_50_thb": ee_per_slot_50_thb,
            "budget_per_slot_thb": float(budget_thb),
        }

    routes: List[Tuple[str, str]] = [("kss", "margin"), ("kss", "cash"), ("lib", "cash")]
    for r in (short_route, long_route):
        if r not in routes:
            routes.append(r)

    by_route: Dict[str, Dict[str, Any]] = {
        f"{b}:{a}": _fmt_entry(b, a) for b, a in routes
    }
    return {
        "as_of": as_of,
        "budget_per_slot_thb": float(budget_thb),
        "short": _fmt_entry(short_route[0], short_route[1]),
        "long": _fmt_entry(long_route[0], long_route[1]),
        "by_route": by_route,
    }


def compute_candidate_sizing(
    base_budget_thb: float,
    pool_score: Any,
    sizing_reference: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Scale base budget per slot by Edge Tier (pool_score) and House-Money multiplier."""
    score: Optional[float] = None
    if pool_score is not None:
        try:
            score_val = float(pool_score)
            if score_val == score_val:  # not NaN
                score = score_val
        except (TypeError, ValueError):
            score = None

    if score is None or (100.0 <= score < 180.0):
        tier, tier_label, base_mult = "TIER2", "Normal", 1.00
    elif score >= 180.0:
        tier, tier_label, base_mult = "TIER1", "High-Edge", 1.35
    else:
        tier, tier_label, base_mult = "TIER3", "Defensive", 0.70

    ref = sizing_reference or {}
    hm_active = bool(ref.get("house_money_active", False))
    try:
        raw_hm = float(ref.get("house_money_multiplier") or 1.0)
    except (TypeError, ValueError):
        raw_hm = 1.0
    hm_mult = raw_hm if (hm_active and raw_hm > 0) else 1.00
    eff_mult = round(base_mult * hm_mult, 2)
    eff_budget = round(float(base_budget_thb) * eff_mult, 2)
    return {
        "edge_tier": tier,
        "edge_tier_label": tier_label,
        "base_multiplier": round(base_mult, 2),
        "house_money_active": hm_active,
        "house_money_multiplier": round(hm_mult, 2),
        "effective_multiplier": eff_mult,
        "effective_budget_thb": eff_budget,
    }


def compute_recommended_slot_budget(
    net_equity_thb: Optional[float],
    cap_slots: int = 7,
) -> Optional[int]:
    """Recommend per-slot budget from Net Liquidation Equity ÷ cap_slots, rounded to 1,000 THB."""
    if net_equity_thb is None:
        return None
    try:
        equity = float(net_equity_thb)
    except (TypeError, ValueError):
        return None
    if equity <= 0 or equity != equity:
        return None
    slots = max(1, int(cap_slots or 7))
    raw_per_slot = equity / float(slots)
    rounded = int(round(raw_per_slot / 1000.0) * 1000)
    return max(int(_MIN_BUDGET_THB), rounded)

_EXIT_SCHEDULE_META: Dict[str, Tuple[str, str]] = {
    "DONE": ("ส่ง Exit แล้ว", "green"),
    "NO_EXITS": ("ไม่มี Exit", "green"),
    "AUTO_PENDING": ("รอเวลาสุ่ม", "sky"),
    "PENDING": ("รอเวลาสุ่ม", "sky"),
    "RUNNING": ("กำลังส่ง", "amber"),
    "MISSED_WINDOW": ("เลยช่วง Auto", "muted"),
    "DISABLED": ("ปิด Auto", "muted"),
    "BLOCKED_NOT_READY": ("รอระบบพร้อม", "red"),
    "BLOCKED_KILL_SWITCH": ("Kill-Switch", "red"),
    "SKIPPED_STALE_RUNBOOK": ("Runbook เก่า", "amber"),
    "MARKET_CLOSED": ("ตลาดปิด", "muted"),
    "CANCELLED": ("ยกเลิกคิว", "muted"),
    "ERROR": ("ติด Error", "red"),
    "PARTIAL_ERROR": ("สำเร็จบางส่วน", "amber"),
}


def _describe_exit_schedule(rb_sched: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    if not rb_sched:
        return "อัตโนมัติ", "muted"
    q = rb_sched.get("queue")
    raw_st = str(
        (q.get("status") if isinstance(q, dict) else None)
        or ("DISABLED" if rb_sched.get("auto_enabled") is False else "PENDING")
    ).upper()
    if raw_st in ("AUTO_PENDING", "PENDING") and isinstance(q, dict) and q.get("scheduled_time"):
        return f"นัด {q['scheduled_time']}", "sky"
    return _EXIT_SCHEDULE_META.get(raw_st, (raw_st, "muted"))


class SuggestEntryError(Exception):
    """Structured error mapped cleanly to HTTPException by MiniApp endpoints."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}


def _is_dry_mode() -> bool:
    return (not bool(trade_dispatcher.is_live)) or bool(getattr(settings, "DRY_RUN_MODE", False))


def _default_budget_thb() -> float:
    raw = getattr(settings, "SUGGEST_ENTRY_DEFAULT_BUDGET_THB", 150000.0)
    try:
        val = float(raw)
        return val if val >= _MIN_BUDGET_THB else 150000.0
    except (TypeError, ValueError):
        return 150000.0


class SuggestEntryService:
    """On-demand Top-8 Suggest Entry planner, live poller, and executor."""

    def __init__(
        self,
        *,
        state_path: Optional[str] = None,
        scanner_dir: Optional[str] = None,
        positions_ledger_path: Optional[str] = None,
        entry_ledger_path: Optional[str] = None,
        trust_summary_path: Optional[str] = None,
        clock_fn: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._state_path_override = state_path
        self._scanner_dir_override = scanner_dir
        self._positions_ledger_override = positions_ledger_path
        self._entry_ledger_override = entry_ledger_path
        self._trust_summary_override = trust_summary_path
        self._clock_fn = clock_fn or (lambda: _now_bkk())
        self._exec_lock = asyncio.Lock()
        self._schedule_check_lock = asyncio.Lock()
        self._state: Optional[Dict[str, Any]] = None
        self._last_poll_ctx: Optional[Dict[str, Any]] = None

    def _reserved_broker_cash(self) -> Dict[str, float]:
        tpath = Path(self._trust_summary_override) if self._trust_summary_override else None
        return _load_reserved_broker_cash(tpath)

    def _in_transit_broker_cash(self) -> Dict[str, Any]:
        tpath = Path(self._trust_summary_override) if self._trust_summary_override else None
        return _load_in_transit_broker_cash(tpath)

    @property
    def state_path(self) -> Path:
        raw = self._state_path_override or getattr(
            settings, "SUGGEST_ENTRY_STATE_PATH", "data/suggest_entry_state.json"
        )
        return Path(raw)

    @property
    def equity_snapshot_path(self) -> Path:
        return self.state_path.parent / "portfolio_equity_snapshot.json"

    def _latest_complete_eod_equity(self) -> Optional[Dict[str, Any]]:
        """Return latest non-partial Net Equity entry from sibling net_equity_history.json if present."""
        hist_path = self.state_path.parent / "net_equity_history.json"
        if not hist_path.is_file():
            return None
        try:
            raw = json.loads(hist_path.read_text(encoding="utf-8"))
            entries = raw.get("entries") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        except Exception:
            return None
        complete = [
            e
            for e in (entries or [])
            if isinstance(e, dict)
            and not bool(e.get("partial"))
            and _to_float_or_none(e.get("total_net_equity")) is not None
            and float(e["total_net_equity"]) > 0
        ]
        if not complete:
            return None
        complete.sort(key=lambda r: str(r.get("date") or ""))
        latest = complete[-1]
        return {
            "total_net_equity": round(float(latest["total_net_equity"]), 2),
            "as_of": latest.get("recorded_at") or latest.get("date"),
        }

    def record_portfolio_equity_snapshot(
        self,
        *,
        total_net_equity: Optional[float],
        partial: bool = False,
        accounts: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Persist latest verified portfolio Net Equity & buying power snapshot for Trade hints.

        When ``partial=True`` (e.g. one broker offline), never overwrite a previously verified
        complete Net Equity total with the incomplete single-broker sum.
        """
        if total_net_equity is None:
            return None
        try:
            equity_val = round(float(total_net_equity), 2)
        except (TypeError, ValueError):
            return None
        cur = self._now()
        effective_equity = equity_val
        effective_partial = bool(partial)
        effective_as_of = cur.isoformat(timespec="seconds")
        live_partial_equity: Optional[float] = None

        # Never let a single-broker fetch (e.g. broker="lib" during LONG-only scan) overwrite
        # a complete multi-broker equity snapshot with half the portfolio!
        if not effective_partial and isinstance(accounts, list) and accounts:
            try:
                from app.services.broker_cdp.trading_facade import _selected_accounts_from_routing

                sel_keys, _ = _selected_accounts_from_routing()
                avail_keys = {
                    str(a.get("key") or _infer_account_key(a))
                    for a in accounts
                    if isinstance(a, dict)
                    and (
                        bool(a.get("available"))
                        if "available" in a
                        else (a.get("net_equity") is not None or a.get("line_available") is not None or a.get("cash_balance") is not None)
                    )
                }
                if len(sel_keys) >= 2 and any(k not in avail_keys for k in sel_keys):
                    effective_partial = True
            except Exception:
                pass

        if effective_partial:
            prev_complete: Optional[Dict[str, Any]] = None
            snap_path = self.equity_snapshot_path
            if snap_path.is_file():
                try:
                    prev_raw = json.loads(snap_path.read_text(encoding="utf-8"))
                    if (
                        isinstance(prev_raw, dict)
                        and not bool(prev_raw.get("partial"))
                        and _to_float_or_none(prev_raw.get("total_net_equity")) is not None
                        and float(prev_raw["total_net_equity"]) > 0
                    ):
                        prev_complete = prev_raw
                except Exception:
                    prev_complete = None
            if prev_complete is None:
                prev_complete = self._latest_complete_eod_equity()
            if prev_complete is not None:
                live_partial_equity = equity_val
                effective_equity = round(float(prev_complete["total_net_equity"]), 2)
                effective_partial = False
                effective_as_of = str(prev_complete.get("as_of") or effective_as_of)
                # Preserve previously-recorded accounts missing from a single-broker partial fetch
                prev_accts = [a for a in (prev_complete.get("accounts") or []) if isinstance(a, dict)]
                incoming_keys = {str(a.get("key") or _infer_account_key(a)) for a in (accounts or []) if isinstance(a, dict)}
                merged_accts = list(accounts or [])
                for pa in prev_accts:
                    pk = str(pa.get("key") or _infer_account_key(pa))
                    if pk not in incoming_keys:
                        merged_accts.append(pa)
                accounts = merged_accts

        payload: Dict[str, Any] = {
            "total_net_equity": effective_equity,
            "partial": effective_partial,
            "as_of": effective_as_of,
            "accounts": [
                {
                    "key": a.get("key") or _infer_account_key(a),
                    "broker": a.get("broker"),
                    "label": a.get("label"),
                    "account_no": a.get("account_no"),
                    "account_type": a.get("account_type"),
                    "available": bool(a.get("available")) if "available" in a else (a.get("net_equity") is not None or a.get("line_available") is not None or a.get("cash_balance") is not None or a.get("excess_equity") is not None),
                    "selected_in_routing": bool(a.get("selected_in_routing", True)),
                    "routing_roles": list(a.get("routing_roles") or []),
                    "net_equity": _to_float_or_none(a.get("net_equity")),
                    "cash_balance": _to_float_or_none(a.get("cash_balance")),
                    "line_available": _to_float_or_none(a.get("line_available")),
                    "long_market_value": _to_float_or_none(a.get("long_market_value")),
                    "short_liability": _to_float_or_none(a.get("short_liability")),
                    "excess_equity": _to_float_or_none(a.get("excess_equity")),
                    "margin_required": _to_float_or_none(a.get("margin_required")),
                }
                for a in (accounts or [])
                if isinstance(a, dict)
            ],
        }
        if live_partial_equity is not None:
            payload["live_partial"] = True
            payload["live_partial_net_equity"] = live_partial_equity
            payload["live_partial_as_of"] = cur.isoformat(timespec="seconds")
        try:
            _atomic_write_json(self.equity_snapshot_path, payload)
        except Exception as exc:
            logger.debug("Failed to persist portfolio equity snapshot: %s", exc)
        return payload

    def get_portfolio_equity_snapshot(self) -> Optional[Dict[str, Any]]:
        """Load cached portfolio Net Equity snapshot, falling back to complete EOD history when partial/missing."""
        path = self.equity_snapshot_path
        raw: Optional[Dict[str, Any]] = None
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded.get("total_net_equity") is not None:
                    raw = loaded
            except Exception:
                raw = None

        if raw is None or bool(raw.get("partial")):
            hist_complete = self._latest_complete_eod_equity()
            if hist_complete is not None:
                return {
                    "total_net_equity": hist_complete["total_net_equity"],
                    "partial": False,
                    "as_of": hist_complete.get("as_of"),
                    "accounts": (raw or {}).get("accounts") or [],
                    "source": "net_equity_history",
                }
        return raw

    def _now(self) -> datetime:
        return _now_bkk(self._clock_fn())

    def _default_state(self, cur: datetime, *, budget: Optional[float] = None, budget_mode: str = "recommended") -> Dict[str, Any]:
        return {
            "schema_version": 1,
            "daily_date": cur.strftime("%Y-%m-%d"),
            "budget_per_slot_thb": float(budget if budget is not None else _default_budget_thb()),
            "budget_mode": budget_mode if budget_mode in ("recommended", "manual") else "recommended",
            "submissions": [],
            "sent_error_keys": [],
        }

    def _load_state(self, cur: Optional[datetime] = None) -> Dict[str, Any]:
        now = cur or self._now()
        today_str = now.strftime("%Y-%m-%d")
        dirty = False

        if self._state is None:
            path = self.state_path
            if path.is_file():
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        self._state = raw
                except Exception as exc:
                    logger.warning("Failed to read %s, reinitializing: %s", path, exc)
            if self._state is None:
                self._state = self._default_state(now)
                dirty = True

        state = self._state
        state.setdefault("schema_version", 1)
        try:
            budget = float(state.get("budget_per_slot_thb") or _default_budget_thb())
        except (TypeError, ValueError):
            budget = _default_budget_thb()
            dirty = True
        if budget < _MIN_BUDGET_THB:
            budget = _default_budget_thb()
            dirty = True
        state["budget_per_slot_thb"] = budget
        if state.get("budget_mode") not in ("recommended", "manual"):
            state["budget_mode"] = "recommended"
        state.setdefault("submissions", [])
        state.setdefault("sent_error_keys", [])

        if state.get("daily_date") != today_str:
            self._state = self._default_state(now, budget=budget, budget_mode=str(state.get("budget_mode") or "recommended"))
            state = self._state
            dirty = True

        if dirty:
            _atomic_write_json(self.state_path, state)
        return state

    def _save_state(self) -> None:
        if self._state is not None:
            _atomic_write_json(self.state_path, self._state)

    def _build_ledger(self, cur: datetime) -> Dict[str, Any]:
        return build_entry_ledger(
            now=cur,
            scanner_dir=self._scanner_dir_override,
            positions_ledger_path=self._positions_ledger_override,
            entry_ledger_path=self._entry_ledger_override,
            persist=True,
        )

    def _resolve_effective_budget(
        self,
        state: Dict[str, Any],
        ledger: Optional[Dict[str, Any]] = None,
    ) -> Tuple[float, str, Optional[int], Optional[Dict[str, Any]], int]:
        quota = (ledger or {}).get("quota") or {}
        cap_slots = int(quota.get("cap_unique_tickers") or 7)
        eq_snap = self.get_portfolio_equity_snapshot()
        raw_net_eq = eq_snap.get("total_net_equity") if eq_snap else None
        res_cash = self._reserved_broker_cash()
        transit_cash = self._in_transit_broker_cash()
        net_eq = (
            max(0.0, float(raw_net_eq) - res_cash["total"] + float(transit_cash["total"]))
            if raw_net_eq is not None
            else None
        )
        rec_budget = compute_recommended_slot_budget(net_eq, cap_slots=cap_slots)
        mode = str(state.get("budget_mode") or "recommended").lower()
        if mode not in ("recommended", "manual"):
            mode = "recommended"
        if mode == "recommended" and rec_budget is not None:
            return float(rec_budget), mode, rec_budget, eq_snap, cap_slots
        return float(state["budget_per_slot_thb"]), mode, rec_budget, eq_snap, cap_slots

    def save_config(
        self,
        budget_per_slot_thb: Optional[float] = None,
        *,
        use_recommended: bool = False,
    ) -> Dict[str, Any]:
        cur = self._now()
        state = self._load_state(cur)
        if use_recommended:
            ledger = self._build_ledger(cur)
            cap_slots = int((ledger.get("quota") or {}).get("cap_unique_tickers") or 7)
            eq_snap = self.get_portfolio_equity_snapshot()
            raw_net_eq = eq_snap.get("total_net_equity") if eq_snap else None
            res_cash = self._reserved_broker_cash()
            net_eq = (
                max(0.0, float(raw_net_eq) - res_cash["total"])
                if raw_net_eq is not None
                else None
            )
            rec_budget = compute_recommended_slot_budget(net_eq, cap_slots=cap_slots)
            state["budget_mode"] = "recommended"
            if rec_budget is not None:
                state["budget_per_slot_thb"] = float(rec_budget)
            elif budget_per_slot_thb is not None:
                val = float(budget_per_slot_thb)
                if val < _MIN_BUDGET_THB or val > _MAX_BUDGET_THB:
                    raise SuggestEntryError(
                        422,
                        "E_BAD_BUDGET",
                        f"งบต่อ 1 ไม้ต้องอยู่ระหว่าง ฿{_MIN_BUDGET_THB:,.0f} – ฿{_MAX_BUDGET_THB:,.0f}",
                    )
                state["budget_per_slot_thb"] = round(val, 2)
            state["updated_at"] = cur.isoformat(timespec="seconds")
            self._save_state()
            return {
                "ok": True,
                "budget_mode": "recommended",
                "budget_per_slot_thb": float(state["budget_per_slot_thb"]),
                "recommended_budget_thb": rec_budget,
                "updated_at": state["updated_at"],
            }

        try:
            val = float(budget_per_slot_thb)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise SuggestEntryError(422, "E_BAD_BUDGET", "กรุณาระบุงบต่อ 1 ไม้เป็นตัวเลขที่ถูกต้อง") from exc
        if val < _MIN_BUDGET_THB or val > _MAX_BUDGET_THB:
            raise SuggestEntryError(
                422,
                "E_BAD_BUDGET",
                f"งบต่อ 1 ไม้ต้องอยู่ระหว่าง ฿{_MIN_BUDGET_THB:,.0f} – ฿{_MAX_BUDGET_THB:,.0f}",
            )
        state["budget_mode"] = "manual"
        state["budget_per_slot_thb"] = round(val, 2)
        state["updated_at"] = cur.isoformat(timespec="seconds")
        self._save_state()
        return {
            "ok": True,
            "budget_mode": "manual",
            "budget_per_slot_thb": state["budget_per_slot_thb"],
            "updated_at": state["updated_at"],
        }

    def _today_submitted_entries(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """Count today's successful/dry-run Suggest Entry submissions by side and ticker."""
        by_side = {"LONG": set(), "SHORT": set()}
        for sub in state.get("submissions") or []:
            if not isinstance(sub, dict):
                continue
            if sub.get("status") not in ("EXECUTED", "DRY_RUN"):
                continue
            sym = str(sub.get("symbol") or "").strip().upper()
            side = str(sub.get("side") or "").strip().upper()
            if sym and side in by_side:
                by_side[side].add(sym)
        return {
            "long_symbols": by_side["LONG"],
            "short_symbols": by_side["SHORT"],
            "total_count": len(by_side["LONG"]) + len(by_side["SHORT"]),
        }

    def get_hub_summary(self) -> Dict[str, Any]:
        """Fast local-only summary for Tab Trade split view (no CDP calls)."""
        cur = self._now()
        today_str = cur.strftime("%Y-%m-%d")
        is_holiday, holiday_name, _cal_err = runbook_exit_service._read_holiday_info(today_str)
        phase = classify_market_phase(cur, holiday_name=holiday_name)
        is_trading_day = phase not in ("WEEKEND", "HOLIDAY")
        day_status = market_day_status(cur)
        weekday = cur.weekday()
        if is_trading_day:
            day_type = "TRADING_DAY"
            day_label_th = "วันทำการตลาด SET"
            day_label_en = "SET Trading Day"
            closed_reason = None
            closed_reason_en = None
        elif is_holiday:
            day_type = "MARKET_HOLIDAY"
            closed_reason = f"วันหยุดตลาด SET ({holiday_name})" if holiday_name else "วันหยุดตลาด SET"
            closed_reason_en = f"SET Market Holiday ({holiday_name})" if holiday_name else "SET Market Holiday"
            day_label_th = closed_reason
            day_label_en = closed_reason_en
        elif weekday == 5:
            day_type = "SATURDAY"
            closed_reason = "วันเสาร์ · ตลาดปิด"
            closed_reason_en = "Saturday · Market Closed"
            day_label_th = "วันเสาร์ (รอบรายสัปดาห์)"
            day_label_en = "Saturday (Weekly Cycle)"
        else:
            day_type = "SUNDAY"
            closed_reason = "วันอาทิตย์ · ตลาดปิด"
            closed_reason_en = "Sunday · Market Closed"
            day_label_th = "วันอาทิตย์ (ตลาดปิด)"
            day_label_en = "Sunday (Market Closed)"

        state = self._load_state(cur)
        ledger = self._build_ledger(cur)
        exit_summary = extract_managed_exit_summary(
            positions_ledger_path=self._positions_ledger_override,
            now=cur,
        )
        rb_schedule = runbook_exit_service.get_schedule_snapshot(cur)

        quota = ledger.get("quota") or {}
        eff_long = int(quota.get("effective_long") or 0)
        eff_short = int(quota.get("effective_short") or 0)
        eff_total = int(quota.get("effective_total") or 0)
        free_slots = int(quota.get("free_slots") or 0)
        submitted = self._today_submitted_entries(state)
        is_hold_cash = int(quota.get("model_long") or 0) == 0 and int(quota.get("model_short") or 0) == 0

        caps = _compute_quota_caps(
            eff_long=eff_long,
            eff_short=eff_short,
            eff_total=eff_total,
            used_long=len(submitted["long_symbols"]),
            used_short=len(submitted["short_symbols"]),
            used_total=submitted["total_count"],
            free_slots=free_slots,
            is_hold_cash=is_hold_cash,
            override_quota=False,
        )

        sched_label, sched_tone = _describe_exit_schedule(rb_schedule)
        pools = ledger.get("pools") or {}
        candidate_sides: Dict[str, str] = {}
        for c in (pools.get("long_top8") or []):
            t = str(c.get("ticker") or "").strip().upper()
            if t and t not in candidate_sides:
                candidate_sides[t] = "LONG"
        for c in (pools.get("short_top8") or []):
            t = str(c.get("ticker") or "").strip().upper()
            if t:
                candidate_sides[t] = "SHORT"

        sizing_ref = dict(ledger.get("sizing_reference") or {})
        eff_budget, budget_mode, rec_budget, eq_snap, cap_slots = self._resolve_effective_budget(state, ledger)
        net_eq = eq_snap.get("total_net_equity") if eq_snap else None
        sizing_ref["net_equity_thb"] = net_eq
        sizing_ref["net_equity_as_of"] = eq_snap.get("as_of") if eq_snap else None
        sizing_ref["net_equity_partial"] = bool(eq_snap.get("partial")) if eq_snap else None
        sizing_ref["selected_accounts"] = eq_snap.get("accounts") if eq_snap else []
        sizing_ref["recommended_slots"] = cap_slots
        sizing_ref["recommended_budget_thb"] = rec_budget

        res_by_key = self._reserved_broker_cash()
        transit_by_key = self._in_transit_broker_cash()
        sizing_ref["reserved_withdrawal_broker_thb"] = res_by_key["total"]
        sizing_ref["in_transit_broker_thb"] = transit_by_key["total"]
        sizing_ref["in_transit_broker_items"] = transit_by_key["items"]
        routing = account_routing.get_account_routing()
        short_route = (str(routing.get("short_broker") or "kss"), str(routing.get("short_account") or "margin"))
        long_route = (str(routing.get("long_broker") or "lib"), str(routing.get("long_account") or "cash"))
        account_power = _build_account_power(
            eq_snap.get("accounts") if eq_snap else [],
            short_route=short_route,
            long_route=long_route,
            budget_thb=eff_budget,
            as_of=eq_snap.get("as_of") if eq_snap else None,
            reserved_by_key=res_by_key,
            in_transit_by_key=transit_by_key,
        )

        return {
            "daily_date": today_str,
            "now_bkk": cur.strftime("%H:%M:%S"),
            "market_phase": phase,
            "is_holiday": is_holiday,
            "holiday_name": holiday_name,
            "is_trading_day": is_trading_day,
            "day_type": day_type,
            "day_label_th": day_label_th,
            "day_label_en": day_label_en,
            "closed_reason": closed_reason,
            "closed_reason_en": closed_reason_en,
            "next_trading_day": day_status.get("next_trading_day"),
            "next_trading_day_label": day_status.get("next_trading_day_label"),
            "next_trading_day_label_en": day_status.get("next_trading_day_label_en"),
            "today_label_th": format_thai_short_date(cur),
            "today_label_en": format_en_short_date(cur),
            "dry_run": _is_dry_mode(),
            "kill_switch": kill_switch_service.get_status(),
            "trading_rules": trading_rules.get_rules(),
            "auto_exit": {
                **exit_summary,
                "schedule": rb_schedule,
                "schedule_status_label": sched_label,
                "schedule_status_tone": sched_tone,
            },
            "suggest_entry": {
                "ledger_available": bool(ledger.get("ledger_available")),
                "as_of": ledger.get("as_of"),
                "is_today": bool(ledger.get("is_today")),
                "error": ledger.get("error"),
                "budget_per_slot_thb": eff_budget,
                "budget_mode": budget_mode,
                "candidate_sides": candidate_sides,
                "regime": ledger.get("regime") or {},
                "quota": {**quota, **caps},
                "sizing_reference": sizing_ref,
                "account_power": account_power,
                "is_hold_cash": is_hold_cash,
                "today_submitted_count": submitted["total_count"],
                "remaining_long": caps["remaining_long"],
                "remaining_short": caps["remaining_short"],
                "remaining_total": caps["remaining_total"],
                "max_selectable_long": caps["max_selectable_long"],
                "max_selectable_short": caps["max_selectable_short"],
                "max_selectable_total": caps["max_selectable_total"],
                "overselect_buffer": caps["overselect_buffer"],
            },
        }

    @staticmethod
    def _extract_live_broker_state(
        port_snap: Dict[str, Any],
        ord_snap: Dict[str, Any],
        broker: str,
        account: Optional[str] = None,
        reserved_thb: float = 0.0,
    ) -> Dict[str, Any]:
        port_b = ((port_snap or {}).get("brokers") or {}).get(broker) or {}
        ord_b = ((ord_snap or {}).get("brokers") or {}).get(broker) or {}
        acct_entry: Optional[Dict[str, Any]] = None
        if account:
            target_key = _account_key(broker, account)
            for a in (port_snap or {}).get("accounts") or []:
                if isinstance(a, dict) and _infer_account_key(a) == target_key:
                    acct_entry = a
                    break
        src_port = acct_entry if acct_entry is not None else port_b
        available = bool(src_port.get("available")) and bool(ord_b.get("available"))
        error = src_port.get("error") or port_b.get("error") or ord_b.get("error")

        held_symbols = {
            str(r.get("symbol") or "").strip().upper()
            for r in (src_port.get("rows") or [])
            if int(r.get("volume") or 0) > 0 and str(r.get("symbol") or "").strip()
        }

        res_val = max(0.0, float(reserved_thb or 0.0))
        is_margin = (str(account or "").strip().lower() == "margin") or (src_port.get("excess_equity") is not None)
        raw_line_orig = _to_float_or_none(src_port.get("line_available"))
        raw_cash_orig = _to_float_or_none(src_port.get("cash_balance"))
        raw_ee_orig = _to_float_or_none(src_port.get("excess_equity"))
        line_deduct = (res_val / SHORT_DEFAULT_IM_RATE) if is_margin else res_val
        raw_line = round(max(0.0, raw_line_orig - line_deduct), 2) if raw_line_orig is not None else None
        raw_cash = round(max(0.0, raw_cash_orig - res_val), 2) if raw_cash_orig is not None else None
        raw_ee = round(max(0.0, raw_ee_orig - res_val), 2) if raw_ee_orig is not None else None
        line_val = raw_line if raw_line is not None else raw_cash

        entry_orders_by_side: Dict[str, set[str]] = {"LONG": set(), "SHORT": set()}
        for o in (ord_snap or {}).get("orders") or []:
            if str(o.get("broker") or "").strip().lower() != broker:
                continue
            side = str(o.get("side") or "").strip().upper()
            sym = str(o.get("symbol") or "").strip().upper()
            if not sym:
                continue
            if side == "BUY":
                entry_orders_by_side["LONG"].add(sym)
            elif side in ("SHORT", "OPEN_SHORT"):
                entry_orders_by_side["SHORT"].add(sym)

        return {
            "available": available,
            "error": error,
            "line_available": line_val,
            "raw_line_available": raw_line,
            "cash_balance": raw_cash,
            "excess_equity": raw_ee,
            "held_symbols": held_symbols,
            "entry_orders_by_side": entry_orders_by_side,
        }

    @staticmethod
    def _build_candidate_row(
        cand: Dict[str, Any],
        *,
        route_broker: str,
        route_account: str,
        broker_ready: bool,
        broker_state: Dict[str, Any],
        quote_data: Dict[str, Any],
        sbl_data: Dict[str, Any],
        budget_thb: float,
        ledger_is_today: bool,
        allow_stale: bool,
        kill_active: bool,
        is_hold_cash: bool,
        override_hold_cash: bool = False,
        override_quota: bool = False,
        remaining_for_side: int = 0,
        max_selectable_for_side: Optional[int] = None,
        eff_for_side: int = 0,
        submitted_today: set[str] = frozenset(),  # type: ignore[assignment]
        free_slots: int = 0,
        sizing_reference: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        ticker = cand["ticker"]
        side = cand["side"]  # "LONG" | "SHORT"
        order_side = "BUY" if side == "LONG" else "SHORT"
        high_atr = bool(cand.get("atr20_pct") is not None and float(cand["atr20_pct"]) >= 2.0)

        if not broker_ready:
            quote_data = {"available": False, "error": broker_state.get("error") or f"Session {route_broker.upper()} ไม่พร้อม"}

        quote_ok = bool(quote_data.get("available"))
        raw_last_px = quote_data.get("last")
        prior_close = quote_data.get("prior_close")
        last_is_prior = bool(raw_last_px is None and prior_close is not None and float(prior_close) > 0)
        last_px = (
            float(raw_last_px)
            if raw_last_px is not None
            else (float(prior_close) if last_is_prior else None)
        )
        bid_1 = quote_data.get("bid_1")
        offer_1 = quote_data.get("offer_1")

        live_pct: Optional[float] = None
        if last_px is not None and prior_close is not None and float(prior_close) > 0:
            live_pct = round((float(last_px) - float(prior_close)) / float(prior_close) * 100.0, 2)

        open_plan = quote_data.get("open_plan") if isinstance(quote_data.get("open_plan"), dict) else {}
        lure_plan = quote_data.get("lure_plan") if isinstance(quote_data.get("lure_plan"), dict) else {}
        match_plan = quote_data.get("match_plan") if isinstance(quote_data.get("match_plan"), dict) else {}
        lure_px = (
            float(open_plan["price"])
            if side == "SHORT" and open_plan.get("ok") and open_plan.get("price")
            else float(lure_plan["price"]) if lure_plan.get("ok") and lure_plan.get("price") else None
        )
        open_uptick = (
            int(quote_data["short_open_uptick_ticks"])
            if quote_data.get("short_open_uptick_ticks") is not None
            else 0
        )
        can_match = (
            (side == "LONG" or (open_uptick == 0 and bool(quote_data.get("match_allowed"))))
            and match_plan.get("ok")
            and match_plan.get("price")
        )
        match_px = float(match_plan["price"]) if can_match else None

        sizing = compute_candidate_sizing(budget_thb, cand.get("pool_score"), sizing_reference)
        ref_px = lure_px or (float(last_px) if last_px else None) or cand.get("close")
        line_avail = broker_state.get("line_available")
        slot_budget = float(sizing["effective_budget_thb"])
        effective_budget = min(slot_budget, line_avail) if (line_avail is not None and line_avail >= 0) else slot_budget
        planned_shares = (
            int((effective_budget / float(ref_px)) // 100) * 100
            if ref_px and float(ref_px) > 0
            else 0
        )
        planned_value = round(planned_shares * float(ref_px), 2) if (planned_shares > 0 and ref_px) else 0.0

        sbl_avail: Optional[int] = None
        sbl_im_pct: Optional[int] = None
        if side == "SHORT":
            raw_avail = sbl_data.get("available_qty")
            if raw_avail is None:
                raw_avail = sbl_data.get("available_vol")
            if raw_avail is not None:
                sbl_avail = int(raw_avail)
            elif not sbl_data.get("error"):
                sbl_avail = cand.get("sbl_vol")
            risk_dict = sbl_data.get("risk") if isinstance(sbl_data.get("risk"), dict) else {}
            raw_im = risk_dict.get("initial_margin_pct")
            if raw_im is None:
                raw_im = sbl_data.get("initial_margin_pct")
            if raw_im is None:
                raw_im = cand.get("sbl_im_pct")
            try:
                im_val = int(round(float(raw_im))) if raw_im is not None else 50
                sbl_im_pct = im_val if im_val > 0 else 50
            except (TypeError, ValueError):
                sbl_im_pct = 50
        xd_risk = bool((sbl_data.get("xd_risk") or {}).get("xd_risk")) if side == "SHORT" else False
        xd_reason = str((sbl_data.get("xd_risk") or {}).get("reason") or "") if xd_risk else None

        ee_avail = _to_float_or_none(broker_state.get("excess_equity"))
        im_rate = (float(sbl_im_pct) / 100.0) if (side == "SHORT" and sbl_im_pct) else SHORT_DEFAULT_IM_RATE
        ee_required_thb: Optional[float] = (
            round(planned_value * im_rate, 2) if (side == "SHORT" and planned_value > 0) else None
        )
        im_max_lots: Optional[int] = (
            max(0, int(max(0.0, ee_avail) // ee_required_thb))
            if (side == "SHORT" and ee_avail is not None and ee_required_thb and ee_required_thb > 0)
            else None
        )

        price_signal_met = (
            live_pct is not None
            and ((side == "SHORT" and live_pct >= 0.0) or (side == "LONG" and live_pct <= 0.0))
        )

        is_held = bool(cand.get("already_held")) or (ticker in (broker_state.get("held_symbols") or set()))
        ordered_today = (ticker in submitted_today) or (
            ticker in ((broker_state.get("entry_orders_by_side") or {}).get(side) or set())
        )

        override_active = bool(override_quota or override_hold_cash)
        side_cap = max_selectable_for_side if max_selectable_for_side is not None else remaining_for_side
        reason_code: Optional[str] = None
        reason_text: Optional[str] = None
        if kill_active:
            reason_code, reason_text = "KILL_SWITCH", "Kill-Switch เปิดอยู่"
        elif not ledger_is_today and not allow_stale:
            reason_code, reason_text = "STALE_LEDGER", "ข้อมูล Report ไม่ใช่วันนี้"
        elif is_hold_cash and not override_active:
            reason_code, reason_text = "HOLD_CASH_LOCKED", "โหมด Hold Cash (0L:0S)"
        elif not override_active and side_cap <= 0:
            reason_code = "QUOTA_FULL"
            reason_text = (
                f"เลือกครบเพดานโควตาสำรอง (+{QUOTA_OVERSELECT_BUFFER}) แล้ว"
                if eff_for_side > 0
                else "โควตาฝั่งนี้ครบแล้ว"
            )
        elif not broker_ready or not broker_state.get("available"):
            reason_code = "BROKER_UNAVAILABLE"
            reason_text = str(broker_state.get("error") or f"Session {route_broker.upper()} ไม่พร้อม")
        elif is_held:
            reason_code, reason_text = "ALREADY_HELD", "ถืออยู่แล้วในพอร์ต"
        elif ordered_today:
            reason_code, reason_text = "ORDERED_TODAY", "มีคำสั่งเข้าวันนี้แล้ว"
        elif not quote_ok or live_pct is None or lure_px is None:
            reason_code = "QUOTE_UNAVAILABLE"
            reason_text = str(quote_data.get("error") or lure_plan.get("reason") or "อ่านราคาสดไม่ได้")
        elif not price_signal_met:
            cond_txt = ">= 0%" if side == "SHORT" else "<= 0%"
            reason_code = "PCT_NOT_MET"
            reason_text = f"%Change {live_pct:+.2f}% ยังไม่เข้าเกณฑ์ ({cond_txt})"
        elif side == "SHORT" and ee_avail is not None and ee_avail <= 0:
            reason_code = "INSUFFICIENT_EE"
            reason_text = f"ค่า EE คงเหลือ ฿{ee_avail:,.0f} ≤ 0 (เปิด Short เพิ่มไม่ได้)"
        elif (
            side == "SHORT"
            and ee_avail is not None
            and ref_px
            and ee_avail < (100 * float(ref_px) * im_rate)
        ):
            reason_code = "INSUFFICIENT_EE"
            reason_text = f"ค่า EE คงเหลือ ฿{ee_avail:,.0f} ไม่พอ IM {sbl_im_pct or 50}% ขั้นต่ำ 100 หุ้น"
        elif line_avail is not None and line_avail < (100 * float(ref_px or 0)):
            reason_code = "INSUFFICIENT_LINE"
            reason_text = f"วงเงิน {route_broker.upper()} คงเหลือ ฿{line_avail:,.0f} ไม่พอ"
        elif planned_shares < 100:
            reason_code = "ODD_LOT"
            reason_text = f"งบคำนวณได้ {planned_shares} หุ้น (< 100)"
        elif side == "SHORT" and xd_risk:
            reason_code = "XD_RISK"
            reason_text = xd_reason or "ติดเครื่องหมาย XD/XR ห้ามยืม"
        elif side == "SHORT" and (sbl_avail is None or int(sbl_avail) < planned_shares):
            avail_txt = f"{int(sbl_avail):,}" if sbl_avail is not None else "0"
            reason_code = "SBL_INSUFFICIENT"
            reason_text = f"คลัง SBL เหลือ {avail_txt} หุ้น (ไม่พอ {planned_shares:,})"

        selectable = reason_code is None
        return {
            "rank": cand["rank"],
            "ticker": ticker,
            "side": side,
            "order_side": order_side,
            "broker": route_broker,
            "account": route_account,
            "origin_pool": cand.get("origin_pool"),
            "pool_score": cand.get("pool_score"),
            "report_close": cand.get("close"),
            "report_pct_change": cand.get("report_pct_change"),
            "atr20_pct": cand.get("atr20_pct"),
            "atr_range_str": cand.get("atr_range_str"),
            "high_atr_warning": high_atr,
            "prob_pct": cand.get("prob_pct"),
            "last": last_px,
            "last_is_prior": last_is_prior,
            "prior_close": prior_close,
            "bid_1": bid_1,
            "offer_1": offer_1,
            "live_pct_change": live_pct,
            "price_signal_met": price_signal_met,
            "lure_price": lure_px,
            "match_price": match_px,
            "match_allowed": match_px is not None,
            "edge_tier": sizing["edge_tier"],
            "edge_tier_label": sizing["edge_tier_label"],
            "base_multiplier": sizing["base_multiplier"],
            "house_money_multiplier": sizing["house_money_multiplier"],
            "effective_multiplier": sizing["effective_multiplier"],
            "effective_budget_thb": sizing["effective_budget_thb"],
            "planned_shares": planned_shares,
            "planned_value": planned_value,
            "sbl_available_vol": sbl_avail,
            "sbl_im_pct": sbl_im_pct if side == "SHORT" else cand.get("sbl_im_pct"),
            "ee_required_thb": ee_required_thb,
            "im_max_lots": im_max_lots,
            "xd_risk": xd_risk,
            "already_held": is_held,
            "ordered_today": ordered_today,
            "selectable": selectable,
            "disabled_reason_code": reason_code,
            "disabled_reason": reason_text,
        }

    @staticmethod
    def _assemble_poll_response(
        *,
        cur: datetime,
        today_str: str,
        phase: str,
        is_holiday: bool,
        holiday_name: Optional[str],
        is_trading_day: bool,
        is_dry: bool,
        budget_thb: float,
        ledger: Dict[str, Any],
        allow_stale: bool,
        override_hold_cash: bool = False,
        override_quota: bool = False,
        kill_active: bool,
        active_sides: List[str],
        long_route: Tuple[str, str],
        short_route: Tuple[str, str],
        ready_set: set[str],
        broker_states: Dict[str, Dict[str, Any]],
        side_broker_states: Optional[Dict[str, Dict[str, Any]]] = None,
        live_accounts: Optional[List[Dict[str, Any]]] = None,
        power_as_of: Optional[str] = None,
        reserved_by_key: Optional[Dict[str, float]] = None,
        in_transit_by_key: Optional[Dict[str, Any]] = None,
        submitted: Dict[str, Any],
        quotes_by_side: Dict[str, Dict[str, Dict[str, Any]]],
        sbl_by_sym: Dict[str, Dict[str, Any]],
    ) -> Dict[str, Any]:
        override_active = bool(override_quota or override_hold_cash)
        quota = ledger.get("quota") or {}
        model_long = int(quota.get("model_long") or 0)
        model_short = int(quota.get("model_short") or 0)
        free_slots = int(quota.get("free_slots") or 0)
        eff_long = int(quota.get("effective_long") or 0)
        eff_short = int(quota.get("effective_short") or 0)
        eff_total = int(quota.get("effective_total") or 0)
        is_hold_cash = model_long == 0 and model_short == 0
        pools = ledger.get("pools") or {}

        live_ord_short: set[str] = set()
        live_ord_long: set[str] = set()
        for bs in broker_states.values():
            live_ord_short |= bs["entry_orders_by_side"]["SHORT"]
            live_ord_long |= bs["entry_orders_by_side"]["LONG"]
        used_short = submitted["short_symbols"] | live_ord_short
        used_long = submitted["long_symbols"] | live_ord_long
        used_total = len(used_short) + len(used_long)

        caps = _compute_quota_caps(
            eff_long=eff_long,
            eff_short=eff_short,
            eff_total=eff_total,
            used_long=len(used_long),
            used_short=len(used_short),
            used_total=used_total,
            free_slots=free_slots,
            is_hold_cash=is_hold_cash,
            override_quota=override_active,
        )

        probed: List[Dict[str, Any]] = []
        for s in active_sides:
            pool_rows = pools.get("short_top8" if s == "SHORT" else "long_top8") or []
            r_broker, r_account = short_route if s == "SHORT" else long_route
            b_state = (side_broker_states or {}).get(s) or broker_states[r_broker]
            rem_side = caps["remaining_short"] if s == "SHORT" else caps["remaining_long"]
            max_sel_side = caps["max_selectable_short"] if s == "SHORT" else caps["max_selectable_long"]
            eff_side = eff_short if s == "SHORT" else eff_long
            sub_side = submitted["short_symbols"] if s == "SHORT" else submitted["long_symbols"]
            side_quotes = quotes_by_side.get(s) or {}
            for cand in pool_rows:
                sym = cand["ticker"]
                probed.append(
                    SuggestEntryService._build_candidate_row(
                        cand,
                        route_broker=r_broker,
                        route_account=r_account,
                        broker_ready=r_broker in ready_set,
                        broker_state=b_state,
                        quote_data=side_quotes.get(sym) or {"available": False, "error": "ไม่มีข้อมูล quote"},
                        sbl_data=sbl_by_sym.get(sym) or {} if s == "SHORT" else {},
                        budget_thb=budget_thb,
                        ledger_is_today=bool(ledger.get("is_today")),
                        allow_stale=allow_stale,
                        kill_active=kill_active,
                        is_hold_cash=is_hold_cash,
                        override_hold_cash=override_active,
                        override_quota=override_active,
                        remaining_for_side=rem_side,
                        max_selectable_for_side=max_sel_side,
                        eff_for_side=eff_side,
                        submitted_today=sub_side,
                        free_slots=free_slots,
                        sizing_reference=ledger.get("sizing_reference") or {},
                    )
                )

        def _sort_key(row: Dict[str, Any]) -> Tuple[int, float, int]:
            if row["selectable"]:
                pct = float(row.get("live_pct_change") or 0.0)
                strength = -pct if row["side"] == "SHORT" else pct
                return (0, strength, int(row.get("rank") or 99))
            side_order = 0 if row["side"] == "SHORT" else 1
            return (1 + side_order, 0.0, int(row.get("rank") or 99))

        probed.sort(key=_sort_key)

        account_power = _build_account_power(
            live_accounts,
            short_route=short_route,
            long_route=long_route,
            budget_thb=budget_thb,
            as_of=power_as_of or cur.strftime("%H:%M:%S"),
            reserved_by_key=reserved_by_key,
            in_transit_by_key=in_transit_by_key,
        )

        return {
            "ledger_available": True,
            "error": None,
            "daily_date": today_str,
            "now_bkk": cur.strftime("%H:%M:%S"),
            "as_of": ledger.get("as_of"),
            "is_today": bool(ledger.get("is_today")),
            "allow_stale": bool(allow_stale),
            "market_phase": phase,
            "is_holiday": is_holiday,
            "holiday_name": holiday_name,
            "is_trading_day": is_trading_day,
            "dry_run": is_dry,
            "kill_switch": kill_switch_service.get_status(),
            "budget_per_slot_thb": budget_thb,
            "is_hold_cash": is_hold_cash,
            "override_hold_cash": override_active,
            "override_quota": override_active,
            "regime": ledger.get("regime") or {},
            "quota": {
                **quota,
                **caps,
                "used_today": used_total,
            },
            "sizing_reference": ledger.get("sizing_reference") or {},
            "account_power": account_power,
            "active_sides": active_sides,
            "brokers": {
                b: {
                    "ready": b in ready_set,
                    "available": bs["available"],
                    "line_available": bs["line_available"],
                    "cash_balance": bs.get("cash_balance"),
                    "excess_equity": bs.get("excess_equity"),
                    "error": bs["error"],
                }
                for b, bs in broker_states.items()
            },
            "candidates": probed,
            "selectable_count": sum(1 for r in probed if r["selectable"]),
        }

    async def _fetch_batch_quotes_for_sides(
        self,
        *,
        active_sides: List[str],
        pools: Dict[str, Any],
        ready_set: set[str],
        long_route: Tuple[str, str],
        short_route: Tuple[str, str],
    ) -> Dict[str, Dict[str, Dict[str, Any]]]:
        """Fetch quotes in 1 batch per active side (instead of N separate CDP calls)."""
        tasks: Dict[str, Any] = {}
        for s in active_sides:
            r_broker = short_route[0] if s == "SHORT" else long_route[0]
            if r_broker not in ready_set:
                continue
            pool_rows = pools.get("short_top8" if s == "SHORT" else "long_top8") or []
            syms = [str(c.get("ticker") or "").upper() for c in pool_rows if c.get("ticker")]
            if syms:
                order_side = "SHORT" if s == "SHORT" else "BUY"
                tasks[s] = trading_facade.fetch_batch_nego_quotes(r_broker, syms, side=order_side)

        if not tasks:
            return {}
        keys = list(tasks.keys())
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)
        out: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for k, res in zip(keys, results):
            if isinstance(res, dict):
                out[k] = res
            else:
                out[k] = {}
        return out

    async def _fetch_sbl_for_short_pool(
        self,
        *,
        active_sides: List[str],
        pools: Dict[str, Any],
        short_broker: str,
        ready_set: set[str],
    ) -> Dict[str, Dict[str, Any]]:
        if "SHORT" not in active_sides or short_broker not in ready_set:
            return {}
        pool_rows = pools.get("short_top8") or []
        syms = [str(c.get("ticker") or "").upper() for c in pool_rows if c.get("ticker")]
        if not syms:
            return {}
        results = await asyncio.gather(
            *[trading_facade.fetch_sbl_pool_quote(sym) for sym in syms],
            return_exceptions=True,
        )
        out: Dict[str, Dict[str, Any]] = {}
        for sym, res in zip(syms, results):
            out[sym] = res if isinstance(res, dict) else {"error": str(res)}
        return out

    async def _fetch_sbl_cache_only_for_short_pool(
        self,
        *,
        active_sides: List[str],
        pools: Dict[str, Any],
    ) -> Dict[str, Dict[str, Any]]:
        """Cache-only SBL + XD check (<5ms, zero browser scraping) for piggyback schedule checks."""
        if "SHORT" not in active_sides:
            return {}
        pool_rows = pools.get("short_top8") or []
        syms = [str(c.get("ticker") or "").upper() for c in pool_rows if c.get("ticker")]
        if not syms:
            return {}

        from app.brokers.krungsri.sbl_realtime_driver import krungsri_sbl_driver
        from app.services.sbl_intelligence_service import sbl_intelligence_service

        out: Dict[str, Dict[str, Any]] = {}
        for sym in syms:
            entry: Dict[str, Any] = {"cache_only": True, "xd_risk": {"xd_risk": False}}
            try:
                risk = krungsri_sbl_driver.check_symbol_risk(sym) or {}
                verdict = str(risk.get("verdict") or "")
                entry["risk"] = risk
                if verdict not in ("CACHE_MISS", "CACHE_STALE"):
                    entry["available_qty"] = 0 if risk.get("is_blocked") else int(risk.get("available_qty") or 0)
                xd_res = await sbl_intelligence_service.check_xd_risk(sym)
                if isinstance(xd_res, dict):
                    entry["xd_risk"] = xd_res
            except Exception as exc:
                logger.debug("[SuggestEntry] SBL cache check skipped for %s: %s", sym, exc)
            out[sym] = entry
        return out

    @staticmethod
    async def _fetch_live_snapshots_for_routes(
        snap_brokers: List[str],
        short_route: Tuple[str, str],
        long_route: Tuple[str, str],
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Fetch live portfolio+orders; request broker='all' if KSS routes span both Margin & Cash."""
        if (
            len(snap_brokers) == 1
            and snap_brokers[0] == "kss"
            and short_route[0] == "kss"
            and long_route[0] == "kss"
            and short_route[1] != long_route[1]
        ):
            port_res, ord_res = await asyncio.gather(
                trading_facade.fetch_portfolio_overview(broker="all"),
                trading_facade.fetch_orders_overview(broker="kss"),
                return_exceptions=True,
            )
            port_snap: Dict[str, Any] = port_res if isinstance(port_res, dict) else {"brokers": {"kss": {"available": False, "error": str(port_res)}}}
            ord_snap: Dict[str, Any] = ord_res if isinstance(ord_res, dict) else {"brokers": {"kss": {"available": False, "error": str(ord_res)}}, "orders": []}
            return port_snap, ord_snap
        return await runbook_exit_service._fetch_live_snapshots(snap_brokers)

    @staticmethod
    def _collect_live_accounts(
        port_snap: Optional[Dict[str, Any]],
        *,
        short_route: Tuple[str, str],
        long_route: Tuple[str, str],
        ready_set: set[str],
        broker_errors: Dict[str, str],
    ) -> List[Dict[str, Any]]:
        raw_accounts = list((port_snap or {}).get("accounts") or [])
        by_key: Dict[str, Dict[str, Any]] = {}
        for acc in raw_accounts:
            if isinstance(acc, dict):
                k = _infer_account_key(acc)
                if k:
                    by_key[k] = acc

        if not by_key:
            port_brokers = (port_snap or {}).get("brokers") or {}
            for rb, ra in (short_route, long_route):
                k = _account_key(rb, ra)
                if k in by_key:
                    continue
                pb = port_brokers.get(rb)
                if isinstance(pb, dict):
                    by_key[k] = {
                        "key": k,
                        "broker": rb,
                        "label": _route_label(rb, ra),
                        "account_no": pb.get("account_no"),
                        "account_type": pb.get("account_type") or ("CREDIT_BALANCE" if ra == "margin" else "CASH_BALANCE"),
                        "available": bool(pb.get("available")),
                        "error": pb.get("error"),
                        "excess_equity": pb.get("excess_equity"),
                        "line_available": pb.get("line_available"),
                        "cash_balance": pb.get("cash_balance"),
                        "net_equity": pb.get("net_equity"),
                    }

        for rb, ra in (short_route, long_route):
            k = _account_key(rb, ra)
            if k not in by_key:
                err_msg = None if rb in ready_set else (broker_errors.get(rb) or f"Session {rb.upper()} ไม่พร้อม")
                by_key[k] = {
                    "key": k,
                    "broker": rb,
                    "label": _route_label(rb, ra),
                    "account_no": None,
                    "account_type": "CREDIT_BALANCE" if ra == "margin" else "CASH_BALANCE",
                    "available": False,
                    "error": err_msg,
                    "excess_equity": None,
                    "line_available": None,
                    "cash_balance": None,
                    "net_equity": None,
                }
        return list(by_key.values())

    async def poll_candidates(
        self,
        *,
        allow_stale: bool = False,
        override_hold_cash: bool = False,
        override_quota: bool = False,
    ) -> Dict[str, Any]:
        """Run on-demand fast Batch Poll across Top-8 Merge Pool candidates."""
        override_active = bool(override_quota or override_hold_cash)
        cur = self._now()
        today_str = cur.strftime("%Y-%m-%d")
        is_holiday, holiday_name, _cal_err = runbook_exit_service._read_holiday_info(today_str)
        phase = classify_market_phase(cur, holiday_name=holiday_name)
        is_trading_day = phase not in ("WEEKEND", "HOLIDAY")

        state = self._load_state(cur)
        ledger = self._build_ledger(cur)
        budget_thb, _, _, _, _ = self._resolve_effective_budget(state, ledger)
        kill_active = kill_switch_service.is_active()
        is_dry = _is_dry_mode()

        if not ledger.get("ledger_available"):
            return {
                "ledger_available": False,
                "error": ledger.get("error") or "ไม่พบข้อมูล candidates_<DATE>.json",
                "daily_date": today_str,
                "now_bkk": cur.strftime("%H:%M:%S"),
                "market_phase": phase,
                "is_holiday": is_holiday,
                "holiday_name": holiday_name,
                "is_trading_day": is_trading_day,
                "dry_run": is_dry,
                "kill_switch": kill_switch_service.get_status(),
                "budget_per_slot_thb": budget_thb,
                "candidates": [],
            }

        quota = ledger.get("quota") or {}
        model_long = int(quota.get("model_long") or 0)
        model_short = int(quota.get("model_short") or 0)
        is_hold_cash = model_long == 0 and model_short == 0

        submitted = self._today_submitted_entries(state)
        routing = account_routing.get_account_routing()
        long_route = (str(routing.get("long_broker") or "lib"), str(routing.get("long_account") or "cash"))
        short_route = (str(routing.get("short_broker") or "kss"), str(routing.get("short_account") or "margin"))
        pools = ledger.get("pools") or {}

        if is_hold_cash or override_active:
            active_sides = ["SHORT", "LONG"]
        else:
            active_sides = [s for s, q in (("SHORT", model_short), ("LONG", model_long)) if q > 0]

        # Always probe both routed Short and Long brokers so live EE & Cash/Line stay fresh
        needed_brokers = sorted({short_route[0], long_route[0]})
        ready_brokers, broker_errors, _crit = await probe_ready_brokers(needed_brokers)
        ready_set = set(ready_brokers)
        snap_brokers = [b for b in needed_brokers if b in ready_set]

        # Run portfolio+orders, batch quotes, and SBL checks concurrently!
        (port_snap, ord_snap), quotes_by_side, sbl_by_sym = await asyncio.gather(
            self._fetch_live_snapshots_for_routes(snap_brokers, short_route, long_route),
            self._fetch_batch_quotes_for_sides(
                active_sides=active_sides,
                pools=pools,
                ready_set=ready_set,
                long_route=long_route,
                short_route=short_route,
            ),
            self._fetch_sbl_for_short_pool(
                active_sides=active_sides,
                pools=pools,
                short_broker=short_route[0],
                ready_set=ready_set,
            ),
        )

        port_summary = (port_snap or {}).get("summary") or {}
        raw_port_eq = (
            port_summary.get("broker_net_equity")
            if port_summary.get("broker_net_equity") is not None
            else port_summary.get("total_net_equity")
        )
        if raw_port_eq is not None:
            self.record_portfolio_equity_snapshot(
                total_net_equity=raw_port_eq,
                partial=bool(port_summary.get("partial")),
                accounts=port_snap.get("accounts") or [],
            )

        def _offline_state(b: str) -> Dict[str, Any]:
            return {
                "available": False,
                "error": broker_errors.get(b) or f"Session {b.upper()} ไม่พร้อม",
                "line_available": None,
                "raw_line_available": None,
                "cash_balance": None,
                "excess_equity": None,
                "held_symbols": set(),
                "entry_orders_by_side": {"LONG": set(), "SHORT": set()},
            }

        res_by_key = self._reserved_broker_cash()
        short_res = res_by_key.get(_account_key(short_route[0], short_route[1]), 0.0)
        long_res = res_by_key.get(_account_key(long_route[0], long_route[1]), 0.0)

        side_broker_states: Dict[str, Dict[str, Any]] = {
            "SHORT": _offline_state(short_route[0])
            if short_route[0] not in ready_set
            else self._extract_live_broker_state(
                port_snap, ord_snap, short_route[0], account=short_route[1], reserved_thb=short_res
            ),
            "LONG": _offline_state(long_route[0])
            if long_route[0] not in ready_set
            else self._extract_live_broker_state(
                port_snap, ord_snap, long_route[0], account=long_route[1], reserved_thb=long_res
            ),
        }

        broker_states: Dict[str, Dict[str, Any]] = {}
        for b in needed_brokers:
            if b not in ready_set:
                broker_states[b] = _offline_state(b)
            elif b == short_route[0]:
                broker_states[b] = side_broker_states["SHORT"]
            elif b == long_route[0]:
                broker_states[b] = side_broker_states["LONG"]
            else:
                broker_states[b] = self._extract_live_broker_state(port_snap, ord_snap, b)

        live_accounts = self._collect_live_accounts(
            port_snap,
            short_route=short_route,
            long_route=long_route,
            ready_set=ready_set,
            broker_errors=broker_errors,
        )
        power_as_of = cur.strftime("%H:%M:%S")

        self._last_poll_ctx = {
            "ts": time.monotonic(),
            "key": (today_str, bool(allow_stale), override_active),
            "ledger": ledger,
            "active_sides": active_sides,
            "long_route": long_route,
            "short_route": short_route,
            "ready_set": ready_set,
            "broker_states": broker_states,
            "side_broker_states": side_broker_states,
            "live_accounts": live_accounts,
            "power_as_of": power_as_of,
            "sbl_by_sym": sbl_by_sym,
            "is_holiday": is_holiday,
            "holiday_name": holiday_name,
            "is_trading_day": is_trading_day,
        }

        return self._assemble_poll_response(
            cur=cur,
            today_str=today_str,
            phase=phase,
            is_holiday=is_holiday,
            holiday_name=holiday_name,
            is_trading_day=is_trading_day,
            is_dry=is_dry,
            budget_thb=budget_thb,
            ledger=ledger,
            allow_stale=allow_stale,
            override_hold_cash=override_active,
            override_quota=override_active,
            kill_active=kill_active,
            active_sides=active_sides,
            long_route=long_route,
            short_route=short_route,
            ready_set=ready_set,
            broker_states=broker_states,
            side_broker_states=side_broker_states,
            live_accounts=live_accounts,
            power_as_of=power_as_of,
            reserved_by_key=res_by_key,
            in_transit_by_key=self._in_transit_broker_cash(),
            submitted=submitted,
            quotes_by_side=quotes_by_side,
            sbl_by_sym=sbl_by_sym,
        )

    async def check_and_notify_from_schedule(
        self,
        *,
        window_id: str,
        window_label: str,
        source: str = "scheduler",
        cur: Optional[datetime] = None,
        ready_brokers: Optional[List[str]] = None,
        broker_errors: Optional[Dict[str, str]] = None,
        ord_snap: Optional[Dict[str, Any]] = None,
        port_snap: Optional[Dict[str, Any]] = None,
        timeout_s: float = 15.0,
        notify: bool = True,
    ) -> Dict[str, Any]:
        """3-Stage Fast-Funnel piggyback check called at the end of a schedule round."""
        from app.services.line_cli import cards
        from app.services.notification_dispatcher import notification_dispatcher

        t0 = time.monotonic()
        stage0_ms = 0
        stage1_ms: Optional[int] = None
        stage2_ms: Optional[int] = None
        rem_total: Optional[int] = None
        rem_long: Optional[int] = None
        rem_short: Optional[int] = None
        sel_count = 0
        sel_tickers: List[str] = []
        notified = False
        line_pushed: Optional[bool] = None

        def _finish(
            status: str,
            stage_reached: int,
            *,
            reason: str = "",
        ) -> Dict[str, Any]:
            return {
                "window_id": window_id,
                "status": status,
                "stage_reached": stage_reached,
                "elapsed_ms": int(round((time.monotonic() - t0) * 1000)),
                "stage0_ms": stage0_ms,
                "stage1_ms": stage1_ms,
                "stage2_ms": stage2_ms,
                "remaining_total": rem_total,
                "remaining_long": rem_long,
                "remaining_short": rem_short,
                "selectable_count": sel_count,
                "selectable_tickers": list(sel_tickers),
                "notified": notified,
                "line_pushed": line_pushed,
                "reason": reason,
            }

        if notify and not notification_dispatcher.is_event_enabled("suggest_entry_ready"):
            return _finish(
                "DISABLED",
                0,
                reason="ปิดแจ้งเตือน Suggest Entry ใน Notification Settings",
            )

        def _port_covers(snap: Optional[Dict[str, Any]], broker: str, short_route: Tuple[str, str], long_route: Tuple[str, str]) -> bool:
            if not isinstance(snap, dict):
                return False
            b_info = (snap.get("brokers") or {}).get(broker)
            if not isinstance(b_info, dict) or not b_info.get("available"):
                return False
            if broker == "kss" and short_route[0] == "kss" and long_route[0] == "kss" and short_route[1] != long_route[1]:
                acct_keys = {_infer_account_key(a) for a in (snap.get("accounts") or []) if isinstance(a, dict)}
                return (
                    _account_key(short_route[0], short_route[1]) in acct_keys
                    and _account_key(long_route[0], long_route[1]) in acct_keys
                )
            return True

        def _ord_covers(snap: Optional[Dict[str, Any]], broker: str) -> bool:
            if not isinstance(snap, dict):
                return False
            b_info = (snap.get("brokers") or {}).get(broker)
            return isinstance(b_info, dict) and bool(b_info.get("available"))

        async def _run_funnel() -> Dict[str, Any]:
            nonlocal stage0_ms, stage1_ms, stage2_ms
            nonlocal rem_total, rem_long, rem_short
            nonlocal sel_count, sel_tickers, notified, line_pushed

            async with self._schedule_check_lock:
                # --- Stage 0: Zero-CDP Local Quota & Freshness Gate (~2-5ms) ---
                t_s0 = time.monotonic()
                now_cur = cur or self._now()
                today_str = now_cur.strftime("%Y-%m-%d")
                is_holiday, holiday_name, _cal_err = runbook_exit_service._read_holiday_info(today_str)
                phase = classify_market_phase(now_cur, holiday_name=holiday_name)
                is_trading_day = phase not in ("WEEKEND", "HOLIDAY")

                if kill_switch_service.is_active():
                    stage0_ms = int(round((time.monotonic() - t_s0) * 1000))
                    return _finish("SKIPPED_KILL_SWITCH", 0, reason="Kill-Switch เปิดอยู่")

                ledger = build_entry_ledger(
                    now=now_cur,
                    scanner_dir=self._scanner_dir_override,
                    positions_ledger_path=self._positions_ledger_override,
                    entry_ledger_path=self._entry_ledger_override,
                    persist=False,
                )
                if not ledger.get("ledger_available"):
                    stage0_ms = int(round((time.monotonic() - t_s0) * 1000))
                    return _finish(
                        "SKIPPED_NO_LEDGER",
                        0,
                        reason=str(ledger.get("error") or "ไม่พบข้อมูล candidates_<DATE>.json"),
                    )
                if not ledger.get("is_today"):
                    stage0_ms = int(round((time.monotonic() - t_s0) * 1000))
                    return _finish(
                        "SKIPPED_STALE_LEDGER",
                        0,
                        reason=f"ข้อมูล Report วันที่ {ledger.get('as_of') or '—'} (ไม่ใช่ {today_str})",
                    )

                quota = ledger.get("quota") or {}
                model_long = int(quota.get("model_long") or 0)
                model_short = int(quota.get("model_short") or 0)
                eff_long = int(quota.get("effective_long") or 0)
                eff_short = int(quota.get("effective_short") or 0)
                eff_total = int(quota.get("effective_total") or 0)
                free_slots = int(quota.get("free_slots") or 0)
                is_hold_cash = (model_long == 0 and model_short == 0)

                if is_hold_cash or eff_total <= 0:
                    rem_total, rem_long, rem_short = 0, 0, 0
                    stage0_ms = int(round((time.monotonic() - t_s0) * 1000))
                    return _finish(
                        "SKIPPED_HOLD_CASH",
                        0,
                        reason="โหมด Hold Cash (0L:0S)" if is_hold_cash else "ไม่มีโควต้าเปิดไม้ใหม่เหลือวันนี้",
                    )

                state = self._load_state(now_cur)
                submitted = self._today_submitted_entries(state)
                ord_long: set[str] = set()
                ord_short: set[str] = set()
                for od in ((ord_snap or {}).get("orders") or []):
                    if not isinstance(od, dict):
                        continue
                    sym_o = str(od.get("symbol") or "").strip().upper()
                    side_o = str(od.get("side") or "").strip().upper()
                    if not sym_o:
                        continue
                    if side_o == "BUY":
                        ord_long.add(sym_o)
                    elif side_o in ("SHORT", "OPEN_SHORT"):
                        ord_short.add(sym_o)

                used_long_0 = submitted["long_symbols"] | ord_long
                used_short_0 = submitted["short_symbols"] | ord_short
                caps0 = _compute_quota_caps(
                    eff_long=eff_long,
                    eff_short=eff_short,
                    eff_total=eff_total,
                    used_long=len(used_long_0),
                    used_short=len(used_short_0),
                    used_total=len(used_long_0) + len(used_short_0),
                    free_slots=free_slots,
                    is_hold_cash=False,
                    override_quota=False,
                )
                rem_total = int(caps0["remaining_total"])
                rem_long = int(caps0["remaining_long"])
                rem_short = int(caps0["remaining_short"])
                if rem_total <= 0:
                    stage0_ms = int(round((time.monotonic() - t_s0) * 1000))
                    return _finish("SKIPPED_QUOTA_FULL", 0, reason="โควต้าเปิดไม้ใหม่ครบแล้ว")

                pools = ledger.get("pools") or {}
                active_sides: List[str] = []
                if rem_short > 0 and (pools.get("short_top8") or []):
                    active_sides.append("SHORT")
                if rem_long > 0 and (pools.get("long_top8") or []):
                    active_sides.append("LONG")
                if not active_sides:
                    stage0_ms = int(round((time.monotonic() - t_s0) * 1000))
                    return _finish("SKIPPED_EMPTY_POOL", 0, reason="Pool ฝั่งที่เหลือโควต้าไม่มีหุ้น")

                stage0_ms = int(round((time.monotonic() - t_s0) * 1000))

                # --- Stage 1: Fast Batch Quotes + SBL Cache-Only + Reused ord_snap (~0.5-2.5s) ---
                t_s1 = time.monotonic()
                budget_thb, _, _, _, _ = self._resolve_effective_budget(state, ledger)
                routing = account_routing.get_account_routing()
                long_route = (str(routing.get("long_broker") or "lib"), str(routing.get("long_account") or "cash"))
                short_route = (str(routing.get("short_broker") or "kss"), str(routing.get("short_account") or "margin"))
                needed_brokers = sorted({
                    (short_route[0] if side_name == "SHORT" else long_route[0])
                    for side_name in active_sides
                })

                err_map = dict(broker_errors or {})
                if ready_brokers is None:
                    probed_ready, probed_errs, _crit = await probe_ready_brokers(needed_brokers)
                    err_map.update(probed_errs)
                    ready_set = set(probed_ready) & set(needed_brokers)
                else:
                    checked_set = set(ready_brokers) | set(err_map.keys())
                    missing_probe = [b for b in needed_brokers if b not in checked_set]
                    ready_set = set(ready_brokers) & set(needed_brokers)
                    if missing_probe:
                        extra_ready, extra_errs, _crit = await probe_ready_brokers(missing_probe)
                        err_map.update(extra_errs)
                        ready_set |= (set(extra_ready) & set(needed_brokers))

                if not ready_set:
                    stage1_ms = int(round((time.monotonic() - t_s1) * 1000))
                    return _finish(
                        "SKIPPED_BROKER_UNAVAILABLE",
                        1,
                        reason="ไม่มีโบรกเกอร์ฝั่งที่ต้องการพร้อมใช้งาน",
                    )

                quotes_by_side, sbl_by_sym = await asyncio.gather(
                    self._fetch_batch_quotes_for_sides(
                        active_sides=active_sides,
                        pools=pools,
                        ready_set=ready_set,
                        long_route=long_route,
                        short_route=short_route,
                    ),
                    self._fetch_sbl_cache_only_for_short_pool(active_sides=active_sides, pools=pools),
                )

                def _stage1_broker_state(b: str, acct: str) -> Dict[str, Any]:
                    if b not in ready_set:
                        return {
                            "available": False,
                            "error": err_map.get(b) or f"Session {b.upper()} ไม่พร้อม",
                            "line_available": None,
                            "raw_line_available": None,
                            "cash_balance": None,
                            "excess_equity": None,
                            "held_symbols": set(),
                            "entry_orders_by_side": {"LONG": set(), "SHORT": set()},
                        }
                    if _port_covers(port_snap, b, short_route, long_route) and _ord_covers(ord_snap, b):
                        return self._extract_live_broker_state(port_snap, ord_snap, b, account=acct)
                    ord_only = self._extract_live_broker_state({"brokers": {}}, ord_snap or {"brokers": {}, "orders": []}, b)
                    return {
                        "available": True,
                        "error": None,
                        "line_available": None,
                        "raw_line_available": None,
                        "cash_balance": None,
                        "excess_equity": None,
                        "held_symbols": set(),
                        "entry_orders_by_side": ord_only["entry_orders_by_side"] if _ord_covers(ord_snap, b) else {"LONG": set(), "SHORT": set()},
                    }

                pre_side_states = {
                    "SHORT": _stage1_broker_state(short_route[0], short_route[1]),
                    "LONG": _stage1_broker_state(long_route[0], long_route[1]),
                }
                pre_broker_states = {
                    b: (
                        pre_side_states["SHORT"]
                        if b == short_route[0]
                        else pre_side_states["LONG"]
                        if b == long_route[0]
                        else _stage1_broker_state(b, "")
                    )
                    for b in needed_brokers
                }

                pre_resp = self._assemble_poll_response(
                    cur=now_cur,
                    today_str=today_str,
                    phase=phase,
                    is_holiday=is_holiday,
                    holiday_name=holiday_name,
                    is_trading_day=is_trading_day,
                    is_dry=_is_dry_mode(),
                    budget_thb=budget_thb,
                    ledger=ledger,
                    allow_stale=False,
                    override_hold_cash=False,
                    override_quota=False,
                    kill_active=False,
                    active_sides=active_sides,
                    long_route=long_route,
                    short_route=short_route,
                    ready_set=ready_set,
                    broker_states=pre_broker_states,
                    side_broker_states=pre_side_states,
                    live_accounts=[],
                    power_as_of=now_cur.strftime("%H:%M:%S"),
                    submitted=submitted,
                    quotes_by_side=quotes_by_side,
                    sbl_by_sym=sbl_by_sym,
                )
                pre_candidates = pre_resp.get("candidates") or []
                stage1_pass = [r for r in pre_candidates if r.get("selectable")]
                stage1_ms = int(round((time.monotonic() - t_s1) * 1000))

                if not stage1_pass:
                    top_reasons = [
                        f"{r.get('ticker')}: {r.get('disabled_reason') or r.get('disabled_reason_code')}"
                        for r in pre_candidates[:3]
                        if r.get("disabled_reason") or r.get("disabled_reason_code")
                    ]
                    return _finish(
                        "NO_CANDIDATES",
                        1,
                        reason="ไม่มีหุ้นผ่านด่าน %Change/SBL/ซ้ำพอร์ต"
                        + (f" ({'; '.join(top_reasons)})" if top_reasons else ""),
                    )

                # --- Stage 2: Live Portfolio EE/Line/Held Verification (+2-4s, 0s if reused) ---
                t_s2 = time.monotonic()
                snap_brokers = sorted(ready_set)
                need_port = [b for b in snap_brokers if not _port_covers(port_snap, b, short_route, long_route)]
                need_ord = [b for b in snap_brokers if not _ord_covers(ord_snap, b)]

                final_port_snap: Dict[str, Any] = {
                    "brokers": dict((port_snap or {}).get("brokers") or {}),
                    "accounts": list((port_snap or {}).get("accounts") or []),
                    "summary": dict((port_snap or {}).get("summary") or {}),
                }
                final_ord_snap: Dict[str, Any] = {
                    "brokers": dict((ord_snap or {}).get("brokers") or {}),
                    "orders": list((ord_snap or {}).get("orders") or []),
                }

                fetch_tasks: List[Tuple[str, Any]] = []
                if need_port:
                    use_all_kss = (
                        len(need_port) == 1
                        and need_port[0] == "kss"
                        and short_route[0] == "kss"
                        and long_route[0] == "kss"
                        and short_route[1] != long_route[1]
                    )
                    p_scope = "all" if (use_all_kss or len(need_port) > 1) else need_port[0]
                    fetch_tasks.append(("port", trading_facade.fetch_portfolio_overview(broker=p_scope)))
                if need_ord:
                    o_scope = "all" if len(need_ord) > 1 else need_ord[0]
                    fetch_tasks.append(("ord", trading_facade.fetch_orders_overview(broker=o_scope)))

                if fetch_tasks:
                    fetched = await asyncio.gather(*[t for _, t in fetch_tasks], return_exceptions=True)
                    for (kind, _), res in zip(fetch_tasks, fetched):
                        if kind == "port":
                            if isinstance(res, dict):
                                final_port_snap["brokers"].update(res.get("brokers") or {})
                                if res.get("accounts"):
                                    final_port_snap["accounts"] = list(res.get("accounts") or [])
                                if res.get("summary"):
                                    final_port_snap["summary"] = dict(res.get("summary") or {})
                            else:
                                for nb in need_port:
                                    final_port_snap["brokers"].setdefault(nb, {"available": False, "error": str(res)})
                        elif kind == "ord":
                            if isinstance(res, dict):
                                final_ord_snap["brokers"].update(res.get("brokers") or {})
                                refreshed_b = set((res.get("brokers") or {}).keys())
                                kept = [
                                    o for o in final_ord_snap["orders"]
                                    if str(o.get("broker") or "").strip().lower() not in refreshed_b
                                ]
                                final_ord_snap["orders"] = kept + list(res.get("orders") or [])
                            else:
                                for nb in need_ord:
                                    final_ord_snap["brokers"].setdefault(nb, {"available": False, "error": str(res)})

                port_summary = final_port_snap.get("summary") or {}
                raw_final_eq = (
                    port_summary.get("broker_net_equity")
                    if port_summary.get("broker_net_equity") is not None
                    else port_summary.get("total_net_equity")
                )
                if raw_final_eq is not None:
                    self.record_portfolio_equity_snapshot(
                        total_net_equity=raw_final_eq,
                        partial=bool(port_summary.get("partial")),
                        accounts=final_port_snap.get("accounts") or [],
                    )

                def _offline_final(b: str) -> Dict[str, Any]:
                    return {
                        "available": False,
                        "error": err_map.get(b) or f"Session {b.upper()} ไม่พร้อม",
                        "line_available": None,
                        "raw_line_available": None,
                        "cash_balance": None,
                        "excess_equity": None,
                        "held_symbols": set(),
                        "entry_orders_by_side": {"LONG": set(), "SHORT": set()},
                    }

                final_side_states = {
                    "SHORT": _offline_final(short_route[0])
                    if short_route[0] not in ready_set
                    else self._extract_live_broker_state(final_port_snap, final_ord_snap, short_route[0], account=short_route[1]),
                    "LONG": _offline_final(long_route[0])
                    if long_route[0] not in ready_set
                    else self._extract_live_broker_state(final_port_snap, final_ord_snap, long_route[0], account=long_route[1]),
                }
                final_broker_states = {
                    b: (
                        _offline_final(b)
                        if b not in ready_set
                        else final_side_states["SHORT"]
                        if b == short_route[0]
                        else final_side_states["LONG"]
                        if b == long_route[0]
                        else self._extract_live_broker_state(final_port_snap, final_ord_snap, b)
                    )
                    for b in needed_brokers
                }
                live_accounts = self._collect_live_accounts(
                    final_port_snap,
                    short_route=short_route,
                    long_route=long_route,
                    ready_set=ready_set,
                    broker_errors=err_map,
                )

                final_resp = self._assemble_poll_response(
                    cur=now_cur,
                    today_str=today_str,
                    phase=phase,
                    is_holiday=is_holiday,
                    holiday_name=holiday_name,
                    is_trading_day=is_trading_day,
                    is_dry=_is_dry_mode(),
                    budget_thb=budget_thb,
                    ledger=ledger,
                    allow_stale=False,
                    override_hold_cash=False,
                    override_quota=False,
                    kill_active=False,
                    active_sides=active_sides,
                    long_route=long_route,
                    short_route=short_route,
                    ready_set=ready_set,
                    broker_states=final_broker_states,
                    side_broker_states=final_side_states,
                    live_accounts=live_accounts,
                    power_as_of=now_cur.strftime("%H:%M:%S"),
                    submitted=submitted,
                    quotes_by_side=quotes_by_side,
                    sbl_by_sym=sbl_by_sym,
                )
                stage2_ms = int(round((time.monotonic() - t_s2) * 1000))

                fq = final_resp.get("quota") or {}
                rem_total = int(fq.get("remaining_total") or 0)
                rem_long = int(fq.get("remaining_long") or 0)
                rem_short = int(fq.get("remaining_short") or 0)
                if rem_total <= 0:
                    return _finish(
                        "SKIPPED_QUOTA_FULL",
                        2,
                        reason="โควต้าเปิดไม้ใหม่ครบแล้ว (รวมคำสั่งที่เปิด/ค้างวันนี้)",
                    )

                selectable_rows = [r for r in (final_resp.get("candidates") or []) if r.get("selectable")]
                if not selectable_rows:
                    blocked_top = [
                        f"{r.get('ticker')}: {r.get('disabled_reason') or r.get('disabled_reason_code')}"
                        for r in (final_resp.get("candidates") or [])[:3]
                        if r.get("disabled_reason") or r.get("disabled_reason_code")
                    ]
                    return _finish(
                        "NO_CANDIDATES",
                        2,
                        reason="ไม่ผ่านด่าน EE/วงเงิน/ถือจริง"
                        + (f" ({'; '.join(blocked_top)})" if blocked_top else ""),
                    )

                sel_count = len(selectable_rows)
                sel_tickers = [str(r.get("ticker") or "") for r in selectable_rows if r.get("ticker")]

                if notify:
                    lines: List[str] = []
                    for r in selectable_rows[:6]:
                        side_r = str(r.get("side") or "?")
                        sym_r = str(r.get("ticker") or "?")
                        pct_r = float(r.get("live_pct_change") or 0.0)
                        lure_r = float(r.get("lure_price") or r.get("last") or 0.0)
                        sh_r = int(r.get("planned_shares") or 0)
                        val_r = float(r.get("planned_value") or 0.0)
                        lines.append(
                            f"• {side_r} {sym_r} {pct_r:+.2f}% · Lure ฿{lure_r:,.2f} · {sh_r:,} หุ้น (~฿{val_r:,.0f})"
                        )
                    if sel_count > 6:
                        lines.append(f"...และอีก {sel_count - 6} รายการ")
                    lines.append(f"โควต้าเหลือ {rem_total} ไม้ ({rem_long}L/{rem_short}S)")

                    elapsed_now = int(round((time.monotonic() - t0) * 1000))
                    d_res = await notification_dispatcher.dispatch(
                        event_key="suggest_entry_ready",
                        title=f"🎯 Suggest Entry [{window_label}]: พบ {sel_count} ตัวพร้อมเปิด (เหลือ {rem_total} ไม้)",
                        body="\n".join(lines),
                        severity="success",
                        category="trade",
                        action_tab="trade",
                        action_label="เปิด Suggest Entry ใน MiniApp",
                        action_url=cards._resolve_miniapp_url("trade", {"open": "suggest_entry"}),
                        dedup_key=f"suggest_entry:{today_str}:{window_id}",
                        dedup_ttl_sec=43200,
                        meta={
                            "window_id": window_id,
                            "source": source,
                            "action_open": "suggest_entry",
                            "tickers": list(sel_tickers),
                            "selectable_count": sel_count,
                            "elapsed_ms": elapsed_now,
                            "stage_reached": 2,
                        },
                    )
                    notified = True
                    line_pushed = bool(d_res.get("pushed") and not d_res.get("simulated"))

                return _finish(
                    "ALERT_READY",
                    2,
                    reason=f"พบ {sel_count} ตัวพร้อมเปิด ({', '.join(sel_tickers[:4])})",
                )

        try:
            return await asyncio.wait_for(_run_funnel(), timeout=timeout_s)
        except asyncio.TimeoutError:
            return _finish(
                "TIMEOUT",
                2 if stage1_ms is not None else (1 if stage0_ms else 0),
                reason=f"เกินเวลาคุม {timeout_s:.0f}s",
            )
        except Exception as exc:
            logger.warning("[SuggestEntry] Piggyback schedule check failed (%s): %s", window_id, exc)
            return _finish("ERROR", 0, reason=str(exc))

    async def poll_live_quotes(
        self,
        *,
        allow_stale: bool = False,
        override_hold_cash: bool = False,
        override_quota: bool = False,
    ) -> Dict[str, Any]:
        """Lightweight ~150ms live quote tick reusing recent portfolio/order/SBL context."""
        override_active = bool(override_quota or override_hold_cash)
        cur = self._now()
        today_str = cur.strftime("%Y-%m-%d")
        ctx = self._last_poll_ctx
        if (
            not ctx
            or ctx.get("key") != (today_str, bool(allow_stale), override_active)
            or (time.monotonic() - float(ctx.get("ts") or 0.0)) > _POLL_CTX_TTL_S
        ):
            return await self.poll_candidates(
                allow_stale=allow_stale,
                override_hold_cash=override_active,
                override_quota=override_active,
            )

        state = self._load_state(cur)
        submitted = self._today_submitted_entries(state)
        ledger = ctx["ledger"]
        budget_thb, _, _, _, _ = self._resolve_effective_budget(state, ledger)
        pools = ledger.get("pools") or {}
        quotes_by_side = await self._fetch_batch_quotes_for_sides(
            active_sides=ctx["active_sides"],
            pools=pools,
            ready_set=ctx["ready_set"],
            long_route=ctx["long_route"],
            short_route=ctx["short_route"],
        )

        phase = classify_market_phase(cur, holiday_name=ctx["holiday_name"])
        return self._assemble_poll_response(
            cur=cur,
            today_str=today_str,
            phase=phase,
            is_holiday=ctx["is_holiday"],
            holiday_name=ctx["holiday_name"],
            is_trading_day=ctx["is_trading_day"],
            is_dry=_is_dry_mode(),
            budget_thb=budget_thb,
            ledger=ledger,
            allow_stale=allow_stale,
            override_hold_cash=override_active,
            override_quota=override_active,
            kill_active=kill_switch_service.is_active(),
            active_sides=ctx["active_sides"],
            long_route=ctx["long_route"],
            short_route=ctx["short_route"],
            ready_set=ctx["ready_set"],
            broker_states=ctx["broker_states"],
            side_broker_states=ctx.get("side_broker_states"),
            live_accounts=ctx.get("live_accounts"),
            power_as_of=ctx.get("power_as_of"),
            submitted=submitted,
            quotes_by_side=quotes_by_side,
            sbl_by_sym=ctx["sbl_by_sym"],
        )

    async def submit_selected(
        self,
        items: List[Dict[str, Any]],
        *,
        allow_stale: bool = False,
        override_hold_cash: bool = False,
        override_quota: bool = False,
    ) -> Dict[str, Any]:
        """Execute user-confirmed Multiple-Choice Suggest Entry selections."""
        override_active = bool(override_quota or override_hold_cash)
        if not items:
            raise SuggestEntryError(422, "E_EMPTY_SELECTION", "กรุณาเลือกหุ้นอย่างน้อย 1 ตัว")

        normalized_req: List[Dict[str, str]] = []
        seen_keys: set[Tuple[str, str]] = set()
        for raw in items:
            sym = str(raw.get("symbol") or "").strip().upper()
            side = str(raw.get("side") or "").strip().upper()
            pmode = str(raw.get("price_mode") or "lure").strip().lower()
            if not sym or side not in ("LONG", "SHORT"):
                raise SuggestEntryError(422, "E_BAD_ITEM", f"ข้อมูลรายการไม่ถูกต้อง: {raw}")
            if side == "SHORT":
                pmode = "lure"
            elif pmode not in ("lure", "match"):
                pmode = "lure"
            key = (sym, side)
            if key in seen_keys:
                raise SuggestEntryError(422, "E_DUPLICATE_SELECTION", f"เลือก {sym} ({side}) ซ้ำกัน")
            seen_keys.add(key)
            normalized_req.append({"symbol": sym, "side": side, "price_mode": pmode})

        async with self._exec_lock:
            cur = self._now()
            today_str = cur.strftime("%Y-%m-%d")
            is_dry = _is_dry_mode()

            if kill_switch_service.is_active():
                raise SuggestEntryError(423, "CLI_KILL_SWITCH", "KILL-SWITCH ACTIVE — ระงับคำสั่งซื้อขายทั้งหมด")

            is_holiday, holiday_name, _cal = runbook_exit_service._read_holiday_info(today_str)
            phase = classify_market_phase(cur, holiday_name=holiday_name)
            if not is_dry and phase in ("WEEKEND", "HOLIDAY"):
                msg = f"วันหยุดตลาด SET ({holiday_name})" if is_holiday else "ตลาดปิด (เสาร์–อาทิตย์)"
                raise SuggestEntryError(422, "E_MARKET_CLOSED", msg)

            poll = await self.poll_candidates(
                allow_stale=allow_stale,
                override_hold_cash=override_active,
                override_quota=override_active,
            )
            if not poll.get("ledger_available"):
                raise SuggestEntryError(422, "E_NO_LEDGER", str(poll.get("error") or "ไม่พบ entry_ledger"))
            if not poll.get("is_today") and not allow_stale:
                raise SuggestEntryError(
                    422,
                    "E_STALE_REPORT",
                    f"ข้อมูล Report เป็นวันที่ {poll.get('as_of') or 'ไม่ทราบ'} (ไม่ใช่ {today_str})",
                )

            quota = poll["quota"]
            if not override_active:
                max_total = int(quota.get("max_selectable_total") or 0)
                max_long = int(quota.get("max_selectable_long") or 0)
                max_short = int(quota.get("max_selectable_short") or 0)
                rem_total = int(quota.get("remaining_total") or 0)

                req_long = sum(1 for x in normalized_req if x["side"] == "LONG")
                req_short = sum(1 for x in normalized_req if x["side"] == "SHORT")
                if len(normalized_req) > max_total or req_long > max_long or req_short > max_short:
                    raise SuggestEntryError(
                        422,
                        "E_QUOTA_EXCEEDED",
                        f"เลือก {len(normalized_req)} ตัว เกินโควตา +2 สำรอง (สูงสุด {max_total} ช่อง: {max_long}L / {max_short}S · โควตาหลัก {rem_total})",
                    )

            cand_map = {(c["ticker"], c["side"]): c for c in poll["candidates"]}
            for req in normalized_req:
                cand = cand_map.get((req["symbol"], req["side"]))
                if cand is None:
                    raise SuggestEntryError(
                        422,
                        "E_NOT_IN_TOP8",
                        f"{req['symbol']} ({req['side']}) ไม่อยู่ใน Top 8 ของ Merge Pool",
                    )
                if not cand.get("selectable"):
                    raise SuggestEntryError(
                        422,
                        str(cand.get("disabled_reason_code") or "E_NOT_ELIGIBLE"),
                        f"{req['symbol']}: {cand.get('disabled_reason') or 'ไม่ผ่านเกณฑ์'}",
                    )

            state = self._load_state(cur)
            budget_thb, _, _, _, _ = self._resolve_effective_budget(state, poll)
            remaining_line: Dict[str, Optional[float]] = {
                b: (info.get("line_available") if isinstance(info, dict) else None)
                for b, info in (poll.get("brokers") or {}).items()
            }
            for route_key, r_info in ((poll.get("account_power") or {}).get("by_route") or {}).items():
                if isinstance(r_info, dict) and r_info.get("buying_power") is not None:
                    remaining_line[route_key] = r_info.get("buying_power")

            batch_id = uuid.uuid4().hex[:8]
            results_by_idx: Dict[int, Dict[str, Any]] = {}
            stranded_borrows: List[str] = []

            # Group by broker so distinct brokers execute concurrently while same-broker orders stay serialized
            broker_groups: Dict[str, List[Tuple[int, Dict[str, str]]]] = {}
            for idx, req in enumerate(normalized_req):
                b = cand_map[(req["symbol"], req["side"])]["broker"]
                broker_groups.setdefault(b, []).append((idx, req))

            async def _run_broker_group(broker: str, group: List[Tuple[int, Dict[str, str]]]) -> None:
                for idx, req in group:
                    sym = req["symbol"]
                    side = req["side"]
                    pmode = req["price_mode"]
                    cand = cand_map[(sym, side)]
                    account = cand["account"]
                    route_key = f"{broker}:{account}"
                    b_line = remaining_line.get(route_key)
                    if b_line is None and route_key not in remaining_line:
                        b_line = remaining_line.get(broker)
                    account = cand["account"]
                    target_px = (
                        cand.get("match_price")
                        if (cand.get("match_allowed") and pmode == "match" and cand.get("match_price"))
                        else cand.get("lure_price")
                    )
                    if not target_px or float(target_px) <= 0:
                        results_by_idx[idx] = {
                            "symbol": sym,
                            "side": side,
                            "ok": False,
                            "status": "FAILED",
                            "error": "ไม่มีราคาเป้าหมายจาก quote สด",
                        }
                        continue

                    slot_budget = float(cand.get("effective_budget_thb") or budget_thb)
                    eff_budget = min(slot_budget, float(b_line)) if (b_line is not None and b_line >= 0) else slot_budget
                    shares = int((eff_budget / float(target_px)) // 100) * 100
                    if shares < 100:
                        results_by_idx[idx] = {
                            "symbol": sym,
                            "side": side,
                            "ok": False,
                            "status": "FAILED",
                            "error": f"วงเงินคงเหลือ {broker.upper()} ไม่พอ 100 หุ้น",
                        }
                        continue

                    idem = f"suggest:{today_str}:{batch_id}:{sym}:{side}"
                    if side == "LONG":
                        item_res = await self._submit_long_order(
                            sym=sym,
                            broker=broker,
                            account=account,
                            shares=shares,
                            price=float(target_px),
                            pmode=pmode,
                            idem=idem,
                        )
                    else:
                        item_res = await self._submit_short_order(
                            sym=sym,
                            shares=shares,
                            price=float(target_px),
                            idem=idem,
                        )
                        if item_res.get("status") == "BORROWED_SHORT_FAILED":
                            stranded_borrows.append(f"{sym} {shares:,} หุ้น: {item_res.get('error')}")

                    if item_res.get("ok") and b_line is not None:
                        spent = float(item_res.get("shares") or shares) * float(item_res.get("price") or target_px)
                        new_line = max(0.0, float(b_line) - spent)
                        remaining_line[route_key] = new_line
                        if route_key not in ((poll.get("account_power") or {}).get("by_route") or {}):
                            remaining_line[broker] = new_line

                    results_by_idx[idx] = item_res

            await asyncio.gather(*[_run_broker_group(b, grp) for b, grp in broker_groups.items()])
            results = [results_by_idx[i] for i in range(len(normalized_req))]

            for req, item_res in zip(normalized_req, results):
                cand = cand_map[(req["symbol"], req["side"])]
                state["submissions"].append(
                    {
                        "ts": self._now().isoformat(timespec="seconds"),
                        "symbol": req["symbol"],
                        "side": req["side"],
                        "broker": cand["broker"],
                        "account": cand["account"],
                        "shares": item_res.get("shares") or cand.get("planned_shares") or 0,
                        "price": item_res.get("price") or cand.get("lure_price"),
                        "price_mode": req["price_mode"],
                        "status": item_res.get("status"),
                        "order_no": item_res.get("order_no"),
                        "error": item_res.get("error"),
                    }
                )

            self._last_poll_ctx = None
            self._save_state()

            ok_cnt = sum(1 for r in results if r.get("ok"))
            fail_cnt = len(results) - ok_cnt
            if ok_cnt > 0 and not is_dry:
                try:
                    from app.services.order_match_tracker import order_match_tracker

                    order_match_tracker.mark_order_submitted()
                except Exception:
                    pass
            line_pushed = False
            if stranded_borrows:
                line_pushed = await notify_critical_error_once(
                    state,
                    error_key=f"se_stranded_sbl_{batch_id}",
                    title="🚨 Suggest Entry: ยืม SBL แล้วแต่ส่ง SHORT ไม่สำเร็จ",
                    detail="\n".join(stranded_borrows[:5]),
                    category="trade",
                    action_tab="trade",
                    schedule_label="Suggest Entry",
                )
                self._save_state()
            elif fail_cnt > 0 and not is_dry:
                try:
                    from app.services.notification_dispatcher import notification_dispatcher

                    fail_lines = [
                        f"• {r.get('symbol')} {r.get('side')}: {r.get('error') or r.get('status')}"
                        for r in results
                        if not r.get("ok")
                    ]
                    d_res = await notification_dispatcher.dispatch(
                        event_key="critical_error",
                        title=f"🚨 Suggest Entry ส่งคำสั่งไม่สำเร็จ {fail_cnt}/{len(results)} ไม้",
                        body="\n".join(fail_lines[:5]),
                        severity="error",
                        category="trade",
                        action_tab="orders",
                        dedup_key=f"se_fail_{batch_id}",
                        dedup_ttl_sec=3600,
                        record_inbox=False,
                    )
                    line_pushed = bool(d_res.get("pushed"))
                except Exception as exc:
                    logger.debug("Suggest Entry critical error dispatch skipped: %s", exc)

            summary_lines = [
                f"{r['symbol']} {r['side']} {int(r.get('shares') or 0):,} @ ฿{r.get('price') or '-'}: {r['status']}"
                for r in results
            ]
            try:
                await miniapp_inbox.publish(
                    category="trade",
                    severity="warning" if fail_cnt > 0 else "info",
                    title=f"🎯 Suggest Entry: สำเร็จ {ok_cnt}/{len(results)} ไม้",
                    body="\n".join(summary_lines),
                    action_tab="orders",
                    line_pushed=line_pushed,
                )
            except Exception as exc:
                logger.debug("MiniApp inbox publish skipped: %s", exc)

            return {
                "ok": fail_cnt == 0,
                "dry_run": is_dry,
                "batch_id": batch_id,
                "submitted_count": ok_cnt,
                "failed_count": fail_cnt,
                "line_status": format_error_line_status(line_pushed) if stranded_borrows else "งดส่ง LINE (ดูผลใน MiniApp)",
                "results": results,
            }

    @staticmethod
    async def _submit_long_order(
        *,
        sym: str,
        broker: str,
        account: str,
        shares: int,
        price: float,
        pmode: str,
        idem: str,
    ) -> Dict[str, Any]:
        try:
            res = await trading_facade.execute_trade_with_idempotency(
                idempotency_key=idem,
                notify_line=False,
                side="buy",
                symbol=sym,
                broker=broker,
                account=account,
                amount_mode="volume",
                volume=shares,
                price=price,
            )
            ord_info = res.get("order") or {}
            exec_info = res.get("execution") or {}
            is_dry = bool(res.get("dry_run"))
            return {
                "symbol": sym,
                "side": "LONG",
                "broker": broker,
                "account": account,
                "price_mode": pmode,
                "ok": True,
                "dry_run": is_dry,
                "status": "DRY_RUN" if is_dry else "EXECUTED",
                "shares": int(ord_info.get("volume") or shares),
                "price": float(ord_info.get("price") or price),
                "order_no": str(exec_info.get("broker_order_no") or res.get("draft_id") or "") or None,
                "error": None,
            }
        except trading_facade.FacadeHttpError as exc:
            return {
                "symbol": sym,
                "side": "LONG",
                "broker": broker,
                "account": account,
                "price_mode": pmode,
                "ok": False,
                "dry_run": _is_dry_mode(),
                "status": "FAILED",
                "shares": shares,
                "price": price,
                "order_no": None,
                "error": f"[{exc.code}] {exc.message}",
            }
        except Exception as exc:
            return {
                "symbol": sym,
                "side": "LONG",
                "broker": broker,
                "account": account,
                "price_mode": pmode,
                "ok": False,
                "dry_run": _is_dry_mode(),
                "status": "FAILED",
                "shares": shares,
                "price": price,
                "order_no": None,
                "error": str(exc),
            }

    @staticmethod
    async def _submit_short_order(
        *,
        sym: str,
        shares: int,
        price: float,
        idem: str,
    ) -> Dict[str, Any]:
        try:
            res = await trading_facade.execute_sbl_action(
                action="borrow",
                symbol=sym,
                volume=shares,
                amount_mode="volume",
                auto_short=True,
                short_price=price,
                idempotency_key=idem,
            )
        except trading_facade.FacadeHttpError as exc:
            return {
                "symbol": sym,
                "side": "SHORT",
                "broker": "kss",
                "account": "margin",
                "price_mode": "lure",
                "ok": False,
                "dry_run": _is_dry_mode(),
                "status": "FAILED",
                "shares": shares,
                "price": price,
                "order_no": None,
                "error": f"[{exc.code}] {exc.message}",
            }
        except Exception as exc:
            return {
                "symbol": sym,
                "side": "SHORT",
                "broker": "kss",
                "account": "margin",
                "price_mode": "lure",
                "ok": False,
                "dry_run": _is_dry_mode(),
                "status": "FAILED",
                "shares": shares,
                "price": price,
                "order_no": None,
                "error": str(exc),
            }

        follow = res.get("auto_short") or {}
        if follow.get("ok"):
            ord_info = follow.get("order") or {}
            exec_info = follow.get("execution") or {}
            is_dry = bool(res.get("dry_run") or follow.get("dry_run"))
            return {
                "symbol": sym,
                "side": "SHORT",
                "broker": "kss",
                "account": "margin",
                "price_mode": "lure",
                "ok": True,
                "dry_run": is_dry,
                "status": "DRY_RUN" if is_dry else "EXECUTED",
                "shares": int(ord_info.get("volume") or follow.get("volume") or shares),
                "price": float(ord_info.get("price") or follow.get("price") or price),
                "order_no": str(exec_info.get("broker_order_no") or follow.get("draft_id") or "") or None,
                "sbl_borrowed": True,
                "error": None,
            }

        # Borrow succeeded, follow-up SHORT failed -> self-healing retry +1 on any broker/validator uptick rejection
        err_code = str(follow.get("code") or "")
        err_text = str(follow.get("error") or "")
        from app.services import trading_rules

        is_uptick_fail = trading_rules.is_short_uptick_rejection(err_code, err_text)
        if is_uptick_fail:
            trading_rules.mark_runtime_strict_symbol(sym)
            try:
                q = await trading_facade.compute_nego_quote(broker="kss", symbol=sym, side="SHORT")
                fresh_last = q.get("last") or q.get("prior_close")
                if fresh_last and float(fresh_last) > 0:
                    retry_px = validator.get_short_min_price(float(fresh_last), symbol=sym, min_ticks=1)
                    retry_res = await trading_facade.execute_trade_with_idempotency(
                        idempotency_key=f"{idem}:retry1",
                        notify_line=False,
                        side="short",
                        symbol=sym,
                        broker="kss",
                        account="margin",
                        amount_mode="volume",
                        volume=shares,
                        price=float(retry_px),
                    )
                    ord_info = retry_res.get("order") or {}
                    exec_info = retry_res.get("execution") or {}
                    is_dry = bool(retry_res.get("dry_run"))
                    return {
                        "symbol": sym,
                        "side": "SHORT",
                        "broker": "kss",
                        "account": "margin",
                        "price_mode": "lure",
                        "ok": True,
                        "dry_run": is_dry,
                        "status": "DRY_RUN" if is_dry else "EXECUTED",
                        "shares": int(ord_info.get("volume") or shares),
                        "price": float(ord_info.get("price") or retry_px),
                        "order_no": str(exec_info.get("broker_order_no") or retry_res.get("draft_id") or "") or None,
                        "sbl_borrowed": True,
                        "retried_uptick": True,
                        "error": None,
                    }
            except Exception as retry_exc:
                follow = {"code": "E_UPTICK_RETRY_FAILED", "error": str(retry_exc)}

        return {
            "symbol": sym,
            "side": "SHORT",
            "broker": "kss",
            "account": "margin",
            "price_mode": "lure",
            "ok": False,
            "dry_run": bool(res.get("dry_run")),
            "status": "BORROWED_SHORT_FAILED",
            "shares": shares,
            "price": price,
            "order_no": None,
            "sbl_borrowed": True,
            "error": str(follow.get("error") or follow.get("code") or "ยืมหุ้นสำเร็จแต่ส่ง SHORT ไม่สำเร็จ"),
        }


suggest_entry_service = SuggestEntryService()
