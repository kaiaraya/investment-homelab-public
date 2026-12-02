"""SBL lot reconciliation — the broker ledger is the source of truth.

Our ``sbl_borrow_lots`` table is a convenience cache: it carries the fee rate,
the return history and the tax metadata that MainSBL does not hand back. It is
*not* authoritative for "how much am I still short of", because a borrow can be
executed in the SBL window without our postback ever persisting a row (the DOM
submit succeeds and the response parse fails), and a returned lot quietly
disappears from the broker while our row stays ACTIVE forever.

So before every ``/sbl`` display — and before any ``all`` volume resolve — we
reconcile the table against ``active_borrow_transactions`` straight off the
MainSBL page:

* a ref_no the broker reports but we do not store  → insert it
* a ref_no we store but the broker no longer has   → close it (FULLY_RETURNED)
* a row we store with more shares than the broker  → clamp ``remaining_qty``

Destructive closes are refused when the scrape comes back empty or non-live, so
a broken DOM can never wipe the book.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from app.db.models import SBLBorrowLot

logger = logging.getLogger(__name__)

DEFAULT_FEE_RATE = 3.50
LIVE_SOURCES = {"sbl_read_cdp"}
DEFAULT_SBL_LOTS_LEDGER_PATH = Path("data/sbl_lots_ledger.json")
DEFAULT_KRUNGSRI_SBL_CACHE_PATH = Path("data/krungsri_sbl_realtime.json")


def _parse_tran_date(raw: Any) -> Optional[date]:
    """MainSBL hands back ``DD/MM/YYYY``; be forgiving about anything else."""
    text = str(raw or "").strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _as_int(value: Any) -> int:
    try:
        return int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError):
        return 0


def _as_float(value: Any) -> Optional[float]:
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


async def reconcile_sbl_lots(db: Any, force_browser: bool = False) -> Dict[str, Any]:
    """Upsert ``sbl_borrow_lots`` from the live MainSBL borrow ledger.

    Returns a report dict; ``ok=False`` means nothing was written (fail-closed).
    """
    from app.brokers.krungsri.sbl_realtime_driver import krungsri_sbl_driver

    try:
        snap = await krungsri_sbl_driver.scrape_full_pool(force_browser=force_browser)
    except Exception as exc:  # noqa: BLE001 — never break a read command
        logger.warning("SBL reconcile: scrape failed: %s", exc)
        return {"ok": False, "code": "SBL_SCRAPE_FAILED", "reason": str(exc)}

    if not snap.get("success"):
        return {"ok": False, "code": "SBL_SCRAPE_FAILED",
                "reason": snap.get("message") or "scrape_full_pool returned success=false"}

    source = str(snap.get("source") or "")
    if source and source not in LIVE_SOURCES:
        return {"ok": False, "code": "SBL_NOT_LIVE",
                "reason": f"ledger source was {source!r}, not live CDP"}

    txs: List[Dict[str, Any]] = list(snap.get("active_borrow_transactions") or [])
    res = await db.execute(select(SBLBorrowLot))
    existing = list(res.scalars().all())
    by_tx = {str(lot.broker_tx_id): lot for lot in existing if lot.broker_tx_id}

    if not txs:
        if any(lot.status in ("ACTIVE", "PARTIAL_RETURNED") for lot in existing):
            # Broker says "nothing outstanding" while we hold live rows. Either
            # every position was returned or the table failed to render. We
            # cannot tell the two apart, so refuse to close the book.
            return {"ok": False, "code": "SBL_LEDGER_EMPTY",
                    "reason": "ledger returned 0 active borrows; refusing to close local lots"}
        return {"ok": True, "created": 0, "updated": 0, "closed": 0, "source": source}

    seen: set[str] = set()
    created = updated = closed = 0

    for tx in txs:
        ref = str(tx.get("ref_no") or "").strip()
        symbol = str(tx.get("symbol") or "").strip().upper()
        qty = _as_int(tx.get("quantity"))
        if not ref or not symbol or qty <= 0:
            logger.warning("SBL reconcile: skipping malformed ledger row %s", tx)
            continue

        # The grid keeps returned/expired contracts listed with a Close Date and no
        # return action. Treat them as closed instead of refreshing remaining_qty to
        # the full borrowed quantity (that resurrected returned lots like MINT B494819).
        close_date_raw = str(tx.get("close_date") or "").strip()
        if close_date_raw:
            lot = by_tx.get(ref)
            if lot and lot.status in ("ACTIVE", "PARTIAL_RETURNED"):
                lot.remaining_qty = 0
                lot.status = "FULLY_RETURNED"
                lot.return_date = _parse_tran_date(close_date_raw) or date.today()
                closed += 1
            continue

        seen.add(ref)

        borrow_date = _parse_tran_date(tx.get("tran_date")) or date.today()
        price = _as_float(tx.get("borrow_price"))

        lot = by_tx.get(ref)
        if lot is None:
            db.add(SBLBorrowLot(
                lot_id=f"SBL-{symbol}-{ref}",
                broker_tx_id=ref,
                symbol=symbol,
                borrow_qty=qty,
                remaining_qty=qty,
                borrow_price=price,
                borrow_fee_rate=DEFAULT_FEE_RATE,
                borrow_date=borrow_date,
                status="ACTIVE",
            ))
            created += 1
            continue

        # Never let the cache claim more outstanding shares than the broker holds.
        if lot.remaining_qty != qty:
            lot.remaining_qty = qty
            updated += 1
        if lot.borrow_qty < qty:
            lot.borrow_qty = qty
            updated += 1
        if price and lot.borrow_price != price:
            lot.borrow_price = price
            updated += 1
        if lot.status not in ("ACTIVE", "PARTIAL_RETURNED"):
            lot.status = "PARTIAL_RETURNED" if lot.remaining_qty < lot.borrow_qty else "ACTIVE"
            updated += 1

    for lot in existing:
        ref = str(lot.broker_tx_id or "").strip()
        if ref and ref in seen:
            continue
        if lot.status not in ("ACTIVE", "PARTIAL_RETURNED"):
            continue
        lot.status = "FULLY_RETURNED"
        lot.remaining_qty = 0
        lot.return_date = lot.return_date or date.today()
        closed += 1

    if created or updated or closed:
        await db.commit()

    await export_sbl_lots_ledger_snapshot(db)

    logger.info("SBL reconcile: +%d created, %d updated, %d closed (source=%s)",
                created, updated, closed, source)
    return {"ok": True, "created": created, "updated": updated,
            "closed": closed, "source": source, "ledger_rows": len(txs)}


async def export_sbl_lots_ledger_snapshot(
    db: Any,
    output_path: Optional[Path] = None,
    realtime_cache_path: Optional[Path] = None,
) -> Optional[Path]:
    """Export atomic JSON snapshot of SBL borrow/return lots for a14s-trust accounting sync."""
    if output_path is None and "PYTEST_CURRENT_TEST" in os.environ:
        return None
    target_path = Path(output_path or DEFAULT_SBL_LOTS_LEDGER_PATH)
    cache_path = Path(realtime_cache_path or DEFAULT_KRUNGSRI_SBL_CACHE_PATH)

    try:
        res = await db.execute(select(SBLBorrowLot).order_by(SBLBorrowLot.borrow_date.asc(), SBLBorrowLot.lot_id.asc()))
        rows: List[SBLBorrowLot] = list(res.scalars().all())
    except Exception as exc:  # noqa: BLE001
        logger.warning("export_sbl_lots_ledger_snapshot DB read skipped: %s", exc)
        return None

    rt_active_by_ref: Dict[str, Dict[str, Any]] = {}
    rt_rate_by_sym: Dict[str, float] = {}
    if cache_path.is_file():
        try:
            rt_raw = json.loads(cache_path.read_text(encoding="utf-8"))
            for tx in rt_raw.get("active_borrow_transactions") or []:
                ref = str(tx.get("ref_no") or "").strip()
                if ref:
                    rt_active_by_ref[ref] = tx
            for inv in rt_raw.get("inventory") or []:
                sym = str(inv.get("symbol") or "").strip().upper()
                rate_v = _as_float(inv.get("borrow_fee_pct"))
                if sym and rate_v and rate_v > 0:
                    rt_rate_by_sym[sym] = rate_v
        except Exception:  # noqa: BLE001
            pass

    # Index child split tickets (e.g. B495448/1) from both DB rows and live MainSBL cache
    children_by_parent: Dict[str, List[Dict[str, Any]]] = {}
    seen_child_refs: set[str] = set()
    for lot in rows:
        ref = str(lot.broker_tx_id or "").strip()
        if "/" in ref:
            parent_ref, suffix = ref.split("/", 1)
            seen_child_refs.add(ref)
            children_by_parent.setdefault(parent_ref, []).append({
                "ref_no": ref,
                "suffix": suffix,
                "borrow_qty": int(lot.borrow_qty or 0),
                "borrow_price": lot.borrow_price,
                "borrow_date": lot.borrow_date.isoformat() if lot.borrow_date else None,
            })
    for ref, tx in rt_active_by_ref.items():
        if "/" in ref and ref not in seen_child_refs:
            parent_ref, suffix = ref.split("/", 1)
            b_dt = _parse_tran_date(tx.get("tran_date"))
            children_by_parent.setdefault(parent_ref, []).append({
                "ref_no": ref,
                "suffix": suffix,
                "borrow_qty": _as_int(tx.get("quantity")),
                "borrow_price": _as_float(tx.get("borrow_price")),
                "borrow_date": b_dt.isoformat() if b_dt else None,
            })

    out_lots: List[Dict[str, Any]] = []
    seen_db_refs: set[str] = set()

    for lot in rows:
        ref = str(lot.broker_tx_id or "").strip()
        if ref:
            seen_db_refs.add(ref)
        sym = str(lot.symbol or "").strip().upper()
        b_qty = int(lot.borrow_qty or 0)
        rem_qty = int(lot.remaining_qty or 0)
        parent_ref = ref.split("/", 1)[0] if "/" in ref else ref
        is_split_child = "/" in ref

        # Determine net shares actually returned on this ticket (vs rolled over into /1 child)
        direct_children = sorted(
            children_by_parent.get(ref, []),
            key=lambda c: str(c.get("suffix") or ""),
        )
        eff_price = lot.borrow_price
        eff_return_date = lot.return_date.isoformat() if lot.return_date else None
        eff_status = str(lot.status or "ACTIVE")

        if not is_split_child and direct_children:
            first_child = direct_children[0]
            rolled_qty = int(first_child.get("borrow_qty") or 0)
            net_returned_qty = max(0, b_qty - rolled_qty)
            if eff_price is None and first_child.get("borrow_price") is not None:
                eff_price = float(first_child["borrow_price"])
            if eff_return_date is None and first_child.get("borrow_date"):
                eff_return_date = str(first_child["borrow_date"])
            if eff_status == "ACTIVE" and net_returned_qty > 0:
                eff_status = "PARTIAL_RETURNED"
                rem_qty = rolled_qty
        else:
            net_returned_qty = max(0, b_qty - rem_qty)
            if ref in rt_active_by_ref and eff_price is None:
                eff_price = _as_float(rt_active_by_ref[ref].get("borrow_price"))

        fee_rate = float(lot.borrow_fee_rate or rt_rate_by_sym.get(sym) or DEFAULT_FEE_RATE)
        out_lots.append({
            "lot_id": str(lot.lot_id),
            "ticket_no": ref,
            "parent_ticket_no": parent_ref,
            "is_split_child": is_split_child,
            "symbol": sym,
            "borrow_qty": b_qty,
            "remaining_qty": rem_qty,
            "returned_qty": net_returned_qty,
            "borrow_price": eff_price,
            "borrow_fee_rate": fee_rate,
            "borrow_date": lot.borrow_date.isoformat() if lot.borrow_date else None,
            "return_date": eff_return_date,
            "status": eff_status,
        })

    # Include any live split child from MainSBL cache not yet materialized in DB
    for ref, tx in sorted(rt_active_by_ref.items()):
        if ref in seen_db_refs:
            continue
        sym = str(tx.get("symbol") or "").strip().upper()
        qty = _as_int(tx.get("quantity"))
        if not sym or qty <= 0:
            continue
        b_dt = _parse_tran_date(tx.get("tran_date"))
        close_dt = _parse_tran_date(tx.get("close_date"))
        is_closed = bool(str(tx.get("close_date") or "").strip())
        out_lots.append({
            "lot_id": f"SBL-{sym}-{ref}",
            "ticket_no": ref,
            "parent_ticket_no": ref.split("/", 1)[0] if "/" in ref else ref,
            "is_split_child": "/" in ref,
            "symbol": sym,
            "borrow_qty": qty,
            "remaining_qty": 0 if is_closed else qty,
            "returned_qty": qty if is_closed else 0,
            "borrow_price": _as_float(tx.get("borrow_price")),
            "borrow_fee_rate": float(_as_float(tx.get("fee_rate")) or rt_rate_by_sym.get(sym) or DEFAULT_FEE_RATE),
            "borrow_date": b_dt.isoformat() if b_dt else None,
            "return_date": close_dt.isoformat() if close_dt else None,
            "status": "FULLY_RETURNED" if is_closed else "ACTIVE",
        })

    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(out_lots),
        "lots": out_lots,
    }
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(target_path.parent), prefix=".sbl_lots_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            os.replace(tmp_name, target_path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        return target_path
    except Exception as exc:  # noqa: BLE001
        logger.warning("export_sbl_lots_ledger_snapshot write failed: %s", exc)
        return None
