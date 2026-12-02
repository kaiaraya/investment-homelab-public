"""Daily EOD Net Equity History Service.

Persists one row per trading date (`YYYY-MM-DD`) via atomic upsert into:
- ``data/net_equity_history.json``
- ``data/net_equity_history.csv``
- ``/srv/antigravity/shadow/InvestorPerformance/data/net_equity_history.csv`` (mirror when parent dir exists)
"""

from __future__ import annotations

import csv
import json
import logging
import os
import tempfile
from datetime import date, datetime
import math
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from app.core.config import settings

logger = logging.getLogger(__name__)
_BKK_TZ = ZoneInfo("Asia/Bangkok")

CSV_COLUMNS = [
    "date",
    "total_net_equity",
    "kss_margin_net_equity",
    "kss_cash_net_equity",
    "lib_cash_net_equity",
    "total_cash_balance",
    "total_long_mv",
    "total_short_liability",
    "selected_accounts",
    "partial",
    "matched_orders",
    "open_orders",
    "source",
    "recorded_at",
]


def _round_opt(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return round(float(val), 2)
    except (TypeError, ValueError):
        return None


def compute_equity_metrics(
    entries: List[Dict[str, Any]],
    *,
    min_cagr_days: int = 30,
) -> Dict[str, Any]:
    """Compute Return, CAGR (guarded by ``min_cagr_days``), and Max Drawdown from EOD entries."""
    clean: List[tuple[date, str, float]] = []
    for raw in entries or []:
        if not isinstance(raw, dict):
            continue
        raw_date = str(raw.get("date") or "").strip()[:10]
        if not raw_date:
            continue
        try:
            d_obj = date.fromisoformat(raw_date)
        except ValueError:
            continue
        try:
            eq = float(raw.get("total_net_equity"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(eq) or eq <= 0:
            continue
        clean.append((d_obj, raw_date, round(eq, 2)))

    clean.sort(key=lambda item: item[0])
    min_days = max(1, int(min_cagr_days))

    if not clean:
        return {
            "points_count": 0,
            "calendar_days": 0,
            "start_date": None,
            "end_date": None,
            "start_equity": None,
            "end_equity": None,
            "return_thb": None,
            "return_pct": None,
            "cagr_pct": None,
            "cagr_ready": False,
            "cagr_min_days": min_days,
            "cagr_days_elapsed": 0,
            "max_drawdown_pct": None,
            "max_dd_peak_date": None,
            "max_dd_trough_date": None,
            "max_dd_peak_equity": None,
            "max_dd_trough_equity": None,
        }

    start_date_obj, start_date_str, start_eq = clean[0]
    end_date_obj, end_date_str, end_eq = clean[-1]
    cal_days = max(0, (end_date_obj - start_date_obj).days)
    pts_count = len(clean)

    if pts_count < 2:
        return {
            "points_count": 1,
            "calendar_days": 0,
            "start_date": start_date_str,
            "end_date": end_date_str,
            "start_equity": start_eq,
            "end_equity": end_eq,
            "return_thb": 0.0,
            "return_pct": None,
            "cagr_pct": None,
            "cagr_ready": False,
            "cagr_min_days": min_days,
            "cagr_days_elapsed": 0,
            "max_drawdown_pct": None,
            "max_dd_peak_date": None,
            "max_dd_trough_date": None,
            "max_dd_peak_equity": None,
            "max_dd_trough_equity": None,
        }

    ret_thb = round(end_eq - start_eq, 2)
    ret_pct = round(((end_eq / start_eq) - 1.0) * 100.0, 2)

    peak_eq = start_eq
    peak_date_str = start_date_str
    max_dd = 0.0
    max_dd_peak_date: Optional[str] = None
    max_dd_trough_date: Optional[str] = None
    max_dd_peak_eq: Optional[float] = None
    max_dd_trough_eq: Optional[float] = None

    for _, d_str, eq in clean:
        if eq >= peak_eq:
            peak_eq = eq
            peak_date_str = d_str
        else:
            dd_pct = ((eq - peak_eq) / peak_eq) * 100.0
            if dd_pct < max_dd:
                max_dd = dd_pct
                max_dd_peak_date = peak_date_str
                max_dd_trough_date = d_str
                max_dd_peak_eq = peak_eq
                max_dd_trough_eq = eq

    rounded_dd = round(max_dd, 2)
    if rounded_dd == 0.0:
        rounded_dd = 0.0
        max_dd_peak_date = None
        max_dd_trough_date = None
        max_dd_peak_eq = None
        max_dd_trough_eq = None

    cagr_ready = cal_days >= min_days and start_eq > 0 and end_eq > 0
    cagr_pct = (
        round((((end_eq / start_eq) ** (365.25 / cal_days)) - 1.0) * 100.0, 2)
        if cagr_ready
        else None
    )

    return {
        "points_count": pts_count,
        "calendar_days": cal_days,
        "start_date": start_date_str,
        "end_date": end_date_str,
        "start_equity": start_eq,
        "end_equity": end_eq,
        "return_thb": ret_thb,
        "return_pct": ret_pct,
        "cagr_pct": cagr_pct,
        "cagr_ready": cagr_ready,
        "cagr_min_days": min_days,
        "cagr_days_elapsed": cal_days,
        "max_drawdown_pct": rounded_dd,
        "max_dd_peak_date": max_dd_peak_date,
        "max_dd_trough_date": max_dd_trough_date,
        "max_dd_peak_equity": max_dd_peak_eq,
        "max_dd_trough_equity": max_dd_trough_eq,
    }


def compute_fund_nav_metrics(
    entries: List[Dict[str, Any]],
    *,
    min_cagr_days: int = 30,
    from_inception: bool = True,
    base_nav: float = 10.0,
) -> Dict[str, Any]:
    """Compute cashflow-adjusted TWR Return, Net Investment Gain (THB), CAGR, and Max Drawdown on Fund NAV.

    All percentage metrics (Return %, CAGR %, Max DD %) are computed strictly on ``fund_nav``
    so investor deposits, withdrawals, and internal BBL<->Broker transfers never distort performance.
    """
    clean: List[tuple[date, str, float, float, float, Optional[float]]] = []
    for raw in entries or []:
        if not isinstance(raw, dict):
            continue
        raw_date = str(raw.get("date") or "").strip()[:10]
        if not raw_date:
            continue
        try:
            d_obj = date.fromisoformat(raw_date)
        except ValueError:
            continue
        try:
            nav = float(raw.get("fund_nav"))
            val = float(raw.get("total_fund_thb") if raw.get("total_fund_thb") is not None else raw.get("total_net_equity"))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(nav) and nav > 0 and math.isfinite(val) and val > 0):
            continue
        try:
            cf = float(raw.get("net_cashflow_thb") or 0.0)
            if not math.isfinite(cf):
                cf = 0.0
        except (TypeError, ValueError):
            cf = 0.0
        cum_gain_opt: Optional[float] = None
        if raw.get("cumulative_net_gain_thb") is not None:
            try:
                cg = float(raw["cumulative_net_gain_thb"])
                if math.isfinite(cg):
                    cum_gain_opt = round(cg, 2)
            except (TypeError, ValueError):
                cum_gain_opt = None
        clean.append((d_obj, raw_date, round(nav, 6), round(val, 2), round(cf, 2), cum_gain_opt))

    clean.sort(key=lambda item: item[0])
    min_days = max(1, int(min_cagr_days))
    ref_base_nav = float(base_nav) if (math.isfinite(float(base_nav)) and float(base_nav) > 0) else 10.0

    if not clean:
        return {
            "method": "TWR_EOD_NAV",
            "base_nav": ref_base_nav,
            "from_inception": bool(from_inception),
            "points_count": 0,
            "calendar_days": 0,
            "start_date": None,
            "end_date": None,
            "start_nav": None,
            "end_nav": None,
            "start_equity": None,
            "end_equity": None,
            "total_net_cashflow_thb": 0.0,
            "return_thb": None,
            "return_pct": None,
            "cagr_pct": None,
            "cagr_ready": False,
            "cagr_min_days": min_days,
            "cagr_days_elapsed": 0,
            "max_drawdown_pct": None,
            "max_dd_peak_date": None,
            "max_dd_trough_date": None,
            "max_dd_peak_nav": None,
            "max_dd_trough_nav": None,
        }

    start_d, start_str, start_nav, start_val, _, _ = clean[0]
    end_d, end_str, end_nav, end_val, _, end_cum_gain = clean[-1]
    cal_days = max(0, (end_d - start_d).days)
    pts_count = len(clean)
    total_cf = round(sum(item[4] for item in clean[1:]), 2)

    if pts_count < 2 and not from_inception:
        return {
            "method": "TWR_EOD_NAV",
            "base_nav": ref_base_nav,
            "from_inception": False,
            "points_count": 1,
            "calendar_days": 0,
            "start_date": start_str,
            "end_date": end_str,
            "start_nav": round(start_nav, 4),
            "end_nav": round(end_nav, 4),
            "start_equity": start_val,
            "end_equity": end_val,
            "total_net_cashflow_thb": 0.0,
            "return_thb": 0.0,
            "return_pct": None,
            "cagr_pct": None,
            "cagr_ready": False,
            "cagr_min_days": min_days,
            "cagr_days_elapsed": 0,
            "max_drawdown_pct": None,
            "max_dd_peak_date": None,
            "max_dd_trough_date": None,
            "max_dd_peak_nav": None,
            "max_dd_trough_nav": None,
        }

    if from_inception:
        ref_nav = ref_base_nav
        ret_pct = round(((end_nav / ref_nav) - 1.0) * 100.0, 2)
        if end_cum_gain is not None:
            ret_thb = end_cum_gain
        else:
            ret_thb = round((end_val - start_val) - total_cf, 2)
        peak_nav = max(ref_base_nav, start_nav)
        peak_date_str = start_str
    else:
        ref_nav = start_nav
        ret_pct = round(((end_nav / start_nav) - 1.0) * 100.0, 2)
        ret_thb = round((end_val - start_val) - total_cf, 2)
        peak_nav = start_nav
        peak_date_str = start_str

    max_dd = 0.0
    max_dd_peak_date: Optional[str] = None
    max_dd_trough_date: Optional[str] = None
    max_dd_peak_nav: Optional[float] = None
    max_dd_trough_nav: Optional[float] = None

    for _, d_str, nav, _, _, _ in clean:
        if nav >= peak_nav:
            peak_nav = nav
            peak_date_str = d_str
        else:
            dd_pct = ((nav - peak_nav) / peak_nav) * 100.0
            if dd_pct < max_dd:
                max_dd = dd_pct
                max_dd_peak_date = peak_date_str
                max_dd_trough_date = d_str
                max_dd_peak_nav = round(peak_nav, 4)
                max_dd_trough_nav = round(nav, 4)

    rounded_dd = round(max_dd, 2)
    if rounded_dd == 0.0:
        rounded_dd = 0.0
        max_dd_peak_date = None
        max_dd_trough_date = None
        max_dd_peak_nav = None
        max_dd_trough_nav = None

    cagr_ready = cal_days >= min_days and ref_nav > 0 and end_nav > 0
    cagr_pct = (
        round((((end_nav / ref_nav) ** (365.25 / cal_days)) - 1.0) * 100.0, 2)
        if cagr_ready
        else None
    )

    return {
        "method": "TWR_EOD_NAV",
        "base_nav": ref_base_nav,
        "from_inception": bool(from_inception),
        "points_count": pts_count,
        "calendar_days": cal_days,
        "start_date": start_str,
        "end_date": end_str,
        "start_nav": round(ref_nav, 4),
        "end_nav": round(end_nav, 4),
        "start_equity": start_val,
        "end_equity": end_val,
        "total_net_cashflow_thb": total_cf,
        "return_thb": ret_thb,
        "return_pct": ret_pct,
        "cagr_pct": cagr_pct,
        "cagr_ready": cagr_ready,
        "cagr_min_days": min_days,
        "cagr_days_elapsed": cal_days,
        "max_drawdown_pct": rounded_dd,
        "max_dd_peak_date": max_dd_peak_date,
        "max_dd_trough_date": max_dd_trough_date,
        "max_dd_peak_nav": max_dd_peak_nav,
        "max_dd_trough_nav": max_dd_trough_nav,
    }


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _format_csv_text(rows: List[Dict[str, Any]]) -> str:
    import io

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        out: Dict[str, Any] = {}
        for col in CSV_COLUMNS:
            val = row.get(col)
            if val is None:
                out[col] = ""
            elif col == "selected_accounts" and isinstance(val, list):
                out[col] = ",".join(str(x) for x in val)
            elif col == "partial":
                out[col] = "true" if val else "false"
            else:
                out[col] = val
        writer.writerow(out)
    return buf.getvalue()


class NetEquityHistoryService:
    """Thread-safe / single-writer daily Net Equity upsert store."""

    def _json_path(self) -> Path:
        return Path(getattr(settings, "NET_EQUITY_HISTORY_JSON_PATH", "data/net_equity_history.json"))

    def _csv_path(self) -> Path:
        return Path(getattr(settings, "NET_EQUITY_HISTORY_CSV_PATH", "data/net_equity_history.csv"))

    def _mirror_csv_path(self) -> Optional[Path]:
        raw = str(getattr(settings, "NET_EQUITY_MIRROR_CSV_PATH", "") or "").strip()
        if not raw:
            return None
        return Path(raw)

    def _load_entries(self) -> List[Dict[str, Any]]:
        path = self._json_path()
        if not path.exists():
            return []
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("entries"), list):
                return [e for e in payload["entries"] if isinstance(e, dict) and e.get("date")]
            if isinstance(payload, list):
                return [e for e in payload if isinstance(e, dict) and e.get("date")]
        except Exception as exc:
            logger.warning("[NetEquityHistory] Failed loading %s: %s", path, exc)
        return []

    def _persist_entries(self, entries: List[Dict[str, Any]]) -> Dict[str, Optional[str]]:
        # Sort chronologically ascending in CSV/JSON storage so graphing tools read oldest->newest directly
        ordered = sorted(entries, key=lambda r: str(r.get("date") or ""))
        now_iso = datetime.now(_BKK_TZ).isoformat(timespec="seconds")

        json_path = self._json_path()
        csv_path = self._csv_path()
        _atomic_write_text(
            json_path,
            json.dumps({"updated_at": now_iso, "entries": ordered}, ensure_ascii=False, indent=2),
        )
        csv_text = _format_csv_text(ordered)
        _atomic_write_text(csv_path, csv_text)

        mirrored: Optional[str] = None
        mirror_path = self._mirror_csv_path()
        if mirror_path and mirror_path.parent.exists() and mirror_path.parent.is_dir():
            try:
                _atomic_write_text(mirror_path, csv_text)
                mirrored = str(mirror_path)
            except Exception as exc:
                logger.warning("[NetEquityHistory] Mirror write skipped %s: %s", mirror_path, exc)

        return {
            "json_path": str(json_path),
            "csv_path": str(csv_path),
            "mirror_csv_path": mirrored,
        }

    def record_daily_net_equity(
        self,
        *,
        date_str: str,
        overview: Optional[Dict[str, Any]],
        counts: Optional[Dict[str, Any]] = None,
        source: str = "eod",
        recorded_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Upsert one daily Net Equity record for ``date_str`` (`YYYY-MM-DD`)."""
        summary = (overview or {}).get("summary") or {}
        accounts = (overview or {}).get("accounts") or []
        by_key = {
            str(a.get("key") or ""): a
            for a in accounts
            if isinstance(a, dict) and a.get("key")
        }

        def _acct_field(key: str, field: str) -> Optional[float]:
            info = by_key.get(key)
            if not isinstance(info, dict) or not info.get("available"):
                return None
            return _round_opt(info.get(field))

        def _acct_eq(key: str) -> Optional[float]:
            return _acct_field(key, "net_equity")

        selected = summary.get("selected_accounts")
        if not isinstance(selected, list):
            selected = [
                str(a.get("key"))
                for a in accounts
                if isinstance(a, dict) and a.get("selected_in_routing") and a.get("key")
            ]

        selected_keys: List[str] = []
        for s in selected:
            if isinstance(s, dict):
                k = s.get("key") or s.get("account") or s.get("broker")
                if k:
                    selected_keys.append(str(k))
            elif s:
                selected_keys.append(str(s))

        entry: Dict[str, Any] = {
            "date": str(date_str),
            "total_net_equity": _round_opt(summary.get("total_net_equity")),
            "kss_margin_net_equity": _acct_eq("kss_margin"),
            "kss_cash_net_equity": _acct_eq("kss_cash"),
            "lib_cash_net_equity": _acct_eq("lib_cash"),
            "lib_cash_balance": _acct_field("lib_cash", "cash_balance"),
            "lib_line_available": _acct_field("lib_cash", "line_available"),
            "lib_long_mv": _acct_field("lib_cash", "long_market_value"),
            "kss_margin_cash_balance": _acct_field("kss_margin", "cash_balance"),
            "kss_margin_long_mv": _acct_field("kss_margin", "long_market_value"),
            "kss_margin_short_liability": _acct_field("kss_margin", "short_liability"),
            "total_cash_balance": _round_opt(summary.get("total_cash_balance")),
            "total_long_mv": _round_opt(summary.get("total_long_market_value")),
            "total_short_liability": _round_opt(summary.get("total_short_liability")),
            "selected_accounts": selected_keys,
            "partial": bool(summary.get("partial", overview is None)),
            "matched_orders": int((counts or {}).get("matched") or 0),
            "open_orders": int((counts or {}).get("open") or 0),
            "source": str(source or "eod"),
            "recorded_at": recorded_at or datetime.now(_BKK_TZ).isoformat(timespec="seconds"),
        }

        existing_list = self._load_entries()
        existing_same = next((e for e in existing_list if str(e.get("date") or "") == str(date_str)), None)
        if entry["total_net_equity"] is None and isinstance(existing_same, dict) and existing_same.get("total_net_equity") is not None:
            # Never erase an earlier verified intraday/EOD Net Equity snapshot if CDP is offline on a later re-run
            paths = {
                "json_path": str(self._json_path()),
                "csv_path": str(self._csv_path()),
                "mirror_csv_path": str(self._mirror_csv_path()) if self._mirror_csv_path() else None,
            }
            return {**existing_same, "preserved_existing": True, "paths": paths}

        entries = [e for e in existing_list if str(e.get("date") or "") != str(date_str)]
        entries.append(entry)
        paths = self._persist_entries(entries)
        return {**entry, "paths": paths}

    def get_entry_for_date(self, date_str: str) -> Optional[Dict[str, Any]]:
        for e in self._load_entries():
            if str(e.get("date") or "") == str(date_str):
                return e
        return None

    def _trust_summary_path(self) -> Optional[Path]:
        env_override = (os.environ.get("TRUST_FUND_SUMMARY_PATH") or "").strip()
        if env_override:
            return Path(env_override)
        cfg_explicit = str(getattr(settings, "TRUST_FUND_SUMMARY_JSON_PATH", "") or "").strip()
        if cfg_explicit:
            return Path(cfg_explicit)
        json_p = self._json_path()
        sibling = json_p.parent / "trust_fund_summary.json"
        if os.environ.get("PYTEST_CURRENT_TEST"):
            # Under pytest, only read sibling when NET_EQUITY_HISTORY_JSON_PATH was redirected away from repo data/
            if str(json_p) == "data/net_equity_history.json":
                return None
            return sibling if sibling.is_file() else None
        return sibling

    def _load_trust_fund_performance(self) -> Dict[str, Any]:
        path = self._trust_summary_path()
        if path is None or not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("fund_performance"), dict):
                return raw["fund_performance"]
        except Exception as exc:
            logger.warning("[NetEquityHistory] Failed loading trust_fund_summary %s: %s", path, exc)
        return {}

    def get_history(self, *, limit: int = 90) -> Dict[str, Any]:
        all_entries = sorted(self._load_entries(), key=lambda r: str(r.get("date") or ""))
        entries = list(all_entries)
        if limit > 0 and len(entries) > limit:
            entries = entries[-limit:]

        fp = self._load_trust_fund_performance()
        raw_fund_entries = fp.get("entries") if isinstance(fp.get("entries"), list) else []
        all_fund_entries = sorted(
            [e for e in raw_fund_entries if isinstance(e, dict) and e.get("date") and e.get("fund_nav") is not None],
            key=lambda r: str(r.get("date") or ""),
        )
        fund_entries = list(all_fund_entries)
        if limit > 0 and len(fund_entries) > limit:
            fund_entries = fund_entries[-limit:]

        base_nav = float(fp.get("base_nav") or 10.0)
        from_inception = bool(
            fund_entries and all_fund_entries and fund_entries[0].get("date") == all_fund_entries[0].get("date")
        )
        fund_as_of = (
            str(fp.get("as_of") or "").strip()[:10]
            or (str(all_fund_entries[-1].get("date") or "")[:10] if all_fund_entries else None)
        )
        latest_broker_date = (
            str(all_entries[-1].get("date") or "")[:10]
            if all_entries
            else None
        )
        fund_nav_status = {
            "available": bool(all_fund_entries),
            "method": str(fp.get("method") or "TWR_EOD_NAV"),
            "base_nav": base_nav,
            "inception_date": (
                str(fp.get("inception_date") or "").strip()[:10]
                or (str(all_fund_entries[0].get("date") or "")[:10] if all_fund_entries else None)
            ),
            "as_of": fund_as_of,
            "latest_broker_date": latest_broker_date,
            "pending_eod_reconcile": bool(
                latest_broker_date and fund_as_of and latest_broker_date > fund_as_of
            ),
        }

        return {
            "count": len(entries),
            "total_entries": len(all_entries),
            "metrics": compute_equity_metrics(entries),
            "fund_nav_history": fund_entries,
            "fund_metrics": compute_fund_nav_metrics(
                fund_entries,
                from_inception=from_inception,
                base_nav=base_nav,
            ),
            "fund_nav_status": fund_nav_status,
            "csv_path": str(self._csv_path()),
            "json_path": str(self._json_path()),
            "mirror_csv_path": str(self._mirror_csv_path()) if self._mirror_csv_path() else None,
            "entries": entries,
        }


net_equity_history = NetEquityHistoryService()
