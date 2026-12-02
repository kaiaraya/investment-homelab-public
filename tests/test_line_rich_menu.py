"""Unit tests for the 2-Tab 4-Slot Clean Minimal Rich Menu (2500x1686) & silent switch postback."""

from __future__ import annotations

from unittest.mock import AsyncMock
import pytest

from app.services.line_cli import rich_menu


def test_rich_menu_2tab_4slot_spec_geometry_and_uris(monkeypatch):
    monkeypatch.delenv("HOMELAB_ANTIGRAVITY_URL", raising=False)
    monkeypatch.setattr(rich_menu.settings, "HOMELAB_ANTIGRAVITY_URL", "")

    assert rich_menu.RICH_MENU_WIDTH == 2500
    assert rich_menu.RICH_MENU_HEIGHT == 1686
    assert rich_menu.RICH_MENU_TAB_BAR_HEIGHT == 220

    # Without antigravity URL -> 2 top tabs + Manage Portfolio + Workflow (4 areas total)
    spec_no_agy = rich_menu.get_homelab_rich_menu_spec("2012540531-S5Ozs4US", tab="main")
    assert spec_no_agy["size"] == {"width": 2500, "height": 1686}
    assert spec_no_agy["name"] == "InvestmentHomelab Tab 1 (Main)"
    assert len(spec_no_agy["chatBarText"]) <= 14
    assert spec_no_agy["selected"] is True
    assert len(spec_no_agy["areas"]) == 4

    # With antigravity URL -> 5 areas (2 tabs + 1 wide banner + 2 bottom buttons; slot 4 stays empty)
    spec = rich_menu.get_homelab_rich_menu_spec(
        "2012540531-S5Ozs4US",
        antigravity_uri="https://example.com/r/demo-session?foo=bar&openExternalBrowser=1",
        tab="main",
    )
    areas = spec["areas"]
    assert len(areas) == 5
    # Tab bar switch areas
    assert areas[0]["bounds"] == {"x": 0, "y": 0, "width": 1250, "height": 220}
    assert areas[0]["action"]["type"] == "richmenuswitch"
    assert areas[0]["action"]["richMenuAliasId"] == rich_menu.RICH_MENU_ALIAS_MAIN
    assert areas[1]["bounds"] == {"x": 1250, "y": 0, "width": 1250, "height": 220}
    assert areas[1]["action"]["type"] == "richmenuswitch"
    assert areas[1]["action"]["richMenuAliasId"] == rich_menu.RICH_MENU_ALIAS_MORE
    # Row 1 full-width banner: Manage Portfolio
    assert areas[2]["bounds"] == {"x": 0, "y": 220, "width": 2500, "height": 733}
    assert areas[2]["action"]["type"] == "uri"
    assert areas[2]["action"]["label"] == "Manage Portfolio"
    assert areas[2]["action"]["uri"] == "https://miniapp.line.me/2012540531-S5Ozs4US"
    # Row 2 left: Workflow
    assert areas[3]["bounds"] == {"x": 0, "y": 953, "width": 833, "height": 733}
    assert areas[3]["action"]["type"] == "uri"
    assert areas[3]["action"]["label"] == "Workflow"
    assert areas[3]["action"]["uri"] == "https://home-lab.tail56b273.ts.net/daily.html"
    # Row 2 center: Agentic
    assert areas[4]["bounds"] == {"x": 833, "y": 953, "width": 834, "height": 733}
    assert areas[4]["action"]["type"] == "uri"
    assert areas[4]["action"]["label"] == "Agentic"
    assert areas[4]["action"]["uri"] == "https://example.com/r/demo-session?foo=bar&openExternalBrowser=1"
    assert rich_menu._with_external_browser("https://example.com/r/abc") == "https://example.com/r/abc?openExternalBrowser=1"

    # Tab 2 ("more") keeps the 2 tab-switch areas at top + Manage Trust Fund hero + Fund Routine & Admin Guide bottom tiles (5 areas total; 1 empty slot)
    spec_more = rich_menu.get_homelab_rich_menu_spec("2012540531-S5Ozs4US", tab="more")
    assert spec_more["name"] == "InvestmentHomelab Tab 2 (More)"
    assert len(spec_more["areas"]) == 5
    assert spec_more["areas"][0]["action"]["richMenuAliasId"] == rich_menu.RICH_MENU_ALIAS_MAIN
    assert spec_more["areas"][1]["action"]["richMenuAliasId"] == rich_menu.RICH_MENU_ALIAS_MORE
    assert spec_more["areas"][2]["bounds"] == {"x": 0, "y": 220, "width": 2500, "height": 733}
    assert spec_more["areas"][2]["action"]["type"] == "uri"
    assert spec_more["areas"][2]["action"]["label"] == "Manage Trust Fund"
    assert spec_more["areas"][2]["action"]["uri"] == "https://home-lab.tail56b273.ts.net:8490/?openExternalBrowser=1"
    assert spec_more["areas"][3]["bounds"] == {"x": 0, "y": 953, "width": 833, "height": 733}
    assert spec_more["areas"][3]["action"]["type"] == "uri"
    assert spec_more["areas"][3]["action"]["label"] == "Fund Routine"
    assert spec_more["areas"][3]["action"]["uri"] == "https://home-lab.tail56b273.ts.net:8490/?openExternalBrowser=1#routine"
    assert spec_more["areas"][4]["bounds"] == {"x": 833, "y": 953, "width": 834, "height": 733}
    assert spec_more["areas"][4]["action"]["type"] == "uri"
    assert spec_more["areas"][4]["action"]["label"] == "Admin Guide"
    assert spec_more["areas"][4]["action"]["uri"] == "https://home-lab.tail56b273.ts.net:8490/docs/admin-guide.pdf?openExternalBrowser=1"


