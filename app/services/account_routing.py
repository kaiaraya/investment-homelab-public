"""Persistent default broker/account routing for Short (Cover) vs Long (Buy/Sell)."""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_DEFAULT_PATH = os.path.join("data", "account_routing.json")


def _lib_account_no() -> str:
    """Resolve 7-digit Liberator account number from settings."""
    from app.core.config import settings

    raw = str(getattr(settings, "LIBERATOR_ACCOUNT_NO", "") or "").strip()
    m = re.search(r"\b(\d{7})\b", raw)
    if m:
        return m.group(1)
    digits = re.sub(r"\D", "", raw)
    return digits[:7] if len(digits) >= 7 else ""


def _kss_account_no(kind: str) -> str:
    """Resolve KSS account number ('margin' or 'cash') from settings."""
    from app.core.config import settings

    attr = "STREAMING_ACCOUNT_NO_MARGIN" if kind == "margin" else "STREAMING_ACCOUNT_NO_CASH"
    return str(getattr(settings, attr, "") or "").strip()


def _fmt_acct_label(base: str, acct_no: str) -> str:
    return f"{base} ({acct_no})" if acct_no else base


def _build_route_options() -> Dict[str, List[Dict[str, str]]]:
    lib_acct = _lib_account_no()
    kss_margin = _kss_account_no("margin")
    return {
        "short": [
            {"broker": "kss", "account": "margin", "value": "kss:margin", "label": _fmt_acct_label("Krungsri · Margin", kss_margin)},
        ],
        "long": [
            {"broker": "lib", "account": "cash", "value": "lib:cash", "label": _fmt_acct_label("Liberator · Cash", lib_acct)},
        ],
    }

_BROKER_ALIASES: Dict[str, str] = {
    "kss": "kss",
    "krungsri": "kss",
    "trademan": "kss",
    "lib": "lib",
    "liberator": "lib",
}

_ALLOWED_SHORT_ROUTES: Tuple[Tuple[str, str], ...] = (("kss", "margin"),)
_ALLOWED_LONG_ROUTES: Tuple[Tuple[str, str], ...] = (("lib", "cash"),)

LOCKED_ROUTE_ERROR_MSG = (
    "ระบบล็อกบัญชีถาวร: ฝั่ง Long (ซื้อ/ขาย) ใช้ Liberator Cash "
    "และฝั่ง Short (Cover) ใช้ Krungsri Margin เท่านั้น"
)

ROUTE_OPTIONS: Dict[str, List[Dict[str, str]]] = _build_route_options()

DEFAULT_ROUTING: Dict[str, Any] = {
    "short_broker": "kss",
    "short_account": "margin",
    "long_broker": "lib",
    "long_account": "cash",
    "updated_at": None,
}


def _resolve_path(path: Optional[str] = None) -> Path:
    raw = path or os.environ.get("ACCOUNT_ROUTING_PATH") or _DEFAULT_PATH
    return Path(raw)


def _norm_broker(val: Any, fallback: str) -> str:
    raw = str(val or "").strip().lower()
    if raw in _BROKER_ALIASES:
        return _BROKER_ALIASES[raw]
    if not raw:
        return fallback
    raise ValueError(f"ไม่รองรับโบรกเกอร์ '{val}'")


def _norm_account(val: Any, fallback: str) -> str:
    raw = str(val or "").strip().lower()
    if raw in ("margin", "cash"):
        return raw
    if not raw:
        return fallback
    raise ValueError(f"ไม่รองรับประเภทบัญชี '{val}'")


def _validate_pair(kind: str, broker: str, account: str) -> Tuple[str, str]:
    allowed = _ALLOWED_SHORT_ROUTES if kind == "short" else _ALLOWED_LONG_ROUTES
    pair = (broker, account)
    if pair not in allowed:
        if kind == "short":
            margin_lbl = _fmt_acct_label("Krungsri Margin", _kss_account_no("margin"))
            raise ValueError(
                f"ระบบล็อกบัญชีถาวร: บัญชีหลักสำหรับ Short (Cover) รองรับเฉพาะ {margin_lbl}"
            )
        lib_lbl = _fmt_acct_label("Liberator Cash", _lib_account_no())
        raise ValueError(
            f"ระบบล็อกบัญชีถาวร: บัญชีหลักสำหรับ Long (ซื้อ/ขาย) รองรับเฉพาะ {lib_lbl} "
            f"(ไม่รองรับ {broker.upper()} {account})"
        )
    return pair


