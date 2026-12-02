"""Read-only reader for a14s-trust's synced Bangkok Bank (BBL) Cash Reserve snapshot."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)
_DEFAULT_SNAPSHOT_PATH = Path("data/bbl_cash_snapshot.json")


def read_bbl_reserve_account() -> Optional[Dict[str, Any]]:
    """Return normalized BBL Cash Reserve account dict when configured and readable.

    When running under pytest without an explicit ``BBL_SNAPSHOT_PATH`` override,
    return ``None`` so existing broker/miniapp tests stay strictly isolated.
    """
    override = (os.environ.get("BBL_SNAPSHOT_PATH") or "").strip()
    if override:
        snap_path = Path(override)
    elif os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    else:
        snap_path = _DEFAULT_SNAPSHOT_PATH

    if not snap_path.is_file():
        return None

    try:
        raw = json.loads(snap_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        bal_raw = raw.get("balance_thb")
        if bal_raw is None:
            return None
        bal = round(float(bal_raw), 2)
    except Exception as exc:
        logger.debug("Skipping unreadable BBL snapshot %s: %s", snap_path, exc)
        return None

    raw_label = str(raw.get("label") or "").strip()
    lower_label = raw_label.lower()
    if not raw_label or "bangkok bank" in lower_label or "bbl" in lower_label:
        clean_label = "Cash Reserve"
    else:
        clean_label = raw_label

    return {
        "key": "bbl_cash",
        "broker": "bbl",
        "label": clean_label,
        "account_no": str(raw.get("account_no_masked") or ""),
        "account_type": "BANK_SAVINGS",
        "available": True,
        "selected_in_routing": False,  # CRITICAL: keep 7-slot sizing strictly on 90% Broker Equity
        "routing_roles": ["LIQUIDITY_RESERVE"],
        "cash_balance": bal,
        "line_available": None,
        "excess_equity": None,
        "margin_required": None,
        "total_equity": bal,
        "long_market_value": 0.0,
        "short_liability": 0.0,
        "net_equity": bal,
        "unrealized_pnl": 0.0,
        "rows": [],
        "as_of": raw.get("as_of"),
    }