def test_rich_menu_fallback_uri_and_html_dimensions(monkeypatch, tmp_path):
    import json
    monkeypatch.setenv("HOMELAB_ANTIGRAVITY_URL", "https://example.com/r/env-demo")
    monkeypatch.setattr(rich_menu.settings, "NET_EQUITY_HISTORY_JSON_PATH", str(tmp_path / "hist.json"))
    monkeypatch.setattr(rich_menu.settings, "NET_EQUITY_HISTORY_CSV_PATH", str(tmp_path / "hist.csv"))
    monkeypatch.setattr(rich_menu.settings, "NET_EQUITY_MIRROR_CSV_PATH", str(tmp_path / "mirror.csv"))
    (tmp_path / "hist.json").write_text(
        json.dumps(
            {
                "entries": [
                    {"date": "2026-11-19", "total_net_equity": 634951.92},
                    {"date": "2026-11-20", "total_net_equity": 641218.11},
                ]
            }
        ),
        encoding="utf-8",
    )

    spec_fallback = rich_menu.get_homelab_rich_menu_spec("")
    assert spec_fallback["areas"][2]["action"]["uri"] == "https://line.a14s.dev/miniapp/"
    assert spec_fallback["areas"][3]["action"]["uri"] == "https://home-lab.tail56b273.ts.net/daily.html"
    assert spec_fallback["areas"][4]["action"]["uri"] == "https://example.com/r/env-demo?openExternalBrowser=1"

    html_main = rich_menu.get_rich_menu_html(tab="main")
    assert "width: 2500px;" in html_main
    assert "height: 1686px;" in html_main
    assert "grid-template-columns: repeat(3, 1fr);" in html_main
    assert "Manage<br>Portfolio" in html_main
    assert "View" in html_main
    assert "Workflow" in html_main
    assert "Agentic" in html_main
    assert "slot-hero" in html_main
    assert "slot-empty" in html_main
    assert "hero-eod-badge" in html_main
    assert "฿641,218" in html_main
    assert "+0.99%" in html_main
    assert "20 พ.ย." in html_main
    assert "#032D22" in html_main
    assert "#F4FAF8" in html_main
    assert "#E5F5EE" in html_main
    assert "#DCE2DF" in html_main
    assert "#072E23" in html_main
    assert "<svg" in html_main
    assert "🚀" not in html_main and "🤖" not in html_main

    html_more = rich_menu.get_rich_menu_html(
        tab="more",
        trust_summary={"has_data": True, "total_fund_thb": 643371.84, "pending_total": 2, "as_of": "2026-11-23"},
    )
    assert 'tab-pill is-active">More' in html_more
    assert "Manage<br>Portfolio" not in html_more
    assert "Manage<br>Trust Fund" in html_more
    assert "Fund Routine" in html_more
    assert "Admin Guide" in html_more
    assert "฿643,372" in html_more
    assert "ค้าง 2 งาน" in html_more
    assert "slot-empty" in html_more
    assert "🚀" not in html_more and "🤖" not in html_more