def get_account_routing(path: Optional[str] = None) -> Dict[str, Any]:
    """Load persisted Short/Long primary account routing (locked; fail-safe legacy coercion)."""
    cfg = dict(DEFAULT_ROUTING)
    fp = _resolve_path(path)
    if fp.exists():
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                try:
                    sb = _norm_broker(raw.get("short_broker"), cfg["short_broker"])
                    sa = _norm_account(raw.get("short_account"), cfg["short_account"])
                    cfg["short_broker"], cfg["short_account"] = _validate_pair("short", sb, sa)
                except ValueError as exc:
                    logger.warning(
                        "Legacy/non-locked short account_routing in %s (%s); coerced to kss:margin",
                        fp,
                        exc,
                    )
                    cfg["short_broker"], cfg["short_account"] = _ALLOWED_SHORT_ROUTES[0]

                try:
                    lb = _norm_broker(raw.get("long_broker"), cfg["long_broker"])
                    la = _norm_account(raw.get("long_account"), cfg["long_account"])
                    cfg["long_broker"], cfg["long_account"] = _validate_pair("long", lb, la)
                except ValueError as exc:
                    logger.warning(
                        "Legacy/non-locked long account_routing in %s (%s); coerced to lib:cash",
                        fp,
                        exc,
                    )
                    cfg["long_broker"], cfg["long_account"] = _ALLOWED_LONG_ROUTES[0]

                cfg["updated_at"] = raw.get("updated_at")
            else:
                logger.warning("Invalid account_routing format in %s; using locked defaults", fp)
        except Exception as exc:
            logger.warning("Failed to load account_routing from %s (%s); using locked defaults", fp, exc)
            cfg = dict(DEFAULT_ROUTING)
    return {
        **cfg,
        "locked": True,
        "options": _build_route_options(),
    }


def save_account_routing(
    *,
    short_broker: str = "kss",
    short_account: str = "margin",
    long_broker: str = "lib",
    long_account: str = "cash",
    path: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate and atomically persist primary Short/Long account routing (permanently locked)."""
    sb = _norm_broker(short_broker, "kss")
    sa = _norm_account(short_account, "margin")
    lb = _norm_broker(long_broker, "lib")
    la = _norm_account(long_account, "cash")
    sb, sa = _validate_pair("short", sb, sa)
    lb, la = _validate_pair("long", lb, la)

    payload: Dict[str, Any] = {
        "short_broker": sb,
        "short_account": sa,
        "long_broker": lb,
        "long_account": la,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    fp = _resolve_path(path)
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(fp)
    return {
        **payload,
        "locked": True,
        "options": _build_route_options(),
    }


def default_route_for_side(side: str, path: Optional[str] = None) -> Tuple[str, str]:
    """Return ``(broker, account)`` default for the given order side."""
    cfg = get_account_routing() if path is None else get_account_routing(path=path)
    clean_side = (side or "").strip().lower()
    if clean_side in ("short", "cover"):
        return str(cfg["short_broker"]), str(cfg["short_account"])
    return str(cfg["long_broker"]), str(cfg["long_account"])


def enforce_locked_route_for_side(
    side: str,
    broker: Optional[str] = None,
    account: Optional[str] = None,
) -> Tuple[str, str]:
    """Enforce permanent locked broker/account routing for an order side.

    - Long (``buy`` / ``sell``): permanently locked to ``("lib", "cash")``.
    - Short (``short`` / ``cover``): permanently locked to ``("kss", "margin")``.
    """
    clean_side = (side or "").strip().lower()
    if clean_side in ("short", "cover"):
        locked_pair = _ALLOWED_SHORT_ROUTES[0]
    elif clean_side in ("buy", "sell", "long"):
        locked_pair = _ALLOWED_LONG_ROUTES[0]
    else:
        raise ValueError(f"ไม่รองรับฝั่งคำสั่ง '{side}' (ต้องเป็น buy/sell/short/cover)")

    locked_broker, locked_account = locked_pair
    if not str(broker or "").strip() and not str(account or "").strip():
        return locked_broker, locked_account

    norm_b = _norm_broker(broker, locked_broker)
    norm_a = _norm_account(account, locked_account)
    if (norm_b, norm_a) != locked_pair:
        raise ValueError(LOCKED_ROUTE_ERROR_MSG)
    return locked_broker, locked_account
