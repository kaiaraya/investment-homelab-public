"""``reconcile_sbl_lots`` — the broker ledger must win over our own cache."""

import json
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.db.models import SBLBorrowLot
from app.services.sbl_ledger_service import export_sbl_lots_ledger_snapshot, reconcile_sbl_lots


def _scrape(rows, source="sbl_read_cdp", success=True):
    return patch(
        "app.brokers.krungsri.sbl_realtime_driver.krungsri_sbl_driver.scrape_full_pool",
        new_callable=AsyncMock,
        return_value={
            "success": success,
            "source": source,
            "active_borrow_transactions": rows,
        },
    )


def _tx(ref, symbol, qty, price, day="02/11/2026"):
    return {
        "ref_no": ref,
        "tran_date": day,
        "symbol": symbol,
        "type": "B",
        "quantity": qty,
        "borrow_price": price,
    }


async def _lots(db):
    res = await db.execute(select(SBLBorrowLot))
    return {lot.broker_tx_id: lot for lot in res.scalars().all()}


@pytest.mark.asyncio
async def test_creates_missing_lots_and_closes_returned_ones(db_session):
    db_session.add(SBLBorrowLot(
        lot_id="SBL-OLD-B1", broker_tx_id="B1", symbol="OLD",
        borrow_qty=1000, remaining_qty=1000, borrow_price=1.0,
        borrow_date=date(2026, 10, 20), status="ACTIVE",
    ))
    await db_session.commit()

    with _scrape([_tx("B9", "TPIPP", 32000, 1.58)]):
        report = await reconcile_sbl_lots(db_session)

    assert report["ok"] is True
    assert report["created"] == 1
    assert report["closed"] == 1

    lots = await _lots(db_session)
    assert lots["B9"].remaining_qty == 32000
    assert lots["B9"].borrow_price == 1.58
    assert lots["B9"].borrow_date == date(2026, 11, 2)
    assert lots["B1"].status == "FULLY_RETURNED"
    assert lots["B1"].remaining_qty == 0


@pytest.mark.asyncio
async def test_clamps_cache_down_to_broker_quantity(db_session):
    db_session.add(SBLBorrowLot(
        lot_id="SBL-TPIPP-B9", broker_tx_id="B9", symbol="TPIPP",
        borrow_qty=32000, remaining_qty=32000, borrow_price=1.58,
        borrow_date=date(2026, 11, 2), status="ACTIVE",
    ))
    await db_session.commit()

    with _scrape([_tx("B9", "TPIPP", 12000, 1.58)]):
        report = await reconcile_sbl_lots(db_session)

    assert report["updated"] == 1
    lots = await _lots(db_session)
    assert lots["B9"].remaining_qty == 12000


@pytest.mark.asyncio
async def test_empty_ledger_never_wipes_the_book(db_session):
    db_session.add(SBLBorrowLot(
        lot_id="SBL-PTT-B1", broker_tx_id="B1", symbol="PTT",
        borrow_qty=100, remaining_qty=100, borrow_price=42.0,
        borrow_date=date(2026, 10, 29), status="ACTIVE",
    ))
    await db_session.commit()

    with _scrape([]):
        report = await reconcile_sbl_lots(db_session)

    assert report["ok"] is False
    assert report["code"] == "SBL_LEDGER_EMPTY"
    lots = await _lots(db_session)
    assert lots["B1"].status == "ACTIVE"
    assert lots["B1"].remaining_qty == 100


@pytest.mark.asyncio
async def test_non_live_source_is_refused(db_session):
    db_session.add(SBLBorrowLot(
        lot_id="SBL-PTT-B1", broker_tx_id="B1", symbol="PTT",
        borrow_qty=100, remaining_qty=100, borrow_price=42.0,
        borrow_date=date(2026, 10, 29), status="ACTIVE",
    ))
    await db_session.commit()

    with _scrape([_tx("B2", "TIDLOR", 3000, 16.4)], source="playwright_fallback"):
        report = await reconcile_sbl_lots(db_session)

    assert report["ok"] is False
    assert report["code"] == "SBL_NOT_LIVE"
    lots = await _lots(db_session)
    assert "B2" not in lots
    assert lots["B1"].status == "ACTIVE"


