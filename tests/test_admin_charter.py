"""Tests for Admin Charter SSOT (@678clhio OA-only followers, RBAC, 5-layer offboarding, broadcast & API)."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.api.v1.endpoints import miniapp as miniapp_ep
from app.api.v1.endpoints import webhook_line
from app.main import app
from app.services.admin_charter import AdminCharterStore, admin_charter
from app.services.line_service import line_service

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_ROOT = REPO_ROOT / "app" / "miniapp" / "static"

OWNER_UID = "U1111111111111111"
TRUST_ADM_UID = "U2222222222222222"
SHOP_MGR_UID = "U3333333333333333"
SHOP_OP_UID = "U4444444444444444"
UNLINKED_INV_UID = "U5555555555555555"
FOLLOWER_ONLY_UID = "U6666666666666666"


@pytest.fixture(autouse=True)
def _reset_charter_singleton():
    admin_charter.reset_for_tests()
    yield
    admin_charter.reset_for_tests()


def _seed_legacy_dbs(tmp_path: Path) -> tuple[Path, Path]:
    trust_db = tmp_path / "trust.db"
    conn_t = sqlite3.connect(str(trust_db))
    conn_t.executescript(
        """
        CREATE TABLE system_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE investors (
            investor_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            full_name TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'INVESTOR',
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            allowed_line_uid TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE admin_audit_logs (
            audit_id TEXT PRIMARY KEY, actor_line_uid TEXT NOT NULL, actor_name TEXT NOT NULL,
            actor_role TEXT NOT NULL, surface TEXT NOT NULL, action TEXT NOT NULL,
            method_path TEXT NOT NULL, summary_th TEXT NOT NULL DEFAULT '',
            ip_address TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
        );
        """
    )
    conn_t.executemany(
        "INSERT INTO investors VALUES (?, ?, ?, ?, 'ACTIVE', ?)",
        [
            ("ADMIN_OWNER", "Owner", "Owner", "ADMIN_OWNER", OWNER_UID),
            ("INV_UNLINKED", "Unlinked Investor", "Unlinked Investor", "INVESTOR", UNLINKED_INV_UID),
        ],
    )
    conn_t.execute("INSERT INTO system_settings VALUES ('trust_owner_admin_uid', ?, '2026-12-01')", (OWNER_UID,))
    conn_t.commit()
    conn_t.close()

    shop_db = tmp_path / "shop.db"
    conn_s = sqlite3.connect(str(shop_db))
    conn_s.executescript(
        """
        CREATE TABLE shop_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE shop_staff (
            line_uid TEXT PRIMARY KEY,
            display_name TEXT NOT NULL DEFAULT '',
            picture_url TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'SHOP_MANAGER',
            can_manage_shop INTEGER NOT NULL DEFAULT 1,
            notify_orders INTEGER NOT NULL DEFAULT 1,
            is_trust_investor INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'MANUAL',
            updated_at TEXT NOT NULL
        );
        CREATE TABLE shop_audit_logs (
            audit_id TEXT PRIMARY KEY, actor_line_uid TEXT NOT NULL, actor_name TEXT NOT NULL,
            actor_role TEXT NOT NULL, surface TEXT NOT NULL, action TEXT NOT NULL,
            method_path TEXT NOT NULL, summary_th TEXT NOT NULL DEFAULT '',
            ip_address TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
        );
        """
    )
    conn_s.execute(
        "INSERT INTO shop_staff VALUES (?, 'Op One', '', 'SHOP_OPERATOR', 1, 1, 0, 'MANUAL', '2026-12-01')",
        (SHOP_OP_UID,),
    )
    conn_s.execute(
        "INSERT INTO shop_staff VALUES (?, 'Mgr One', '', 'SHOP_MANAGER', 1, 1, 0, 'MANUAL', '2026-12-01')",
        (SHOP_MGR_UID,),
    )
    conn_s.commit()
    conn_s.close()
    return trust_db, shop_db


def test_charter_seed_excludes_unlinked_trust_investors_and_tracks_oa_events(tmp_path: Path):
    trust_db, shop_db = _seed_legacy_dbs(tmp_path)
    store = AdminCharterStore(
        tmp_path / "admin_charter.json",
        trust_db_path=trust_db,
        shop_db_path=shop_db,
    )
    store.seed_initial_state(owner_uid=OWNER_UID, trust_db_path=trust_db, shop_db_path=shop_db)

    members = store.list_charter_members()
    uids = {m["line_uid"] for m in members}
    assert OWNER_UID in uids
    assert SHOP_MGR_UID in uids
    assert SHOP_OP_UID in uids
    assert UNLINKED_INV_UID not in uids  # Strictly excludes unlinked Trust investors!

    assert store.get_authorized_rooms(OWNER_UID) == ["trade", "trust", "shop"]
    assert store.get_authorized_rooms(SHOP_OP_UID) == ["shop"]
    assert store.get_authorized_rooms(UNLINKED_INV_UID) == []

    # OA webhook capture (follow -> unfollow -> follow)
    store.record_oa_event(FOLLOWER_ONLY_UID, "follow", display_name="New OA Friend")
    m_fol = store.get_member(FOLLOWER_ONLY_UID)
    assert m_fol is not None
    assert m_fol["is_following"] is True
    assert m_fol["oa_status"] == "following"
    assert store.get_authorized_rooms(FOLLOWER_ONLY_UID) == []

    store.record_oa_event(FOLLOWER_ONLY_UID, "unfollow")
    m_unf = store.get_member(FOLLOWER_ONLY_UID)
    assert m_unf["is_following"] is False
    assert m_unf["oa_status"] == "unfollowed"
    assert m_unf["unfollowed_at"]


@pytest.mark.asyncio
async def test_charter_refresh_followers_uses_only_admin_oa_token(tmp_path: Path, monkeypatch):
    store = AdminCharterStore(tmp_path / "charter_ref.json")
    store.seed_initial_state(owner_uid=OWNER_UID, trust_db_path=tmp_path / "no_t.db", shop_db_path=tmp_path / "no_s.db")
    store.record_oa_event(FOLLOWER_ONLY_UID, "follow")

    monkeypatch.setattr(miniapp_ep.settings, "LINE_CHANNEL_ACCESS_TOKEN", "tok-admin-678clhio")
    seen_auth: List[str] = []

    def _mock_profile(req: httpx.Request) -> httpx.Response:
        seen_auth.append(req.headers.get("Authorization", ""))
        uid = req.url.path.rsplit("/", 1)[-1]
        if uid == OWNER_UID:
            return httpx.Response(200, json={"userId": uid, "displayName": "Araya Admin", "pictureUrl": "https://img/own.jpg"})
        return httpx.Response(404, json={"message": "Not found"})

    res = await store.refresh_followers(transport=httpx.MockTransport(_mock_profile), token="tok-admin-678clhio")
    assert res["ok"] is True
    assert res["following"] == 1
    assert res["unfollowed"] == 1
    assert all(a == "Bearer tok-admin-678clhio" for a in seen_auth)
    assert store.get_member(OWNER_UID)["display_name"] == "Araya Admin"
    assert store.get_member(FOLLOWER_ONLY_UID)["is_following"] is False


@pytest.mark.asyncio
async def test_charter_5_layer_offboard_restore_and_team_broadcast(tmp_path: Path, monkeypatch):
    trust_db, shop_db = _seed_legacy_dbs(tmp_path)
    reg_path = tmp_path / "rich_menu_reg.json"
    reg_path.write_text(json.dumps({"locked_default_id": "rm_locked_001", "sister_shop_id": "rm_shop_001"}), encoding="utf-8")

    store = AdminCharterStore(
        tmp_path / "charter_5l.json",
        trust_db_path=trust_db,
        shop_db_path=shop_db,
        registry_path=reg_path,
    )
    store.seed_initial_state(owner_uid=OWNER_UID, trust_db_path=trust_db, shop_db_path=shop_db)
    store.record_oa_event(TRUST_ADM_UID, "follow", display_name="Trust Helper")
    store.record_oa_event(SHOP_MGR_UID, "follow", display_name="Shop Mgr")
    store.record_oa_event(SHOP_OP_UID, "follow", display_name="Shop Op")
    store.record_oa_event(FOLLOWER_ONLY_UID, "unfollow", display_name="Left User")

    await store.set_member_roles(TRUST_ADM_UID, trust="TRUST_ADMIN", actor_uid=OWNER_UID, sync_targets=True)
    assert store.get_authorized_rooms(TRUST_ADM_UID) == ["trust"]
    assert set(store.list_room_recipient_uids("trust")) == {OWNER_UID, TRUST_ADM_UID}
    assert set(store.list_room_recipient_uids("shop")) == {OWNER_UID, SHOP_MGR_UID, SHOP_OP_UID}

    # Register offboard hook (simulating app.alerts.store.purge_user_subscriptions)
    purged_uids: List[str] = []
    store.register_offboard_hook(lambda uid: purged_uids.append(uid))

    # Mock Rich Menu service + :8095 internal API
    linked_rm: List[tuple[str, str]] = []

    class _FakeRmSvc:
        async def link_rich_menu_to_user(self, uid: str, rm_id: str) -> bool:
            linked_rm.append((uid, rm_id))
            return True

        async def unlink_rich_menu_from_user(self, uid: str) -> bool:
            return True

    shop_posts: List[Dict[str, Any]] = []

    def _mock_shop_api(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        shop_posts.append(body)
        return httpx.Response(200, json={"ok": True})

    pre_offboard_ts = int(time.time()) - 5
    assert store.is_session_valid(SHOP_MGR_UID, pre_offboard_ts) is True

    off_res = await store.offboard_member(
        SHOP_MGR_UID,
        actor_uid=OWNER_UID,
        actor_name="Owner",
        reason="Ended shift",
        shop_transport=httpx.MockTransport(_mock_shop_api),
        rich_menu_service=_FakeRmSvc(),
    )
    assert off_res["ok"] is True
    assert off_res["status"] == "REVOKED"
    assert off_res["checklist"] == {
        "roles_cleared": True,
        "rich_menu_locked": True,
        "push_purged": True,
        "sessions_revoked": True,
        "broadcast_excluded": True,
    }
    assert linked_rm == [(SHOP_MGR_UID, "rm_locked_001")]
    assert purged_uids == [SHOP_MGR_UID]
    assert store.is_revoked(SHOP_MGR_UID) is True
    assert store.is_session_valid(SHOP_MGR_UID, pre_offboard_ts) is False
    assert store.get_authorized_rooms(SHOP_MGR_UID) == []
    assert SHOP_MGR_UID not in store.list_room_recipient_uids("shop")
    assert shop_posts[-1]["revoked_uids"][SHOP_MGR_UID] == off_res["revoked_epoch"]
    assert shop_posts[-1]["remove_staff_uid"] == SHOP_MGR_UID

    # Verify Trust DB received revoked_uids_json
    conn_t = sqlite3.connect(str(trust_db))
    rev_row = conn_t.execute("SELECT value FROM system_settings WHERE key = 'revoked_uids_json'").fetchone()
    conn_t.close()
    assert rev_row and SHOP_MGR_UID in json.loads(rev_row[0])

    # Owner cannot be offboarded
    with pytest.raises(ValueError):
        await store.offboard_member(OWNER_UID, actor_uid=OWNER_UID, actor_name="Owner")

    # Team Broadcast: sends ONLY to ACTIVE + is_following in scope, skips REVOKED, uses Admin Pool failover on 429
    monkeypatch.setattr(miniapp_ep.settings, "LINE_SIMULATION_MODE", False)
    monkeypatch.setattr(miniapp_ep.settings, "LINE_CHANNEL_ACCESS_TOKEN", "tok-admin-primary")
    monkeypatch.setattr(miniapp_ep.settings, "LINE_NOTIFY_CHANNEL_ACCESS_TOKEN", "tok-admin-failover")

    sent_pushes: List[tuple[str, str]] = []

    def _mock_broadcast_http(req: httpx.Request) -> httpx.Response:
        auth = req.headers.get("Authorization", "")
        payload = json.loads(req.content.decode("utf-8"))
        to_uid = payload["to"]
        if auth == "Bearer tok-admin-primary":
            return httpx.Response(429, json={"message": "quota exceeded"})
        sent_pushes.append((auth, to_uid))
        return httpx.Response(200, json={})

    bc_res = await store.send_team_broadcast(
        title="ติดตั้ง Alerts PWA",
        body="เปิดใน Safari/Chrome",
        audience="all_admins",
        target_uids=None,
        cta_url="https://alerts.a14s.dev/?openExternalBrowser=1",
        actor_uid=OWNER_UID,
        transport=httpx.MockTransport(_mock_broadcast_http),
    )
    assert bc_res["ok"] is True
    assert bc_res["sent_count"] == 3  # OWNER_UID + TRUST_ADM_UID + SHOP_OP_UID
    assert bc_res["skipped_revoked"] == 1  # SHOP_MGR_UID skipped!
    assert bc_res["quota_used_delta"] == 3
    sent_uids = {u for _, u in sent_pushes}
    assert sent_uids == {OWNER_UID, TRUST_ADM_UID, SHOP_OP_UID}
    assert SHOP_MGR_UID not in sent_uids
    assert FOLLOWER_ONLY_UID not in sent_uids

    # Restore member: succeeds only if following; keeps all roles NONE; pre-offboard iat stays invalid!
    res_restore = await store.restore_member(SHOP_MGR_UID, actor_uid=OWNER_UID, actor_name="Owner", shop_transport=httpx.MockTransport(_mock_shop_api))
    assert res_restore["status"] == "ACTIVE"
    assert res_restore["roles"] == {"trade": "NONE", "trust": "NONE", "shop": "NONE"}
    assert store.is_revoked(SHOP_MGR_UID) is False
    assert store.is_session_valid(SHOP_MGR_UID, pre_offboard_ts) is False
    assert store.is_session_valid(SHOP_MGR_UID, off_res["revoked_epoch"] + 5) is True

    # Unfollowed user cannot be restored
    with pytest.raises(ValueError):
        await store.restore_member(FOLLOWER_ONLY_UID, actor_uid=OWNER_UID, actor_name="Owner")


@pytest.mark.asyncio
async def test_webhook_line_records_oa_drops_revoked_and_isolates_shop_operator(monkeypatch):
    admin_charter.reset_for_tests()
    admin_charter.record_oa_event(SHOP_OP_UID, "follow", display_name="Op")
    await admin_charter.set_member_roles(SHOP_OP_UID, shop="SHOP_OPERATOR", actor_uid=OWNER_UID, sync_targets=False)

    admin_charter.record_oa_event(SHOP_MGR_UID, "follow", display_name="Mgr")
    await admin_charter.offboard_member(SHOP_MGR_UID, actor_uid=OWNER_UID, actor_name="Owner")

    monkeypatch.setattr(
        webhook_line,
        "resolve_admin_uids_for_rich_menu",
        lambda: {"owner_uid": OWNER_UID, "sister_uid": "", "shop_manager_uids": []},
    )
    monkeypatch.setattr(
        webhook_line,
        "read_rich_menu_registry",
        lambda: {"sister_shop_id": "rm_sister_shop", "locked_default_id": "rm_locked_def"},
    )
    monkeypatch.setattr(webhook_line, "verify_line_signature", lambda body, sig: True)

    persisted_users: List[str] = []
    monkeypatch.setattr(webhook_line, "_persist_user_id", lambda uid: persisted_users.append(uid))
    link_calls: List[tuple[str, str]] = []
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
                    {"type": "message", "source": {"type": "user", "userId": SHOP_OP_UID}, "message": {"type": "text", "text": "hi"}},
                    {"type": "message", "source": {"type": "user", "userId": SHOP_MGR_UID}, "message": {"type": "text", "text": "hi"}},
                    {"type": "follow", "source": {"type": "user", "userId": FOLLOWER_ONLY_UID}},
                ]
            },
            headers={"X-Line-Signature": "mock"},
        )
        assert resp.status_code == 200
        assert resp.json()["processed"] == 0
        assert FOLLOWER_ONLY_UID in persisted_users

    # SHOP_OPERATOR got sister_shop_id, REVOKED SHOP_MGR_UID got locked_default_id, neither entered trading pipeline
    assert (SHOP_OP_UID, "rm_sister_shop") in link_calls
    assert (SHOP_MGR_UID, "rm_locked_def") in link_calls
    assert SHOP_OP_UID not in persisted_users
    assert SHOP_MGR_UID not in persisted_users
    assert admin_charter.get_member(FOLLOWER_ONLY_UID)["is_following"] is True
    admin_charter.reset_for_tests()


@pytest.mark.asyncio
async def test_miniapp_charter_api_endpoints_and_session_revocation(tmp_path: Path, monkeypatch):
    trust_db, shop_db = _seed_legacy_dbs(tmp_path)
    admin_charter.reset_for_tests()

    monkeypatch.setattr(miniapp_ep, "_TRUST_DB_PATH", trust_db)
    monkeypatch.setattr(miniapp_ep, "_SHOP_DB_PATH", shop_db)
    monkeypatch.setattr(miniapp_ep, "_allowed_user_ids", lambda: {OWNER_UID, TRUST_ADM_UID, SHOP_OP_UID})
    monkeypatch.setattr(miniapp_ep.settings, "LINE_ADMIN_USER_ID", OWNER_UID)

    async def fake_verify(token: str):
        if token == "tok_own":
            return {"sub": OWNER_UID, "name": "Owner"}
        if token == "tok_trust":
            return {"sub": TRUST_ADM_UID, "name": "TrustAdm"}
        return {"sub": SHOP_OP_UID, "name": "ShopOp"}

    monkeypatch.setattr(miniapp_ep, "verify_liff_id_token", fake_verify)
    monkeypatch.setattr(
        miniapp_ep,
        "_fetch_four_oa_quotas_async",
        AsyncMock(return_value={"oa_count": 4, "accounts": [], "admin_pool": {"limit": 600, "used": 10, "remaining": 590}}),
    )
    monkeypatch.setattr(miniapp_ep, "_count_pwa_devices", lambda uid: 2 if uid == OWNER_UID else 0)

    admin_charter.record_oa_event(TRUST_ADM_UID, "follow", display_name="Trust Admin")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. GET /governance returns strict OA-only Charter + pwa_device_count + alerts_public_url
        r_get = await client.get("/api/v1/miniapp/governance", headers={"Authorization": "Bearer tok_own"})
        assert r_get.status_code == 200
        d_get = r_get.json()
        assert d_get["alerts_public_url"] == "https://alerts.a14s.dev"
        assert SHOP_OP_UID not in d_get["governance"]["shop_manager_uids"]
        assert d_get["governance"]["shop_operator_uids"] == [SHOP_OP_UID]
        by_uid = {m["line_uid"]: m for m in d_get["charter_members"]}
        assert UNLINKED_INV_UID not in by_uid
        assert by_uid[OWNER_UID]["pwa_device_count"] == 2
        assert by_uid[SHOP_OP_UID]["roles"]["shop"] == "SHOP_OPERATOR"
        assert by_uid[SHOP_OP_UID]["is_shop_operator"] is True
        assert by_uid[SHOP_OP_UID]["is_shop_manager"] is False

        # 2. Non-owner gets 403 on Charter mutation routes
        r_non = await client.post(
            "/api/v1/miniapp/governance/roles",
            headers={"Authorization": "Bearer tok_trust"},
            json={"line_uid": TRUST_ADM_UID, "trust": "TRUST_ADMIN"},
        )
        assert r_non.status_code == 403

        # 3. Owner assigns TRUST_ADMIN
        r_role = await client.post(
            "/api/v1/miniapp/governance/roles",
            headers={"Authorization": "Bearer tok_own"},
            json={"line_uid": TRUST_ADM_UID, "trust": "TRUST_ADMIN"},
        )
        assert r_role.status_code == 200
        assert r_role.json()["roles"]["trust"] == "TRUST_ADMIN"

        # 4. Issue hl_ session for SHOP_OP_UID, verify valid, then offboard -> stale session rejected (401/403)!
        hl_op, _ = miniapp_ep.issue_miniapp_session_token({"sub": SHOP_OP_UID, "name": "ShopOp"})
        assert (await client.get("/api/v1/miniapp/me", headers={"Authorization": f"Bearer {hl_op}"})).status_code == 200

        r_off = await client.post(
            "/api/v1/miniapp/governance/offboard",
            headers={"Authorization": "Bearer tok_own"},
            json={"line_uid": SHOP_OP_UID, "reason": "Left team"},
        )
        assert r_off.status_code == 200
        assert r_off.json()["status"] == "REVOKED"

        r_stale = await client.get("/api/v1/miniapp/me", headers={"Authorization": f"Bearer {hl_op}"})
        assert r_stale.status_code in (401, 403)

        # 5. Broadcast preview & install_pwa server-side CTA resolution with 0 LINE quota spent
        r_prev = await client.post(
            "/api/v1/miniapp/governance/broadcast",
            headers={"Authorization": "Bearer tok_own"},
            json={
                "title": "Install Alerts",
                "body": "Open external browser",
                "audience": "all_admins",
                "cta_url": "",
                "cta_preset": "install_pwa",
                "preview_only": True,
            },
        )
        assert r_prev.status_code == 200
        assert r_prev.json()["preview_only"] is True
        assert r_prev.json()["skipped_revoked"] >= 1

        monkeypatch.setattr(miniapp_ep.settings, "LINE_SIMULATION_MODE", True)
        r_send_preset = await client.post(
            "/api/v1/miniapp/governance/broadcast",
            headers={"Authorization": "Bearer tok_own"},
            json={
                "title": "Install Alerts",
                "body": "Open external browser",
                "audience": "all_admins",
                "cta_url": "",
                "cta_preset": "install_pwa",
                "preview_only": False,
            },
        )
        assert r_send_preset.status_code == 200
        assert r_send_preset.json()["cta_url"] == "https://alerts.a14s.dev/?openExternalBrowser=1"
        assert r_send_preset.json()["skipped_revoked"] >= 1

        # 6. Restore SHOP_OP_UID back to ACTIVE with NONE roles
        r_rest = await client.post(
            "/api/v1/miniapp/governance/restore",
            headers={"Authorization": "Bearer tok_own"},
            json={"line_uid": SHOP_OP_UID},
        )
        assert r_rest.status_code == 200
        assert r_rest.json()["status"] == "ACTIVE"
        assert r_rest.json()["roles"] == {"trade": "NONE", "trust": "NONE", "shop": "NONE"}

    admin_charter.reset_for_tests()


def test_frontend_charter_broadcast_and_palette_contract():
    gov_js = (STATIC_ROOT / "js" / "views" / "governance.js").read_text(encoding="utf-8")
    i18n_js = (STATIC_ROOT / "js" / "i18n.js").read_text(encoding="utf-8")
    app_css = (STATIC_ROOT / "css" / "app.css").read_text(encoding="utf-8")

    # Charter & Broadcast UI contracts + TH/EN parity
    assert "ดึงเฉพาะเพื่อนใน LINE OA RichMeWell Admin (@678clhio) เท่านั้น" in i18n_js
    assert "ส่งลิงก์ติดตั้งแอปแจ้งเตือน PWA" in i18n_js
    assert "Send PWA Alert App Install Link" in i18n_js
    assert "gov-charter-card" in gov_js
    assert "gov-broadcast-card" in gov_js
    assert "gov-offboard-btn" in gov_js
    assert "gov-bc-preset-pwa" in gov_js
    assert "/api/v1/miniapp/governance/roles" in gov_js
    assert "/api/v1/miniapp/governance/offboard" in gov_js
    assert "/api/v1/miniapp/governance/broadcast" in gov_js
    assert "/api/v1/miniapp/governance/nickname" in gov_js
    assert "gov-charter-archive" in gov_js
    assert "gov-nickname-pill" in gov_js
    assert 'class="gov-member-sub">${esc(maskedUid)}' not in gov_js

    # Zero legacy a14s branding, legacy shop_notify_uid checkboxes, raw staff UID form, or audit_logs leakage
    assert "a14s" not in i18n_js.lower()
    assert "a14s" not in gov_js.lower()
    assert "cta_preset" in gov_js and "install_pwa" in gov_js
    assert 'data-gov-biz="team"' in gov_js
    assert 'data-gov-biz="comms"' in gov_js
    assert 'data-gov-biz="business"' in gov_js
    assert 'name="shop_notify_uid"' not in gov_js
    assert 'id="m-gov-staff-uid"' not in gov_js
    assert "audit_logs" not in gov_js
    for bad_hex in ("#06090e", "#0d131f", "#0f172a", "#070c16", "#38bdf8"):
        assert bad_hex not in gov_js.lower()
        assert bad_hex not in app_css.lower()


@pytest.mark.asyncio
async def test_fetch_and_record_oa_profile_strict_200_and_404_skip(tmp_path):
    store = AdminCharterStore(
        path=tmp_path / "admin_charter.json",
        trust_db_path=tmp_path / "missing_trust.db",
        shop_db_path=tmp_path / "missing_shop.db",
    )
    store.seed_initial_state(owner_uid=OWNER_UID, trust_db_path=tmp_path / "t.db", shop_db_path=tmp_path / "s.db")
    store.record_oa_event(SHOP_MGR_UID, "follow", display_name="Sister Old")

    def _handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith(f"/{SHOP_MGR_UID}"):
            return httpx.Response(404, json={"message": "Not found"})
        if path.endswith(f"/{SHOP_OP_UID}"):
            return httpx.Response(
                200,
                json={"displayName": "Nong Op", "pictureUrl": "https://profile.line-scdn.net/op-photo"},
            )
        if path.endswith(f"/{UNLINKED_INV_UID}"):
            return httpx.Response(404, json={"message": "Not found"})
        return httpx.Response(400, json={"message": "Bad UID"})

    transport = httpx.MockTransport(_handler)

    # 1. Verified @678clhio friend (200 OK) is saved with real displayName + pictureUrl
    ok_res = await store.fetch_and_record_oa_profile(
        SHOP_OP_UID,
        "follow",
        token="valid_admin_oa_token_1234567890",
        transport=transport,
    )
    assert ok_res["ok"] is True
    assert ok_res["verified"] is True
    op_member = store.get_member(SHOP_OP_UID)
    assert op_member is not None
    assert op_member["display_name"] == "Nong Op"
    assert op_member["picture_url"] == "https://profile.line-scdn.net/op-photo"
    assert op_member["oa_verified"] is True
    assert op_member["section"] == "active"

    # 2. Unknown non-friend (404) must NOT be added to Charter
    non_friend_res = await store.fetch_and_record_oa_profile(
        UNLINKED_INV_UID,
        "login",
        token="valid_admin_oa_token_1234567890",
        transport=transport,
    )
    assert non_friend_res["verified"] is False
    assert store.get_member(UNLINKED_INV_UID) is None

    # 3. Tracked member who blocked/unfollowed (404) is marked unfollowed & archived
    unfollow_res = await store.fetch_and_record_oa_profile(
        SHOP_MGR_UID,
        "login",
        token="valid_admin_oa_token_1234567890",
        transport=transport,
    )
    assert unfollow_res["is_following"] is False
    sis = store.get_member(SHOP_MGR_UID)
    assert sis is not None
    assert sis["is_following"] is False
    assert sis["section"] == "archived"


@pytest.mark.asyncio
async def test_refresh_followers_discovery_probe_and_prune_invalid(tmp_path):
    trust_db, shop_db = _seed_legacy_dbs(tmp_path)

    store = AdminCharterStore(
        path=tmp_path / "admin_charter.json",
        trust_db_path=trust_db,
        shop_db_path=shop_db,
    )
    store.seed_initial_state(owner_uid=OWNER_UID, trust_db_path=trust_db, shop_db_path=shop_db)
    # Inject synthetic test UID that should be pruned on 400
    FAKE_UID = "U9999999999999999"
    store.record_oa_event(FAKE_UID, "staff_migration", display_name="Fake Bot")

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/followers/ids"):
            # Simulate Free/Unverified OA 403 fallback
            return httpx.Response(403, json={"message": "Unverified OA"})
        if req.url.path.endswith(f"/{OWNER_UID}"):
            return httpx.Response(200, json={"displayName": "Araya Owner", "pictureUrl": "https://profile.line-scdn.net/owner"})
        if req.url.path.endswith(f"/{SHOP_MGR_UID}"):
            return httpx.Response(200, json={"displayName": "Anya Real", "pictureUrl": "https://profile.line-scdn.net/anya"})
        if req.url.path.endswith(f"/{UNLINKED_INV_UID}"):
            return httpx.Response(404, json={"message": "Not a friend"})
        if req.url.path.endswith(f"/{FAKE_UID}"):
            return httpx.Response(400, json={"message": "Invalid userId"})
        return httpx.Response(404, json={"message": "Not found"})

    res = await store.refresh_followers(
        token="valid_admin_oa_token_1234567890",
        transport=httpx.MockTransport(_handler),
    )
    assert res["ok"] is True
    assert res["following"] == 2
    assert res["pruned"] == 1

    members = {m["line_uid"]: m for m in store.list_charter_members()}
    assert OWNER_UID in members and members[OWNER_UID]["picture_url"] == "https://profile.line-scdn.net/owner"
    assert SHOP_MGR_UID in members and members[SHOP_MGR_UID]["display_name"] == "Anya Real"
    assert members[SHOP_MGR_UID]["picture_url"] == "https://profile.line-scdn.net/anya"
    # Unlinked Trust investor (404) & synthetic UID (400) must NOT appear!
    assert UNLINKED_INV_UID not in members
    assert FAKE_UID not in members


@pytest.mark.asyncio
async def test_governance_nickname_endpoint_and_archive_section(tmp_path, monkeypatch):
    trust_db, shop_db = _seed_legacy_dbs(tmp_path)
    admin_charter.reset_for_tests()
    admin_charter.record_oa_event(SHOP_MGR_UID, "follow", display_name="Anya", picture_url="https://profile.line-scdn.net/anya")

    monkeypatch.setattr(miniapp_ep, "_TRUST_DB_PATH", trust_db)
    monkeypatch.setattr(miniapp_ep, "_SHOP_DB_PATH", shop_db)
    monkeypatch.setattr(miniapp_ep, "_allowed_user_ids", lambda: {OWNER_UID, SHOP_MGR_UID})
    monkeypatch.setattr(miniapp_ep.settings, "LINE_ADMIN_USER_ID", OWNER_UID)

    async def _fake_verify(token: str):
        if token == "tok_own":
            return {"sub": OWNER_UID, "name": "Owner"}
        return {"sub": SHOP_MGR_UID, "name": "Anya"}

    monkeypatch.setattr(miniapp_ep, "verify_liff_id_token", _fake_verify)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Non-owner forbidden
        r_forbid = await client.post(
            "/api/v1/miniapp/governance/nickname",
            headers={"Authorization": "Bearer tok_sis"},
            json={"line_uid": SHOP_MGR_UID, "nickname": "พี่สาว"},
        )
        assert r_forbid.status_code == 403

        # Owner sets nickname
        r_set = await client.post(
            "/api/v1/miniapp/governance/nickname",
            headers={"Authorization": "Bearer tok_own"},
            json={"line_uid": SHOP_MGR_UID, "nickname": "  พี่สาว · ฝ่ายแพ็คของ  "},
        )
        assert r_set.status_code == 200
        body = r_set.json()
        assert body["nickname"] == "พี่สาว · ฝ่ายแพ็คของ"
        sis_row = next(m for m in body["charter_members"] if m["line_uid"] == SHOP_MGR_UID)
        assert sis_row["nickname"] == "พี่สาว · ฝ่ายแพ็คของ"
        assert sis_row["section"] == "active"

        # Owner clears nickname
        r_clr = await client.post(
            "/api/v1/miniapp/governance/nickname",
            headers={"Authorization": "Bearer tok_own"},
            json={"line_uid": SHOP_MGR_UID, "nickname": ""},
        )
        assert r_clr.status_code == 200
        assert r_clr.json()["nickname"] == ""

    admin_charter.reset_for_tests()