def test_latest_eod_hero_summary_sources_and_anti_mock(monkeypatch, tmp_path):
    import json

    hist_json = tmp_path / "net_equity_history.json"
    snap_json = tmp_path / "portfolio_equity_snapshot.json"
    monkeypatch.setattr(rich_menu.settings, "NET_EQUITY_HISTORY_JSON_PATH", str(hist_json))
    monkeypatch.setattr(rich_menu.settings, "NET_EQUITY_HISTORY_CSV_PATH", str(tmp_path / "net_equity_history.csv"))
    monkeypatch.setattr(rich_menu.settings, "NET_EQUITY_MIRROR_CSV_PATH", str(tmp_path / "mirror.csv"))

    # 1. Empty state -> Anti-Mock has_data=False
    empty_res = rich_menu.get_latest_eod_hero_summary()
    assert empty_res["has_data"] is False
    assert empty_res["badge_text"] == ""
    assert '<div class="hero-eod-badge">' not in rich_menu.get_rich_menu_html(tab="main", eod_summary=empty_res)

    # 2. Fallback to portfolio_equity_snapshot.json
    snap_json.write_text(
        json.dumps({"total_net_equity": 641218.11, "as_of": "2026-11-20T17:05:09+07:00"}),
        encoding="utf-8",
    )
    snap_res = rich_menu.get_latest_eod_hero_summary()
    assert snap_res["has_data"] is True
    assert snap_res["formatted_equity"] == "฿641,218"
    assert snap_res["delta_label"] == ""
    assert snap_res["date_label"] == "20 พ.ย."
    assert snap_res["badge_text"] == "EOD ฿641,218 · 20 พ.ย."

    # 3. History with negative delta
    hist_json.write_text(
        json.dumps(
            {
                "entries": [
                    {"date": "2026-11-19", "total_net_equity": 650000.00},
                    {"date": "2026-11-20", "total_net_equity": 640250.00},
                ]
            }
        ),
        encoding="utf-8",
    )
    neg_res = rich_menu.get_latest_eod_hero_summary()
    assert neg_res["has_data"] is True
    assert neg_res["formatted_equity"] == "฿640,250"
    assert neg_res["delta_sign"] == "down"
    assert neg_res["delta_label"] == "-1.50%"
    assert neg_res["badge_text"] == "EOD ฿640,250 · -1.50% · 20 พ.ย."