@pytest.mark.asyncio
async def test_scrape_failure_does_not_raise(db_session):
    with patch(
        "app.brokers.krungsri.sbl_realtime_driver.krungsri_sbl_driver.scrape_full_pool",
        new_callable=AsyncMock,
        side_effect=RuntimeError("CDP gone"),
    ):
        report = await reconcile_sbl_lots(db_session)

    assert report["ok"] is False
    assert report["code"] == "SBL_SCRAPE_FAILED"


@pytest.mark.asyncio
async def test_export_sbl_lots_ledger_snapshot_enriches_partial_split_and_full_return(db_session, tmp_path):
    db_session.add(SBLBorrowLot(
        lot_id="SBL-PTG-parent", broker_tx_id="B495448", symbol="PTG",
        borrow_qty=13100, remaining_qty=13100, borrow_price=None, borrow_fee_rate=3.5,
        borrow_date=date(2026, 11, 19), status="ACTIVE",
    ))
    db_session.add(SBLBorrowLot(
        lot_id="SBL-BJC-unmatched", broker_tx_id="B495500", symbol="BJC",
        borrow_qty=2300, remaining_qty=0, borrow_price=17.50, borrow_fee_rate=3.5,
        borrow_date=date(2026, 11, 24), return_date=date(2026, 11, 25), status="FULLY_RETURNED",
    ))
    await db_session.commit()

    rt_cache = tmp_path / "krungsri_sbl_realtime.json"
    rt_cache.write_text(json.dumps({
        "success": True,
        "active_borrow_transactions": [
            {
                "ref_no": "B495448/1",
                "tran_date": "19/11/2026",
                "symbol": "PTG",
                "quantity": 10500,
                "borrow_price": 6.92,
                "fee_rate": 3.5,
                "close_date": "",
            }
        ],
        "inventory": [{"symbol": "BJC", "borrow_fee_pct": 4.0}],
    }), encoding="utf-8")

    out_file = tmp_path / "sbl_lots_ledger.json"
    written = await export_sbl_lots_ledger_snapshot(
        db_session, output_path=out_file, realtime_cache_path=rt_cache
    )
    assert written == out_file
    payload = json.loads(out_file.read_text(encoding="utf-8"))
    by_ticket = {r["ticket_no"]: r for r in payload["lots"]}

    parent = by_ticket["B495448"]
    assert parent["is_split_child"] is False
    assert parent["returned_qty"] == 2600
    assert parent["remaining_qty"] == 10500
    assert parent["borrow_price"] == 6.92
    assert parent["return_date"] == "2026-11-19"
    assert parent["status"] == "PARTIAL_RETURNED"

    child = by_ticket["B495448/1"]
    assert child["is_split_child"] is True
    assert child["parent_ticket_no"] == "B495448"
    assert child["borrow_qty"] == 10500
    assert child["returned_qty"] == 0

    full_ret = by_ticket["B495500"]
    assert full_ret["returned_qty"] == 2300
    assert full_ret["remaining_qty"] == 0
    assert full_ret["status"] == "FULLY_RETURNED"


@pytest.mark.asyncio
async def test_persist_live_sbl_return_updates_remaining_and_status(db_session, monkeypatch):
    from contextlib import asynccontextmanager
    from app.services.broker_cdp import trading_facade

    db_session.add(SBLBorrowLot(
        lot_id="SBL-HMPRO-1", broker_tx_id="B493360", symbol="HMPRO",
        borrow_qty=6000, remaining_qty=6000, borrow_price=6.70, borrow_fee_rate=3.5,
        borrow_date=date(2026, 11, 24), status="ACTIVE",
    ))
    await db_session.commit()

    @asynccontextmanager
    async def _fake_session_local():
        yield db_session

    monkeypatch.setattr("app.db.session.AsyncSessionLocal", _fake_session_local)

    ok_partial = await trading_facade._persist_live_sbl_return(
        "HMPRO", [{"lot_id": "SBL-HMPRO-1", "ref_no": "B493360", "qty": 2500}]
    )
    assert ok_partial is True
    lots = await _lots(db_session)
    assert lots["B493360"].remaining_qty == 3500
    assert lots["B493360"].status == "PARTIAL_RETURNED"
    assert lots["B493360"].return_date is not None

    ok_full = await trading_facade._persist_live_sbl_return(
        "HMPRO", [{"lot_id": "SBL-HMPRO-1", "ref_no": "B493360", "qty": 3500}]
    )
    assert ok_full is True
    lots = await _lots(db_session)
    assert lots["B493360"].remaining_qty == 0
    assert lots["B493360"].status == "FULLY_RETURNED"
