import asyncio
import json
from unittest import mock

import pytest

from app.brokers.krungsri import sbl_realtime_driver as sbl_mod
from app.services.broker_cdp import daemon_launcher as dl_mod


def test_build_trading_runbook_sbl_payload_maps_tabs_and_xd():
    sample = {
        "success": True,
        "timestamp": "2026-11-20T10:32:53+00:00",
        "inventory": [
            {"symbol": "ADVANC", "tab": "SET50", "borrow_fee_pct": 3.5, "available_qty": 199600, "initial_margin_pct": 50},
            {"symbol": "AOT", "tab": "SET100", "borrow_fee_pct": 3.5, "available_qty": 4264700, "initial_margin_pct": 50},
            {"symbol": "BANPU", "tab": "NEWSEC", "borrow_fee_pct": 4.0, "available_qty": 50000, "initial_margin_pct": 50},
            {"symbol": "ADVANC", "tab": "SET50", "borrow_fee_pct": 3.5, "available_qty": 100, "initial_margin_pct": 50},
        ],
        "xd_xr_inventory": [
            {"symbol": "EPG", "book_date": "27/11/2026", "type": "XD"},
        ],
    }
    payload = sbl_mod.build_trading_runbook_sbl_payload(sample)
    assert payload["count"] == 3
    assert [s["group"] for s in payload["stocks"]] == ["SET 50", "SET 100", "NEW SEC"]
    assert payload["corporate_actions"][0]["symbol"] == "EPG"
    assert payload["corporate_actions"][0]["date"] == "27/11/2026"
    assert payload["corporate_actions"][0]["type"] == "XD"


def test_push_sbl_to_trading_runbook_posts_json():
    sample = {
        "success": True,
        "timestamp": "2026-11-20T10:32:53+00:00",
        "inventory": [
            {"symbol": "PTT", "tab": "SET50", "borrow_fee_pct": 3.5, "available_qty": 10000, "initial_margin_pct": 50},
        ],
        "xd_xr_inventory": [],
    }
    fake_resp = mock.MagicMock()
    fake_resp.__enter__.return_value = fake_resp
    fake_resp.read.return_value = json.dumps({"status": "ok", "items_count": 1}).encode("utf-8")

    with mock.patch("urllib.request.urlopen", return_value=fake_resp) as m_open:
        res = sbl_mod.push_sbl_to_trading_runbook(sample, endpoint_url="http://127.0.0.1:8765/api/sbl")

    assert res["ok"] is True
    assert res["count"] == 1
    req = m_open.call_args[0][0]
    assert req.full_url == "http://127.0.0.1:8765/api/sbl"
    sent = json.loads(req.data.decode("utf-8"))
    assert sent["stocks"][0]["symbol"] == "PTT"


@pytest.mark.asyncio
async def test_schedule_post_login_sbl_sync_respects_cooldown():
    dl_mod._POST_LOGIN_SBL_TASK = None
    dl_mod._LAST_POST_LOGIN_SBL_AT = 0.0

    called = []

    async def _fake_scrape(headless=True):
        called.append(headless)
        return {"success": True, "inventory": [{"symbol": "PTT"}]}

    with mock.patch("asyncio.sleep", new=mock.AsyncMock(return_value=None)),          mock.patch.object(sbl_mod.krungsri_sbl_driver, "scrape_full_pool", side_effect=_fake_scrape):
        first = dl_mod.schedule_post_login_sbl_sync(cooldown_seconds=1800.0, allow_in_pytest=True)
        assert first is True
        second = dl_mod.schedule_post_login_sbl_sync(cooldown_seconds=1800.0, allow_in_pytest=True)
        assert second is False
        await dl_mod._POST_LOGIN_SBL_TASK
        third = dl_mod.schedule_post_login_sbl_sync(cooldown_seconds=1800.0, allow_in_pytest=True)
        assert third is False

    assert called == [True]