@pytest.mark.asyncio
async def test_refresh_rich_menu_after_eod_simulation_and_live(monkeypatch, tmp_path):
    monkeypatch.setattr(rich_menu.settings, "LINE_SIMULATION_MODE", True)
    sim_res = await rich_menu.refresh_rich_menu_after_eod()
    assert sim_res == {"refreshed": False, "reason": "simulation_mode"}

    # Explicit non-simulation service flow with mocked LINE API and renderer
    monkeypatch.setattr(rich_menu.settings, "LINE_SIMULATION_MODE", False)
    svc = rich_menu.LineRichMenuService(token="real_token_for_unit_test")
    assert svc.is_simulation is False

    created = []
    aliases = []
    deleted = []
    default_calls = []

    async def fake_list():
        return [
            {"richMenuId": "rm_old_1", "name": "InvestmentHomelab Tab 1 (Main)"},
            {"richMenuId": "rm_old_2", "name": "InvestmentHomelab Tab 2 (More)"},
        ]

    async def fake_create(spec):
        mid = f"rm_new_{len(created) + 1}"
        created.append((mid, spec["name"]))
        return mid

    async def fake_upload(rich_menu_id, image_bytes, content_type="image/png"):
        assert content_type == "image/jpeg"
        assert len(image_bytes) > 0
        return True

    async def fake_alias(alias_id, rich_menu_id):
        aliases.append((alias_id, rich_menu_id))
        return True

    async def fake_default(rich_menu_id):
        default_calls.append(rich_menu_id)
        return True

    async def fake_delete(rich_menu_id):
        deleted.append(rich_menu_id)
        return True

    async def fake_render(out_path, *, tab="main", quality=85, eod_summary=None):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"\xff\xd8\xff\xe0MOCKJPEG")
        return out_path

    monkeypatch.setattr(svc, "list_rich_menus", fake_list)
    monkeypatch.setattr(svc, "create_rich_menu", fake_create)
    monkeypatch.setattr(svc, "upload_rich_menu_image", fake_upload)
    monkeypatch.setattr(svc, "upsert_rich_menu_alias", fake_alias)
    monkeypatch.setattr(svc, "set_default_rich_menu", fake_default)
    monkeypatch.setattr(svc, "delete_rich_menu", fake_delete)

    res = await rich_menu.refresh_rich_menu_after_eod(
        service=svc,
        output_dir=tmp_path,
        eod_summary={"net_equity": 641218.11, "prev_net_equity": 634951.92, "date": "2026-11-20"},
        render_fn=fake_render,
    )
    assert res["refreshed"] is True
    assert res["menu_ids"] == {"main": "rm_new_1", "more": "rm_new_2"}
    assert aliases == [
        (rich_menu.RICH_MENU_ALIAS_MAIN, "rm_new_1"),
        (rich_menu.RICH_MENU_ALIAS_MORE, "rm_new_2"),
    ]
    assert default_calls == ["rm_new_1"]
    assert deleted == ["rm_old_1", "rm_old_2"]
    assert res["badge_text"] == "EOD ฿641,218 · +0.99% · 20 พ.ย."


@pytest.mark.asyncio
async def test_richmenu_switch_postback_sends_zero_messages(monkeypatch):
    from app.services.line_service import LineMessagingService
    from app.services.line_cli import handlers

    svc = LineMessagingService()
    monkeypatch.setattr("app.services.line_service.settings.LINE_CHAT_COMMANDS_ENABLED", False)
    reply_mock = AsyncMock()
    push_mock = AsyncMock()
    monkeypatch.setattr(svc, "_send_reply", reply_mock)
    monkeypatch.setattr(svc, "push_message", push_mock)

    res = await svc._handle_postback(
        db=None,
        data="richmenu=tab-more",
        raw_event={"replyToken": "rt_dummy", "source": {"userId": "U_TEST"}},
    )
    assert res == {"status": "RICHMENU_SWITCH_ACK", "tab": "tab-more"}
    reply_mock.assert_not_awaited()
    push_mock.assert_not_awaited()

    res_cli = await handlers.handle_postback(
        data="richmenu=tab-main",
        raw_event={"replyToken": "rt_dummy", "source": {"userId": "U_TEST"}},
        service=svc,
    )
    assert res_cli == {"status": "RICHMENU_SWITCH_ACK", "tab": "tab-main"}


def test_latest_trust_hero_summary_sources_and_anti_mock(monkeypatch, tmp_path):
    import json

    monkeypatch.setattr(rich_menu.settings, "NET_EQUITY_HISTORY_JSON_PATH", str(tmp_path / "hist.json"))
    empty_t = rich_menu.get_latest_trust_hero_summary()
    assert empty_t["has_data"] is False
    assert empty_t["badge_text"] == ""
    assert '<div class="hero-eod-badge">' not in rich_menu.get_rich_menu_html(tab="more", trust_summary=empty_t)

    (tmp_path / "trust_fund_summary.json").write_text(
        json.dumps({"has_data": True, "total_fund_thb": 643371.84, "pending_total": 0, "as_of": "2026-11-23"}),
        encoding="utf-8",
    )
    live_t = rich_menu.get_latest_trust_hero_summary()
    assert live_t["has_data"] is True
    assert live_t["formatted_total"] == "฿643,372"
    assert live_t["pending_label"] == "ปกติ · 0 ค้าง"
    assert live_t["date_label"] == "23 พ.ย."
    assert live_t["badge_text"] == "FUND ฿643,372 · ปกติ · 0 ค้าง · 23 พ.ย."
