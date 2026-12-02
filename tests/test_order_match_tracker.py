"""Unit tests for Piggyback-Only Order Match & Rejection Tracker."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo
import pytest

from app.core.config import settings
from app.services.miniapp_inbox import miniapp_inbox
from app.services.order_match_tracker import OrderMatchTracker

_BKK = ZoneInfo("Asia/Bangkok")


@pytest.mark.asyncio
async def test_midday_baseline_seed_does_not_spam_then_batches_new_fills(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ORDER_MATCH_TRACKER_STATE_PATH", str(tmp_path / "tracker.json"))
    monkeypatch.setattr(settings, "NOTIFICATION_SETTINGS_PATH", str(tmp_path / "notif.json"))
    monkeypatch.setattr(settings, "MINIAPP_INBOX_STATE_PATH", str(tmp_path / "inbox.json"))
    monkeypatch.setattr(settings, "LINE_NOTIFY_TARGET_USER_ID", "U_TEST_1TO1")

    clock = [datetime(2026, 11, 20, 11, 15, tzinfo=_BKK)]
    tracker = OrderMatchTracker(clock_fn=lambda: clock[0])

    # 1. Mid-day initial observation seeds existing matched orders silently
    seed_res = await tracker.observe_orders(
        [
            {"broker": "kss", "order_no": "1001", "symbol": "PTT", "side": "BUY", "volume": 1000, "matched_volume": 1000, "balance": 0, "price": 34.5, "status": "Matched", "kind": "matched"},
            {"broker": "lib", "order_no": "2001", "symbol": "AOT", "side": "SELL", "volume": 500, "matched_volume": 0, "balance": 500, "price": 62.0, "status": "Open", "kind": "open"},
        ],
        source="fetch_orders_overview",
    )
    assert seed_res["seeded_only"] is True
    assert seed_res["newly_matched"] == 0
    assert (await miniapp_inbox.list_items())["total"] == 0

    # 2. Two orders match in next observation -> batched into ONE notification
    obs_res = await tracker.observe_orders(
        [
            {"broker": "kss", "order_no": "1001", "symbol": "PTT", "side": "BUY", "volume": 1000, "matched_volume": 1000, "balance": 0, "price": 34.5, "status": "Matched", "kind": "matched"},
            {"broker": "lib", "order_no": "2001", "symbol": "AOT", "side": "SELL", "volume": 500, "matched_volume": 500, "balance": 0, "price": 62.0, "status": "Matched", "kind": "matched"},
            {"broker": "kss", "order_no": "1002", "symbol": "VGI", "side": "SHORT", "volume": 2000, "matched_volume": 2000, "balance": 0, "price": 2.12, "status": "Matched", "kind": "matched"},
        ],
        source="fetch_orders_overview",
    )
    assert obs_res["seeded_only"] is False
    assert obs_res["newly_matched"] == 2
    inbox = await miniapp_inbox.list_items()
    assert inbox["total"] == 1
    assert "Order Matched 2 รายการ" in inbox["items"][0]["title"]
    assert "AOT" in inbox["items"][0]["body"]
    assert "VGI" in inbox["items"][0]["body"]

    # 3. Same snapshot again -> 0 duplicates
    obs_again = await tracker.observe_orders(
        [
            {"broker": "lib", "order_no": "2001", "symbol": "AOT", "side": "SELL", "volume": 500, "matched_volume": 500, "balance": 0, "price": 62.0, "status": "Matched", "kind": "matched"},
        ]
    )
    assert obs_again["newly_matched"] == 0
    assert (await miniapp_inbox.list_items())["total"] == 1


@pytest.mark.asyncio
async def test_mark_order_submitted_prevents_swallowing_and_tracks_partial_and_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ORDER_MATCH_TRACKER_STATE_PATH", str(tmp_path / "tracker.json"))
    monkeypatch.setattr(settings, "NOTIFICATION_SETTINGS_PATH", str(tmp_path / "notif.json"))
    monkeypatch.setattr(settings, "MINIAPP_INBOX_STATE_PATH", str(tmp_path / "inbox.json"))
    monkeypatch.setattr(settings, "LINE_NOTIFY_TARGET_USER_ID", "U_TEST_1TO1")

    clock = [datetime(2026, 11, 20, 10, 30, tzinfo=_BKK)]
    tracker = OrderMatchTracker(clock_fn=lambda: clock[0])

    # Mark submitted before first observation
    tracker.mark_order_submitted("kss", "PTG", "SHORT")

    # Partial fill (300/1000) + Rejected order
    res1 = await tracker.observe_orders(
        [
            {"broker": "kss", "order_no": "3001", "symbol": "PTG", "side": "SHORT", "volume": 1000, "matched_volume": 300, "balance": 700, "price": 8.5, "status": "Partially Matched", "kind": "partial"},
            {"broker": "kss", "order_no": "3002", "symbol": "DOHOME", "side": "BUY", "volume": 500, "matched_volume": 0, "balance": 0, "price": 9.1, "status": "Rejected", "kind": "rejected"},
        ]
    )
    assert res1["seeded_only"] is False
    assert res1["newly_matched"] == 1
    assert res1["newly_rejected"] == 1
    assert (await miniapp_inbox.list_items())["total"] == 2

    # Remaining 700 matches (matched_volume increases 300 -> 1000)
    res2 = await tracker.observe_orders(
        [
            {"broker": "kss", "order_no": "3001", "symbol": "PTG", "side": "SHORT", "volume": 1000, "matched_volume": 1000, "balance": 0, "price": 8.5, "status": "Matched", "kind": "matched"},
            {"broker": "kss", "order_no": "3002", "symbol": "DOHOME", "side": "BUY", "volume": 500, "matched_volume": 0, "balance": 0, "price": 9.1, "status": "Rejected", "kind": "rejected"},
        ]
    )
    assert res2["newly_matched"] == 1
    assert res2["newly_rejected"] == 0

    # Next trading day resets state cleanly
    clock[0] = datetime(2026, 11, 23, 10, 0, tzinfo=_BKK)
    res_next_day = await tracker.observe_orders(
        [
            {"broker": "kss", "order_no": "3001", "symbol": "PTG", "side": "SHORT", "volume": 1000, "matched_volume": 1000, "balance": 0, "price": 8.5, "status": "Matched", "kind": "matched"},
        ]
    )
    assert res_next_day["newly_matched"] == 1
