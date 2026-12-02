"""Round 24 tests in InvestmentHomelab: Chapter 4-Tab Rich Menu, Trust Deep-Links, Dynamic Store Name, Unified Notify Matrix, and Owner-Only Agentic."""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.v1.endpoints import miniapp as miniapp_ep
from app.main import app
from app.services.admin_charter import admin_charter
from app.services.line_cli import rich_menu

HOMELAB_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = HOMELAB_ROOT / "app" / "miniapp" / "static"

OWNER_UID = "U1111111111111111"
SISTER_UID = "U2222222222222222"
MGR2_UID = "U3333333333333333"
MEMBER_UID = "U4444444444444444"

FORBIDDEN_DARK_HEXES = ("#06090e", "#0d131f", "#0f172a", "#070c16", "#38bdf8")
RAW_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def _create_r24_trust_db(db_path: Path, *, store_name: str = "Health Shop") -> Path:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE system_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE investors (
            investor_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            full_name TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'INVESTOR',
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            allowed_line_uid TEXT NOT NULL DEFAULT '',
            line_display_name TEXT NOT NULL DEFAULT '',
            line_picture_url TEXT NOT NULL DEFAULT '',
            line_profile_synced_at TEXT
        );
        CREATE TABLE admin_audit_logs (
            audit_id TEXT PRIMARY KEY,
            actor_line_uid TEXT NOT NULL,
            actor_name TEXT NOT NULL,
            actor_role TEXT NOT NULL,
            surface TEXT NOT NULL,
            action TEXT NOT NULL,
            method_path TEXT NOT NULL,
            summary_th TEXT NOT NULL DEFAULT '',
            ip_address TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """
    )
    conn.executemany(
        "INSERT INTO investors (investor_id, display_name, full_name, role, status, allowed_line_uid, line_display_name, line_picture_url, line_profile_synced_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("ADMIN_OWNER", "Araya", "Araya", "ADMIN_OWNER", "ACTIVE", OWNER_UID, "araya", "https://img.test/araya.jpg", "2026-11-27T09:00:00+07:00"),
            ("INV_002", "Anya", "Anya", "INVESTOR", "ACTIVE", SISTER_UID, "Anya", "https://img.test/anya.jpg", "2026-11-27T09:00:00+07:00"),
            ("INV_003", "Somchai", "Somchai", "INVESTOR", "ACTIVE", MGR2_UID, "Somchai", "https://img.test/mgr2.jpg", "2026-11-27T09:00:00+07:00"),
            ("INV_004", "Riamrong", "Riamrong", "INVESTOR", "ACTIVE", MEMBER_UID, "เรียมรอง สวัสดิชัย", "https://img.test/riam.jpg", "2026-11-27T09:00:00+07:00"),
        ],
    )
    conn.executemany(
        "INSERT INTO system_settings (key, value, updated_at) VALUES (?, ?, '2026-11-27T09:00:00+07:00')",
        [
            ("trust_owner_admin_uid", OWNER_UID),
            ("shop_sister_admin_uid", SISTER_UID),
            ("shop_store_name", store_name),
            ("shop_platform_fee_pct", "5.00"),
            ("shop_notify_sister_enabled", "1"),
            ("shop_notify_admin_cc_enabled", "1"),
        ],
    )
    conn.commit()
    conn.close()
    return db_path


def test_r24_4tab_rich_menu_chapter_scheduled_trust_links_and_dynamic_store_name():
    liff_id = "2012540531-S5Ozs4US"
    trust_uri = "https://home-lab.tail56b273.ts.net:8490"
    antigravity_uri = "https://home-lab.tail56b273.ts.net:8443/antigravity"

    # 1. Tab 1 (Trade): Row 2 Right is Scheduled -> ?tab=nego (NO Agentic in Tab 1!)
    s_main = rich_menu.get_homelab_rich_menu_spec(
        liff_id,
        tab="main",
        layout="4tab",
        trust_admin_uri=trust_uri,
        antigravity_uri=antigravity_uri,
        store_name="Health Shop",
    )
    main_areas = s_main["areas"][4:]
    assert [a["action"]["label"] for a in main_areas] == ["Manage Portfolio", "Workflow", "Scheduled"]
    assert main_areas[2]["action"]["uri"] == f"https://miniapp.line.me/{liff_id}?tab=nego"
    assert all("Agentic" not in a["action"].get("label", "") for a in s_main["areas"])

    # 2. Tab 2 (Trust): Row 2 has งานสมาชิก (?tab=members&openExternalBrowser=1#members) & งานบัญชี (?tab=accounting&openExternalBrowser=1#accounting)
    s_more = rich_menu.get_homelab_rich_menu_spec(
        liff_id,
        tab="more",
        layout="4tab",
        trust_admin_uri=trust_uri,
        antigravity_uri=antigravity_uri,
        store_name="Health Shop",
    )
    more_areas = s_more["areas"][4:]
    assert [a["action"]["label"] for a in more_areas] == ["Manage Trust Fund", "งานสมาชิก", "งานบัญชี"]
    assert "tab=members" in more_areas[1]["action"]["uri"]
    assert "openExternalBrowser=1" in more_areas[1]["action"]["uri"]
    assert more_areas[1]["action"]["uri"].endswith("#members")
    assert "tab=accounting" in more_areas[2]["action"]["uri"]
    assert "openExternalBrowser=1" in more_areas[2]["action"]["uri"]
    assert more_areas[2]["action"]["uri"].endswith("#accounting")

    # 3. Tab 3 (Shop) & sister_shop: dynamic store_name + safe LINE length limits (label <= 20, chatBarText <= 14)
    for custom_name in ("Health Shop", "Vela Wellness", "Super Organic Wellness & Nutrition Store Thailand"):
        s_shop = rich_menu.get_homelab_rich_menu_spec(
            liff_id, tab="shop", layout="4tab", store_name=custom_name
        )
        s_sis = rich_menu.get_homelab_rich_menu_spec(
            liff_id, tab="sister_shop", layout="4tab", store_name=custom_name
        )
        for sp in (s_shop, s_sis):
            assert "a14s" not in str(sp).lower()
            assert len(sp["chatBarText"]) <= 14
            chat_bar_g = sum(1 for ch in sp["chatBarText"] if unicodedata.category(ch) != "Mn")
            assert 1 <= chat_bar_g <= 14, f"chatBarText > 14 for {custom_name!r}: {sp['chatBarText']!r}"
            for area in sp["areas"]:
                lbl = area["action"].get("label")
                if lbl is not None:
                    assert len(lbl) <= 20, f"label > 20 for {custom_name!r}: {lbl!r}"

    # 4. Tab 4 (Chapter): 3-col bottom row (833/834/833): Shop management | โควต้า LINE 3 OA | Agentic (Owner-only)
    s_ch = rich_menu.get_homelab_rich_menu_spec(
        liff_id,
        tab="access",
        layout="4tab",
        antigravity_uri=antigravity_uri,
        store_name="Health Shop",
    )
    assert s_ch["name"] == "RichMeWell Admin Owner Tab 4 (Chapter)"
    assert s_ch["chatBarText"] == "RichMeWell"
    assert len(s_ch["chatBarText"]) <= 14
    assert len(s_ch["areas"]) == 8
    hero_ch, c1, c2, c3 = s_ch["areas"][4], s_ch["areas"][5], s_ch["areas"][6], s_ch["areas"][7]
    assert hero_ch["action"]["label"] == "Chapter"
    assert hero_ch["action"]["uri"] == f"https://miniapp.line.me/{liff_id}?tab=governance"
    assert [c1["bounds"]["width"], c2["bounds"]["width"], c3["bounds"]["width"]] == [833, 834, 833]
    assert c1["action"]["uri"] == f"https://miniapp.line.me/{liff_id}?tab=governance&biz=shop"
    assert c2["action"]["uri"] == f"https://miniapp.line.me/{liff_id}?tab=governance&biz=overview"
    assert c3["action"]["label"] == "Agentic"
    assert "openExternalBrowser=1" in c3["action"]["uri"]
    assert "antigravity" in c3["action"]["uri"]

    # 5. Rendered HTML for all 6 tabs: Trade | Trust | Shop | Chapter | Sister | Locked (zero สิทธิ์, zero a14s, zero dark hexes, zero emojis)
    for tab_key in ("main", "more", "shop", "access", "sister_shop", "locked_default"):
        html = rich_menu.get_rich_menu_html(tab=tab_key, layout="4tab", store_name="Health Shop")
        low = html.lower()
        assert "#f7f5f0" in low
        assert "#1b4332" in low
        assert "a14s" not in low
        assert not RAW_EMOJI_RE.search(html)
        for bad_hex in FORBIDDEN_DARK_HEXES:
            assert bad_hex not in low
        if tab_key not in ("sister_shop", "locked_default"):
            for pill in ("Trade", "Trust", "Shop", "Chapter"):
                assert pill in html
            assert ">สิทธิ์<" not in html

    html_t1 = rich_menu.get_rich_menu_html(tab="main", layout="4tab", store_name="Health Shop")
    assert "Scheduled" in html_t1 and "Agentic" not in html_t1
    html_t2 = rich_menu.get_rich_menu_html(tab="more", layout="4tab", store_name="Health Shop")
    assert "งานสมาชิก" in html_t2 and "งานบัญชี" in html_t2
    html_t4 = rich_menu.get_rich_menu_html(tab="access", layout="4tab", store_name="Health Shop")
    assert "Chapter" in html_t4 and "Agentic" in html_t4 and "is-3col" in html_t4


@pytest.mark.asyncio
async def test_r24_miniapp_chapter_api_owner_agentic_unified_notify_and_loopback_sync(tmp_path: Path, monkeypatch):
    t_db = _create_r24_trust_db(tmp_path / "r24_miniapp.db", store_name="Health Shop")
    monkeypatch.setattr(miniapp_ep, "_TRUST_DB_PATH", t_db)
    monkeypatch.setattr(miniapp_ep, "_allowed_user_ids", lambda: {OWNER_UID, SISTER_UID, MGR2_UID})
    monkeypatch.setattr(rich_menu, "_antigravity_uri", lambda *a, **kw: "https://home-lab.tail56b273.ts.net:8443/antigravity?openExternalBrowser=1")
    miniapp_ep._LINE_PROFILE_MEM_CACHE.clear()
    admin_charter.reset_for_tests()
    admin_charter.record_oa_event(SISTER_UID, "follow", display_name="Anya")

    async def fake_verify(token: str):
        if token == "tok_sis":
            return {"sub": SISTER_UID, "name": "Anya"}
        return {"sub": OWNER_UID, "name": "araya"}

    monkeypatch.setattr(miniapp_ep, "verify_liff_id_token", fake_verify)
    monkeypatch.setattr(
        miniapp_ep,
        "_fetch_four_oa_quotas_async",
        AsyncMock(return_value={"accounts": [], "admin_pool": {"limit": 400, "used": 65, "remaining": 335}, "recommendation_th": "OK"}),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Non-owner gets 403 and NEVER sees agentic_url
        r_forbid = await client.get("/api/v1/miniapp/governance", headers={"Authorization": "Bearer tok_sis"})
        assert r_forbid.status_code == 403
        assert "agentic_url" not in r_forbid.text

        # 2. Owner receives is_owner=True, agentic_url, shop_store_name, shop_notify_uids, receives_shop_notify
        r_get = await client.get("/api/v1/miniapp/governance", headers={"Authorization": "Bearer tok_own"})
        assert r_get.status_code == 200
        data = r_get.json()
        assert data["is_owner"] is True
        assert data["agentic_url"].startswith("https://")
        assert data["governance"]["shop_store_name"] == "Health Shop"
        assert set(data["governance"]["shop_notify_uids"]) == {OWNER_UID, SISTER_UID}
        by_uid = {m["line_uid"]: m for m in data["group_members"]}
        assert by_uid[OWNER_UID]["receives_shop_notify"] is True
        assert by_uid[SISTER_UID]["receives_shop_notify"] is True
        assert MEMBER_UID not in by_uid  # Unlinked Trust investors excluded from OA-only Charter!

        # 3. Blank store_name rejected with 400
        r_blank = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={"shop_store_name": "   "},
        )
        assert r_blank.status_code == 400

        # 4. Save renamed store + 2 managers + per-person notify (Owner muted, Sister notified, Member ignored by Q2)
        r_save = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={
                "shop_store_name": "Vela Wellness",
                "shop_platform_fee_pct": "5.00",
                "shop_allowed_admin_uids": [OWNER_UID, SISTER_UID, MGR2_UID],
                "shop_notify_uids": [SISTER_UID, MEMBER_UID],  # Owner muted, MEMBER_UID stripped by Q2
            },
        )
        assert r_save.status_code == 200
        saved = r_save.json()
        gov = saved["governance"]
        assert gov["shop_store_name"] == "Vela Wellness"
        assert gov["shop_allowed_admin_uids"] == [OWNER_UID, SISTER_UID, MGR2_UID]
        assert gov["shop_notify_uids"] == [SISTER_UID]
        assert gov["shop_notify_admin_cc_enabled"] is False
        assert gov["shop_notify_sister_enabled"] is True

        # 5. Loopback-only internal sync endpoint rejects proxied / non-loopback caller with 403
        r_proxied = await client.post(
            "/api/v1/miniapp/internal/sync-rich-menus",
            headers={"X-Forwarded-For": "203.0.113.99"},
        )
        assert r_proxied.status_code == 403

        # Direct loopback call succeeds (mocking sync function)
        sync_mock = AsyncMock(return_value={"refreshed": True, "layout": "4tab"})
        monkeypatch.setattr(rich_menu, "sync_per_user_admin_rich_menus", sync_mock)
        r_local = await client.post("/api/v1/miniapp/internal/sync-rich-menus")
        assert r_local.status_code == 200
        assert r_local.json()["ok"] is True
        sync_mock.assert_awaited_once()


def test_r24_frontend_chapter_aliases_unified_checkboxes_and_owner_agentic_contract():
    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    i18n_js = (STATIC_DIR / "js" / "i18n.js").read_text(encoding="utf-8")
    app_js = (STATIC_DIR / "js" / "app.js").read_text(encoding="utf-8")
    gov_js = (STATIC_DIR / "js" / "views" / "governance.js").read_text(encoding="utf-8")
    app_css = (STATIC_ROOT_CSS := STATIC_DIR / "css" / "app.css").read_text(encoding="utf-8")

    # Zero visible a14s in MiniApp UI HTML/JS
    assert "RichMeWell Admin" in index_html
    assert "a14s" not in index_html.lower()
    assert "a14s" not in i18n_js.lower()
    assert "a14s" not in app_js.lower()

    # app.js tab aliases: scheduled -> nego, chapter -> governance
    assert "TAB_ALIAS" in app_js
    assert 'scheduled: "nego"' in app_js or "'scheduled': 'nego'" in app_js
    assert 'chapter: "governance"' in app_js or "'chapter': 'governance'" in app_js
    assert "Chapter" in app_js

    # governance.js: zero hardcoded a14s-shop / a14s-admin / a14s-trust labels, editable store name, 3-tab Charter + Owner-only Tools (Trust/Shop/Agentic)
    for legacy_brand in ("a14s-shop", "a14s-admin", "a14s-trust"):
        assert legacy_brand not in gov_js.lower()
    assert 'id="m-gov-store-name"' in gov_js
    assert 'data-gov-biz="team"' in gov_js
    assert 'data-gov-biz="comms"' in gov_js
    assert 'data-gov-biz="business"' in gov_js
    assert 'name="shop_notify_uid"' not in gov_js
    assert 'id="gov-open-trust-admin-btn"' in gov_js
    assert 'id="gov-open-shop-admin-btn"' in gov_js
    assert 'id="gov-open-agentic-btn"' in gov_js
    assert "data.is_owner" in gov_js or "isOwner" in gov_js
    assert "agentic_url" in gov_js
    assert "Focus Trade" not in gov_js

    # Warm Ivory & Forest palette purity
    for fname, content in (("app.js", app_js), ("governance.js", gov_js), ("app.css", app_css)):
        low = content.lower()
        for bad_hex in FORBIDDEN_DARK_HEXES:
            assert bad_hex not in low, f"Forbidden hex {bad_hex} found in {fname}"


@pytest.mark.asyncio
async def test_r24_sync_rich_menus_auto_deletes_legacy_a14s_admin_menus(tmp_path: Path, monkeypatch):
    svc = rich_menu.LineRichMenuService(token="real-token")
    svc.is_simulation = False

    created_counter = {"n": 0}
    deleted_ids = []

    def _next_id(_spec):
        created_counter["n"] += 1
        return f"rm_new_{created_counter['n']:02d}"

    monkeypatch.setattr(
        svc,
        "list_rich_menus",
        AsyncMock(
            return_value=[
                {"richMenuId": "rm_leg_1", "name": "a14s-admin Owner Tab 1 (Trade)"},
                {"richMenuId": "rm_leg_2", "name": "a14s-admin Owner Tab 4 (Chapter)"},
                {"richMenuId": "rm_leg_3", "name": "a14s-admin Private System (Default)"},
                {"richMenuId": "rm_keep", "name": "Unrelated External Menu"},
            ]
        ),
    )
    monkeypatch.setattr(svc, "create_rich_menu", AsyncMock(side_effect=_next_id))
    monkeypatch.setattr(svc, "upload_rich_menu_image", AsyncMock(return_value=True))
    monkeypatch.setattr(svc, "upsert_rich_menu_alias", AsyncMock(return_value=True))
    monkeypatch.setattr(svc, "set_default_rich_menu", AsyncMock(return_value=True))
    monkeypatch.setattr(svc, "link_rich_menu_to_user", AsyncMock(return_value=True))
    monkeypatch.setattr(svc, "unlink_rich_menu_from_user", AsyncMock(return_value=True))
    monkeypatch.setattr(svc, "delete_rich_menu", AsyncMock(side_effect=lambda rid: deleted_ids.append(rid) or True))

    async def fake_render(out_path, *, tab="main", quality=85, eod_summary=None, layout="4tab", store_name=None):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"\xff\xd8\xff\xe0MOCKJPEG")
        return out_path

    res = await rich_menu.sync_per_user_admin_rich_menus(
        service=svc,
        replace_all=False,
        output_dir=tmp_path / "imgs",
        registry_path=tmp_path / "reg.json",
        owner_uid=OWNER_UID,
        shop_manager_uids=[SISTER_UID],
        store_name="Health Shop",
        layout="4tab",
        render_fn=fake_render,
    )
    assert res["refreshed"] is True
    assert deleted_ids == ["rm_leg_1", "rm_leg_2", "rm_leg_3"]
