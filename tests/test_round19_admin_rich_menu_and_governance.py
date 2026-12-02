"""Round 19 tests for RichMeWell Admin Per-User Rich Menus, Webhook Sister isolation, & MiniApp Governance."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.v1.endpoints import miniapp as miniapp_ep
from app.main import app
from app.services.line_cli import rich_menu


def test_r19_owner_3tab_sister_shop_and_locked_default_specs(monkeypatch):
    monkeypatch.setenv("HOMELAB_ANTIGRAVITY_URL", "https://antigravity.example/session")

    # Owner Tab 1 (Trade): 3 tabs + Manage Portfolio + Workflow + Agentic + Settings & สิทธิ์ (?tab=governance)
    s_main = rich_menu.get_homelab_rich_menu_spec("2012540531-S5Ozs4US", tab="main", layout="3tab")
    assert s_main["name"] == "RichMeWell Admin Owner Tab 1 (Trade)"
    assert s_main["chatBarText"] == "RichMeWell"
    assert len(s_main["chatBarText"]) <= 14
    assert len(s_main["areas"]) == 7
    assert s_main["areas"][0]["action"]["richMenuAliasId"] == rich_menu.RICH_MENU_ALIAS_MAIN
    assert s_main["areas"][1]["action"]["richMenuAliasId"] == rich_menu.RICH_MENU_ALIAS_MORE
    assert s_main["areas"][2]["action"]["richMenuAliasId"] == rich_menu.RICH_MENU_ALIAS_SHOP
    slot4 = s_main["areas"][-1]
    assert slot4["bounds"] == {"x": 1667, "y": 953, "width": 833, "height": 733}
    assert slot4["action"]["label"] == "Settings & สิทธิ์"
    assert slot4["action"]["uri"] == "https://miniapp.line.me/2012540531-S5Ozs4US?tab=governance"

    # Owner Tab 3 (Shop): 3 tabs + Manage RichMeWell + Broadcast + Orders + ตอบแชทลูกค้า
    s_shop = rich_menu.get_homelab_rich_menu_spec("2012540531-S5Ozs4US", tab="shop", layout="3tab")
    assert s_shop["name"] == "RichMeWell Admin Owner Tab 3 (Shop)"
    assert s_shop["chatBarText"] == "RichMeWell"
    assert len(s_shop["chatBarText"]) <= 14
    assert s_shop["areas"][3]["action"]["label"] == "Manage RichMeWell"
    assert s_shop["areas"][-1]["action"]["uri"] == "https://chat.line.biz/?openExternalBrowser=1"

    # Sister Shop-Only single menu: NO Trade/Trust tab bar (only 4 areas total)
    s_sis = rich_menu.get_homelab_rich_menu_spec("2012540531-S5Ozs4US", tab="sister_shop", layout="3tab")
    assert s_sis["name"] == "RichMeWell Admin Shop-Only (Sister)"
    assert s_sis["chatBarText"] == "RichMeWell"
    assert len(s_sis["chatBarText"]) <= 14
    assert len(s_sis["areas"]) == 4
    labels = [a["action"]["label"] for a in s_sis["areas"]]
    assert labels == ["Manage RichMeWell", "Broadcast", "Orders", "ตอบแชทลูกค้า"]
    assert all(len(lbl) <= 20 for lbl in labels)
    assert all(a["action"]["type"] == "uri" for a in s_sis["areas"])

    # Locked default menu: zero admin/shop/trade links
    s_lock = rich_menu.get_homelab_rich_menu_spec("2012540531-S5Ozs4US", tab="locked_default", layout="3tab")
    assert s_lock["name"] == "RichMeWell Admin Private System (Default)"
    assert s_lock["chatBarText"] == "RichMeWell"
    assert len(s_lock["chatBarText"]) <= 14
    assert len(s_lock["areas"]) == 1
    assert s_lock["areas"][0]["action"]["type"] == "postback"

    # Rendered 3-tab HTML banners contain RichMeWell branding & zero visible a14s
    for html_3t in (
        rich_menu.get_rich_menu_html(tab="locked_default", layout="3tab"),
        rich_menu.get_rich_menu_html(tab="shop", layout="3tab"),
        rich_menu.get_rich_menu_html(tab="sister_shop", layout="3tab"),
    ):
        assert "RichMeWell" in html_3t
        assert "a14s" not in html_3t.lower()


@pytest.mark.asyncio
async def test_r19_sync_per_user_admin_rich_menus_and_linking(tmp_path: Path, monkeypatch):
    svc = rich_menu.LineRichMenuService(token="real-token")
    svc.is_simulation = False

    created_seq = iter(["rm_main", "rm_more", "rm_shop", "rm_access", "rm_sis", "rm_lock"])
    linked_calls = []
    default_calls = []
    deleted_calls = []

    monkeypatch.setattr(svc, "list_rich_menus", AsyncMock(return_value=[{"richMenuId": "rm_old", "name": "Old"}]))
    monkeypatch.setattr(svc, "create_rich_menu", AsyncMock(side_effect=lambda spec: next(created_seq)))
    monkeypatch.setattr(svc, "upload_rich_menu_image", AsyncMock(return_value=True))
    monkeypatch.setattr(svc, "upsert_rich_menu_alias", AsyncMock(return_value=True))
    monkeypatch.setattr(svc, "set_default_rich_menu", AsyncMock(side_effect=lambda rid: default_calls.append(rid) or True))
    monkeypatch.setattr(svc, "link_rich_menu_to_user", AsyncMock(side_effect=lambda u, r: linked_calls.append((u, r)) or True))
    monkeypatch.setattr(svc, "unlink_rich_menu_from_user", AsyncMock(return_value=True))
    monkeypatch.setattr(svc, "delete_rich_menu", AsyncMock(side_effect=lambda rid: deleted_calls.append(rid) or True))

    async def fake_render(out_path, *, tab="main", quality=85, eod_summary=None, layout="4tab"):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"\xff\xd8\xff\xe0MOCKJPEG")
        return out_path

    reg_path = tmp_path / "rich_menu_registry.json"
    res = await rich_menu.sync_per_user_admin_rich_menus(
        service=svc,
        output_dir=tmp_path / "imgs",
        registry_path=reg_path,
        owner_uid="U_OWNER_1",
        sister_uid="U_SISTER_2",
        render_fn=fake_render,
    )
    assert res["refreshed"] is True
    assert default_calls == ["rm_lock"]
    assert linked_calls == [("U_OWNER_1", "rm_main"), ("U_SISTER_2", "rm_sis")]
    assert deleted_calls == ["rm_old"]
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    assert reg["layout"] == "4tab"
    assert reg["owner_main_id"] == "rm_main"
    assert reg["owner_more_id"] == "rm_more"
    assert reg["owner_shop_id"] == "rm_shop"
    assert reg["owner_access_id"] == "rm_access"
    assert reg["sister_shop_id"] == "rm_sis"
    assert reg["locked_default_id"] == "rm_lock"


@pytest.mark.asyncio
async def test_r19_webhook_isolates_sister_from_trading_and_links_shop_menu(tmp_path: Path, monkeypatch):
    from app.api.v1.endpoints import webhook_line
    from app.services.line_service import line_service

    reg_file = tmp_path / "rich_menu_registry.json"
    reg_file.write_text(
        json.dumps({"owner_uid": "U_OWNER_1", "sister_uid": "U_SISTER_2", "sister_shop_id": "rm_sis_99"}),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        webhook_line,
        "resolve_admin_uids_for_rich_menu",
        lambda: {"owner_uid": "U_OWNER_1", "sister_uid": "U_SISTER_2"},
    )
    monkeypatch.setattr(
        webhook_line,
        "read_rich_menu_registry",
        lambda: {"sister_shop_id": "rm_sis_99"},
    )
    monkeypatch.setattr(webhook_line, "verify_line_signature", lambda body, sig: True)

    persisted_users = []
    monkeypatch.setattr(webhook_line, "_persist_user_id", lambda uid: persisted_users.append(uid))
    link_calls = []
    monkeypatch.setattr(
        webhook_line.LineRichMenuService,
        "link_rich_menu_to_user",
        AsyncMock(side_effect=lambda u, r: link_calls.append((u, r)) or True),
    )
    proc_mock = AsyncMock(return_value=[])
    monkeypatch.setattr(line_service, "process_webhook_events", proc_mock)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/webhook/line",
            json={
                "events": [
                    {"type": "follow", "source": {"type": "user", "userId": "U_SISTER_2"}},
                    {"type": "message", "source": {"type": "user", "userId": "U_SISTER_2"}, "message": {"type": "text", "text": "/status"}},
                ]
            },
            headers={"X-Line-Signature": "mock"},
        )
        assert resp.status_code == 200
        assert resp.json()["processed"] == 0

    assert persisted_users == []
    assert link_calls == [("U_SISTER_2", "rm_sis_99"), ("U_SISTER_2", "rm_sis_99")]
    proc_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_r19_miniapp_governance_rbac_owner_only(tmp_path: Path, monkeypatch):
    t_db = tmp_path / "trust_r19.db"
    conn = sqlite3.connect(str(t_db))
    conn.execute("CREATE TABLE system_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)")
    conn.execute(
        """
        CREATE TABLE admin_audit_logs (
            audit_id TEXT PRIMARY KEY, actor_line_uid TEXT NOT NULL, actor_name TEXT NOT NULL,
            actor_role TEXT NOT NULL, surface TEXT NOT NULL, action TEXT NOT NULL,
            method_path TEXT NOT NULL, summary_th TEXT NOT NULL DEFAULT '',
            ip_address TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("INSERT INTO system_settings VALUES ('trust_owner_admin_uid', 'U_OWNER_1', '2026-11-26')")
    conn.execute("INSERT INTO system_settings VALUES ('shop_sister_admin_uid', 'U_SISTER_2', '2026-11-26')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(miniapp_ep, "_TRUST_DB_PATH", t_db)
    monkeypatch.setattr(miniapp_ep, "_allowed_user_ids", lambda: {"U_OWNER_1", "U_SISTER_2"})

    async def fake_verify(token: str):
        if token == "tok_sis":
            return {"sub": "U_SISTER_2", "name": "Sister"}
        return {"sub": "U_OWNER_1", "name": "Owner"}

    monkeypatch.setattr(miniapp_ep, "verify_liff_id_token", fake_verify)
    monkeypatch.setattr(
        miniapp_ep,
        "_fetch_four_oa_quotas_async",
        AsyncMock(return_value={"accounts": [{"key": "a14s_trust", "label": "RichMeWell", "remaining": 296, "limit": 300}], "admin_pool": {"limit": 600, "used": 355, "remaining": 245}, "recommendation_th": "OK"}),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Sister blocked 403 from Owner Governance
        r_sis = await client.get("/api/v1/miniapp/governance", headers={"Authorization": "Bearer tok_sis"})
        assert r_sis.status_code == 403

        # Owner allowed 200 & can toggle Focus Trade + platform fee
        r_own = await client.get("/api/v1/miniapp/governance", headers={"Authorization": "Bearer tok_own"})
        assert r_own.status_code == 200
        assert r_own.json()["quotas"]["admin_pool"]["limit"] == 600

        r_save = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={"focus_trade_mute_shop": True, "shop_platform_fee_pct": "3.50"},
        )
        assert r_save.status_code == 200
        gov = r_save.json()["governance"]
        assert gov["focus_trade_mute_shop"] is True
        assert gov["shop_platform_fee_pct"] == "3.50"
        assert len(r_save.json()["audit_logs"]) == 1
