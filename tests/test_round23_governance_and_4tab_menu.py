"""Round 23 tests: Owner 4-Tab Rich Menu, Multi-Manager Isolation & Unlink, LINE Profile Directory & Standalone Governance Shell."""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.api.v1.endpoints import miniapp as miniapp_ep
from app.main import app
from app.services.admin_charter import admin_charter
from app.services.line_cli import rich_menu

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_ROOT = REPO_ROOT / "app" / "miniapp" / "static"

OWNER_UID = "U1111111111111111"
SISTER_UID = "U2222222222222222"
MGR2_UID = "U3333333333333333"
MEMBER_UID = "U4444444444444444"
INACTIVE_UID = "U5555555555555555"

FORBIDDEN_DARK_HEXES = ("#06090e", "#0d131f", "#0f172a", "#070c16", "#38bdf8")
RAW_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "]"
)


def _create_mock_trust_db(
    db_path: Path,
    *,
    with_line_profile_cols: bool = True,
    allowed_json: str | None = None,
    sister_uid: str = SISTER_UID,
) -> Path:
    conn = sqlite3.connect(str(db_path))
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
    extra_cols = (
        ", line_display_name TEXT NOT NULL DEFAULT '', line_picture_url TEXT NOT NULL DEFAULT '', line_profile_synced_at TEXT"
        if with_line_profile_cols
        else ""
    )
    conn.execute(
        f"""
        CREATE TABLE investors (
            investor_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            full_name TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'INVESTOR',
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            allowed_line_uid TEXT
            {extra_cols}
        )
        """
    )
    rows = [
        ("ADMIN_OWNER", "Araya Owner", "Araya Sawasdichai", "ADMIN_OWNER", "ACTIVE", OWNER_UID),
        ("INV_002", "Anya Sister", "Anya Partner", "INVESTOR", "ACTIVE", SISTER_UID),
        ("INV_003", "Somchai Helper", "Somchai Helper", "INVESTOR", "ACTIVE", MGR2_UID),
        ("INV_004", "Suda Member", "Suda Member", "INVESTOR", "ACTIVE", MEMBER_UID),
        ("INV_005", "Inactive User", "Inactive User", "INVESTOR", "INACTIVE", INACTIVE_UID),
    ]
    for inv_id, disp, full, role, st, uid in rows:
        if with_line_profile_cols:
            conn.execute(
                """
                INSERT INTO investors (investor_id, display_name, full_name, role, status, allowed_line_uid, line_display_name, line_picture_url, line_profile_synced_at)
                VALUES (?, ?, ?, ?, ?, ?, '', '', NULL)
                """,
                (inv_id, disp, full, role, st, uid),
            )
        else:
            conn.execute(
                "INSERT INTO investors (investor_id, display_name, full_name, role, status, allowed_line_uid) VALUES (?, ?, ?, ?, ?, ?)",
                (inv_id, disp, full, role, st, uid),
            )

    conn.execute("INSERT INTO system_settings VALUES ('trust_owner_admin_uid', ?, '2026-11-27')", (OWNER_UID,))
    conn.execute("INSERT INTO system_settings VALUES ('shop_sister_admin_uid', ?, '2026-11-27')", (sister_uid,))
    if allowed_json is not None:
        conn.execute("INSERT INTO system_settings VALUES ('shop_allowed_admin_uids_json', ?, '2026-11-27')", (allowed_json,))
    conn.commit()
    conn.close()
    return db_path


# ---------------------------------------------------------------------------
# 1. Owner 4-Tab Rich Menu Spec & Warm Ivory / Forest HTML Purity
# ---------------------------------------------------------------------------

def test_r23_owner_4tab_rich_menu_spec_purity_and_labels(monkeypatch):
    monkeypatch.setenv("HOMELAB_ANTIGRAVITY_URL", "https://antigravity.example/session")
    liff_id = "2012540531-S5Ozs4US"

    assert rich_menu.RICH_MENU_ALIAS_ACCESS == "homelab-tab-access"

    # Tab 1: Trade (4 tab switches + Manage Portfolio hero + ONLY Workflow & Agentic in Row 2)
    s_main = rich_menu.get_homelab_rich_menu_spec(liff_id, tab="main", layout="4tab")
    assert s_main["name"] == "RichMeWell Admin Owner Tab 1 (Trade)"
    assert s_main["chatBarText"] == "RichMeWell"
    assert len(s_main["chatBarText"]) <= 14
    assert len(s_main["areas"]) == 7  # 4 tabs + 1 hero + 2 Row 2
    tab_aliases = [a["action"]["richMenuAliasId"] for a in s_main["areas"][:4]]
    assert tab_aliases == [
        rich_menu.RICH_MENU_ALIAS_MAIN,
        rich_menu.RICH_MENU_ALIAS_MORE,
        rich_menu.RICH_MENU_ALIAS_SHOP,
        rich_menu.RICH_MENU_ALIAS_ACCESS,
    ]
    # Exact 625px x 4 equal columns covering 2500px width
    assert [a["bounds"] for a in s_main["areas"][:4]] == [
        {"x": 0, "y": 0, "width": 625, "height": 220},
        {"x": 625, "y": 0, "width": 625, "height": 220},
        {"x": 1250, "y": 0, "width": 625, "height": 220},
        {"x": 1875, "y": 0, "width": 625, "height": 220},
    ]
    main_labels = [a["action"]["label"] for a in s_main["areas"][4:]]
    assert main_labels == ["Manage Portfolio", "Workflow", "Scheduled"]
    assert all("governance" not in str(a["action"].get("uri", "")).lower() for a in s_main["areas"])

    # Tab 2: Trust (4 tab switches + Manage Trust Fund hero + ONLY งานสมาชิก & งานบัญชี in Row 2)
    s_more = rich_menu.get_homelab_rich_menu_spec(liff_id, tab="more", layout="4tab")
    assert s_more["name"] == "RichMeWell Admin Owner Tab 2 (Trust)"
    assert len(s_more["areas"]) == 7
    more_labels = [a["action"]["label"] for a in s_more["areas"][4:]]
    assert more_labels == ["Manage Trust Fund", "งานสมาชิก", "งานบัญชี"]
    assert all("governance" not in str(a["action"].get("uri", "")).lower() for a in s_more["areas"])

    # Tab 3: Shop (4 tab switches + dynamic <store_name> hero + Broadcast / Orders / ตั้งค่าร้าน & QR)
    s_shop = rich_menu.get_homelab_rich_menu_spec(liff_id, tab="shop", layout="4tab", store_name="RichMeWell Shop")
    assert s_shop["name"] == "RichMeWell Admin Owner Tab 3 (Shop)"
    assert len(s_shop["areas"]) == 8
    shop_labels = [a["action"]["label"] for a in s_shop["areas"][4:]]
    assert shop_labels == ["RichMeWell Shop", "Broadcast", "Orders", "ตั้งค่าร้าน & QR"]
    assert "/?tab=settings" in s_shop["areas"][7]["action"]["uri"]

    # Tab 4: Chapter (Owner-only) — Hero (?tab=governance) + 3-col Row 2 (Shop / 3-OA / Agentic)
    s_acc = rich_menu.get_homelab_rich_menu_spec(liff_id, tab="access", layout="4tab")
    assert s_acc["name"] == "RichMeWell Admin Owner Tab 4 (Chapter)"
    assert len(s_acc["areas"]) == 8
    hero_acc, r2_c1, r2_c2, r2_c3 = s_acc["areas"][4], s_acc["areas"][5], s_acc["areas"][6], s_acc["areas"][7]
    assert hero_acc["action"]["uri"] == f"https://miniapp.line.me/{liff_id}?tab=governance"
    assert r2_c1["action"]["uri"] == f"https://miniapp.line.me/{liff_id}?tab=governance&biz=shop"
    assert r2_c2["action"]["uri"] == f"https://miniapp.line.me/{liff_id}?tab=governance&biz=overview"
    assert r2_c3["action"]["label"] == "Agentic"

    # LINE Messaging API constraint: chatBarText <= 14 chars/graphemes & EVERY action.label <= 20 chars across all 6 menu variants
    for tab_key in ("main", "more", "shop", "access", "sister_shop", "locked_default"):
        spec = rich_menu.get_homelab_rich_menu_spec(liff_id, tab=tab_key, layout="4tab")
        assert len(spec["chatBarText"]) <= 14
        chat_bar_graphemes = sum(1 for ch in spec["chatBarText"] if unicodedata.category(ch) != "Mn")
        assert 1 <= chat_bar_graphemes <= 14
        for area in spec["areas"]:
            lbl = area["action"].get("label")
            if lbl is not None:
                assert len(lbl) <= 20, f"Label too long ({len(lbl)}) in tab={tab_key}: {lbl!r}"


def test_r23_4tab_rich_menu_html_palette_zero_dark_hexes_and_zero_emojis():
    for tab_key in ("main", "more", "shop", "access", "sister_shop", "locked_default"):
        html = rich_menu._get_rich_menu_html_4tab(tab=tab_key)
        low = html.lower()
        assert "a14s" not in low, f"Legacy brand 'a14s' found in 4tab HTML for tab={tab_key}"
        assert "#f7f5f0" in low, f"Missing Warm Ivory #F7F5F0 on tab={tab_key}"
        assert "#1b4332" in low, f"Missing Forest #1B4332 on tab={tab_key}"
        for bad_hex in FORBIDDEN_DARK_HEXES:
            assert bad_hex not in low, f"Forbidden legacy dark hex {bad_hex} found on tab={tab_key}"
        assert not RAW_EMOJI_RE.search(html), f"Raw emoji found in 4tab HTML for tab={tab_key}"

    html_locked = rich_menu._get_rich_menu_html_4tab(tab="locked_default")
    assert "RichMeWell Admin" in html_locked

    # Verify all 4 tab labels appear on the 4-tab bar (Round 24: Tab 4 renamed สิทธิ์ -> Chapter)
    html_access = rich_menu._get_rich_menu_html_4tab(tab="access")
    for label in ("Trade", "Trust", "Shop", "Chapter"):
        assert label in html_access


# ---------------------------------------------------------------------------
# 2. Multi-Manager Rich Menu Sync, Automatic Unlink & DB Resolution
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_r23_multi_manager_rich_menu_sync_and_automatic_unlink_on_revoke(tmp_path: Path, monkeypatch):
    svc = rich_menu.LineRichMenuService(token="real-token")
    svc.is_simulation = False

    linked_calls: List[tuple[str, str]] = []
    unlinked_calls: List[str] = []
    aliases_set: List[tuple[str, str]] = []
    created_counter = {"n": 0}

    def _next_id(spec):
        created_counter["n"] += 1
        return f"rm_{created_counter['n']:02d}"

    monkeypatch.setattr(svc, "list_rich_menus", AsyncMock(return_value=[]))
    monkeypatch.setattr(svc, "create_rich_menu", AsyncMock(side_effect=_next_id))
    monkeypatch.setattr(svc, "upload_rich_menu_image", AsyncMock(return_value=True))
    monkeypatch.setattr(svc, "upsert_rich_menu_alias", AsyncMock(side_effect=lambda a, r: aliases_set.append((a, r)) or True))
    monkeypatch.setattr(svc, "set_default_rich_menu", AsyncMock(return_value=True))
    monkeypatch.setattr(svc, "link_rich_menu_to_user", AsyncMock(side_effect=lambda u, r: linked_calls.append((u, r)) or True))
    monkeypatch.setattr(svc, "unlink_rich_menu_from_user", AsyncMock(side_effect=lambda u: unlinked_calls.append(u) or True))
    monkeypatch.setattr(svc, "delete_rich_menu", AsyncMock(return_value=True))

    async def fake_render(out_path, *, tab="main", quality=85, eod_summary=None, layout="4tab"):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"\xff\xd8\xff\xe0MOCKJPEG")
        return out_path

    reg_path = tmp_path / "rich_menu_registry.json"

    # Sync #1: Owner + 2 Shop Managers (Sister + MGR2) -> both managers linked to sister_shop_id
    res1 = await rich_menu.sync_per_user_admin_rich_menus(
        service=svc,
        output_dir=tmp_path / "imgs",
        registry_path=reg_path,
        owner_uid=OWNER_UID,
        shop_manager_uids=[SISTER_UID, MGR2_UID],
        layout="4tab",
        render_fn=fake_render,
    )
    assert res1["refreshed"] is True
    assert res1["layout"] == "4tab"
    assert res1["menu_ids"]["access"] == "rm_04"
    reg1 = json.loads(reg_path.read_text(encoding="utf-8"))
    assert reg1["owner_access_id"] == "rm_04"
    assert res1["linked_manager_uids"] == [SISTER_UID, MGR2_UID]
    assert res1["unlinked_manager_uids"] == []
    assert linked_calls == [
        (OWNER_UID, "rm_01"),
        (SISTER_UID, "rm_05"),
        (MGR2_UID, "rm_05"),
    ]
    assert unlinked_calls == []
    assert [a for a, _ in aliases_set] == [
        rich_menu.RICH_MENU_ALIAS_MAIN,
        rich_menu.RICH_MENU_ALIAS_MORE,
        rich_menu.RICH_MENU_ALIAS_SHOP,
        rich_menu.RICH_MENU_ALIAS_ACCESS,
    ]

    # Sync #2: MGR2 is unchecked/revoked (only SISTER remains) -> unlink_rich_menu_from_user called ONLY for MGR2!
    linked_calls.clear()
    unlinked_calls.clear()
    res2 = await rich_menu.sync_per_user_admin_rich_menus(
        service=svc,
        output_dir=tmp_path / "imgs",
        registry_path=reg_path,
        owner_uid=OWNER_UID,
        shop_manager_uids=[SISTER_UID],
        layout="4tab",
        render_fn=fake_render,
    )
    assert res2["refreshed"] is True
    assert res2["linked_manager_uids"] == [SISTER_UID]
    assert res2["unlinked_manager_uids"] == [MGR2_UID]
    assert unlinked_calls == [MGR2_UID]
    assert OWNER_UID not in unlinked_calls
    assert SISTER_UID not in unlinked_calls

    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    assert reg["shop_manager_uids"] == [SISTER_UID]
    assert reg["unlinked_manager_uids"] == [MGR2_UID]


@pytest.mark.asyncio
async def test_r23_unlink_rich_menu_http_delete_call(monkeypatch):
    captured: List[tuple[str, str]] = []

    class _FakeResp:
        status_code = 200
        text = "{}"

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def delete(self, url, headers=None):
            captured.append((url, (headers or {}).get("Authorization", "")))
            return _FakeResp()

    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: _FakeClient())
    svc = rich_menu.LineRichMenuService(token="live-tok-123")
    svc.is_simulation = False
    ok = await svc.unlink_rich_menu_from_user(MGR2_UID)
    assert ok is True
    assert captured == [(f"https://api.line.me/v2/bot/user/{MGR2_UID}/richmenu", "Bearer live-tok-123")]


def test_r23_resolve_admin_uids_respects_explicit_allowed_json_and_revocation(tmp_path: Path):
    db_multi = _create_mock_trust_db(
        tmp_path / "multi.db",
        allowed_json=json.dumps([OWNER_UID, SISTER_UID, MGR2_UID]),
    )
    uids = rich_menu.resolve_admin_uids_for_rich_menu(trust_db_path=db_multi)
    assert uids["owner_uid"] == OWNER_UID
    assert uids["sister_uid"] == SISTER_UID
    assert uids["shop_manager_uids"] == [SISTER_UID, MGR2_UID]

    # When Owner revokes ALL managers (explicit [OWNER_UID] only), sister is NOT forcibly re-added!
    db_revoked = _create_mock_trust_db(
        tmp_path / "revoked.db",
        allowed_json=json.dumps([OWNER_UID]),
        sister_uid="",
    )
    uids_rev = rich_menu.resolve_admin_uids_for_rich_menu(trust_db_path=db_revoked)
    assert uids_rev["owner_uid"] == OWNER_UID
    assert uids_rev["sister_uid"] == ""
    assert uids_rev["shop_manager_uids"] == []


# ---------------------------------------------------------------------------
# 3. Webhook Multi-Manager Isolation
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_r23_webhook_isolates_all_shop_managers_and_links_shop_menu(monkeypatch):
    from app.api.v1.endpoints import webhook_line
    from app.services.line_service import line_service

    monkeypatch.setattr(
        webhook_line,
        "resolve_admin_uids_for_rich_menu",
        lambda: {
            "owner_uid": OWNER_UID,
            "sister_uid": SISTER_UID,
            "shop_manager_uids": [SISTER_UID, MGR2_UID],
        },
    )
    monkeypatch.setattr(
        webhook_line,
        "read_rich_menu_registry",
        lambda: {"sister_shop_id": "rm_shop_only_77"},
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
                    {"type": "follow", "source": {"type": "user", "userId": SISTER_UID}},
                    {"type": "message", "source": {"type": "user", "userId": MGR2_UID}, "message": {"type": "text", "text": "/status"}},
                    {"type": "postback", "source": {"type": "user", "userId": MGR2_UID}, "postback": {"data": "cmd=trade"}},
                ]
            },
            headers={"X-Line-Signature": "mock"},
        )
        assert resp.status_code == 200
        assert resp.json()["processed"] == 0

    assert persisted_users == []
    assert link_calls == [
        (SISTER_UID, "rm_shop_only_77"),
        (MGR2_UID, "rm_shop_only_77"),
        (MGR2_UID, "rm_shop_only_77"),
    ]
    proc_mock.assert_not_awaited()


# ---------------------------------------------------------------------------
# 4. MiniApp Governance API: 0-Quota Profile Sync/Caching, Multi-Manager Save & Revocation
# ---------------------------------------------------------------------------

def test_r23_read_group_member_profiles_0quota_fetch_and_sqlite_caching(tmp_path: Path, monkeypatch):
    t_db = _create_mock_trust_db(tmp_path / "profiles.db", with_line_profile_cols=True)
    trust_env = tmp_path / "trust.env"
    trust_env.write_text("LINE_OA_SHARED_CHANNEL_ACCESS_TOKEN=tok-shared-r23\n", encoding="utf-8")

    monkeypatch.setattr(miniapp_ep, "_TRUST_ENV_PATH", trust_env)
    miniapp_ep._LINE_PROFILE_MEM_CACHE.clear()

    profile_calls: List[str] = []

    def _mock_line_profile(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer tok-shared-r23"
        uid = request.url.path.rsplit("/", 1)[-1]
        profile_calls.append(uid)
        names = {
            OWNER_UID: ("Araya LINE", "https://profile.line-scdn.net/owner.jpg"),
            SISTER_UID: ("Anya LINE", "https://profile.line-scdn.net/sister.jpg"),
            MGR2_UID: ("Somchai LINE", "https://profile.line-scdn.net/mgr2.jpg"),
            MEMBER_UID: ("Suda LINE", "https://profile.line-scdn.net/member.jpg"),
        }
        dn, pic = names.get(uid, ("Unknown", ""))
        return httpx.Response(200, json={"userId": uid, "displayName": dn, "pictureUrl": pic})

    transport = httpx.MockTransport(_mock_line_profile)

    # First read: fetches all 4 ACTIVE members via 0-quota GET /v2/bot/profile/{uid} & caches into SQLite
    members = miniapp_ep._read_group_member_profiles(t_db, force_refresh=False, transport=transport)
    assert len(members) == 4  # INACTIVE excluded
    assert [m["investor_id"] for m in members] == ["ADMIN_OWNER", "INV_002", "INV_003", "INV_004"]
    assert members[0]["is_owner"] is True
    assert members[1]["is_primary_seller"] is True
    assert members[0]["line_display_name"] == "Araya LINE"
    assert members[0]["picture_url"] == "https://profile.line-scdn.net/owner.jpg"
    assert members[1]["line_display_name"] == "Anya LINE"
    assert len(profile_calls) == 4

    # Verify SQLite persistence
    conn = sqlite3.connect(str(t_db))
    conn.row_factory = sqlite3.Row
    row_sis = conn.execute("SELECT line_display_name, line_picture_url, line_profile_synced_at FROM investors WHERE investor_id = 'INV_002'").fetchone()
    conn.close()
    assert row_sis["line_display_name"] == "Anya LINE"
    assert row_sis["line_picture_url"] == "https://profile.line-scdn.net/sister.jpg"
    assert row_sis["line_profile_synced_at"]

    # Second read (after clearing mem cache): uses SQLite cache -> ZERO extra HTTP calls!
    miniapp_ep._LINE_PROFILE_MEM_CACHE.clear()
    profile_calls.clear()
    members_cached = miniapp_ep._read_group_member_profiles(t_db, force_refresh=False, transport=transport)
    assert profile_calls == []
    assert members_cached[1]["picture_url"] == "https://profile.line-scdn.net/sister.jpg"

    # Third read with force_refresh=True: re-fetches all 4
    miniapp_ep._read_group_member_profiles(t_db, force_refresh=True, transport=transport)
    assert len(profile_calls) == 4

    # Legacy DB without line_profile columns still works cleanly without OperationalError
    legacy_db = _create_mock_trust_db(tmp_path / "legacy_nocols.db", with_line_profile_cols=False)
    miniapp_ep._LINE_PROFILE_MEM_CACHE.clear()
    leg_members = miniapp_ep._read_group_member_profiles(legacy_db, force_refresh=False, transport=transport)
    assert len(leg_members) == 4
    assert leg_members[0]["line_display_name"] == "Araya LINE"


@pytest.mark.asyncio
async def test_r23_miniapp_governance_multi_manager_save_revocation_and_sync_endpoint(tmp_path: Path, monkeypatch):
    t_db = _create_mock_trust_db(tmp_path / "gov_r23.db", with_line_profile_cols=True)
    # Pre-seed cached LINE photos/names
    conn = sqlite3.connect(str(t_db))
    conn.execute(
        "UPDATE investors SET line_display_name = 'Anya Shop', line_picture_url = 'https://profile.line-scdn.net/anya.jpg', line_profile_synced_at = '2026-11-27T09:00:00+07:00' WHERE investor_id = 'INV_002'"
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(miniapp_ep, "_TRUST_DB_PATH", t_db)
    monkeypatch.setattr(miniapp_ep, "_allowed_user_ids", lambda: {OWNER_UID, SISTER_UID, MGR2_UID})
    miniapp_ep._LINE_PROFILE_MEM_CACHE.clear()
    admin_charter.reset_for_tests()

    async def fake_verify(token: str):
        if token == "tok_sis":
            return {"sub": SISTER_UID, "name": "Sister"}
        return {"sub": OWNER_UID, "name": "Owner"}

    monkeypatch.setattr(miniapp_ep, "verify_liff_id_token", fake_verify)
    monkeypatch.setattr(
        miniapp_ep,
        "_fetch_four_oa_quotas_async",
        AsyncMock(return_value={"accounts": [], "admin_pool": {"limit": 600, "used": 100, "remaining": 500}, "recommendation_th": "OK"}),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1) GET /governance returns OA-only charter_members / group_members (excludes unlinked Trust investors!)
        r_get = await client.get("/api/v1/miniapp/governance", headers={"Authorization": "Bearer tok_own"})
        assert r_get.status_code == 200
        d_get = r_get.json()
        assert d_get["oa_source"] == "a14s-admin"
        uids_returned = {m["line_uid"] for m in d_get["charter_members"]}
        assert OWNER_UID in uids_returned
        assert MEMBER_UID not in uids_returned
        assert INACTIVE_UID not in uids_returned

        # 2) Invalid UID in shop_allowed_admin_uids rejected with 400
        r_bad = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={"shop_allowed_admin_uids": ["not-a-valid-uid"]},
        )
        assert r_bad.status_code == 400

        # 3) Save multiple managers (even if caller omits Owner, backend guarantees Owner at index 0!)
        r_multi = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={"shop_allowed_admin_uids": [SISTER_UID, MGR2_UID]},
        )
        assert r_multi.status_code == 200
        gov_m = r_multi.json()["governance"]
        assert gov_m["shop_allowed_admin_uids"] == [OWNER_UID, SISTER_UID, MGR2_UID]
        assert gov_m["shop_manager_uids"] == [SISTER_UID, MGR2_UID]
        assert gov_m["shop_sister_admin_uid"] == SISTER_UID

        # 4) Uncheck Sister (leave only MGR2) -> Sister revoked, NOT forcibly re-added on reload!
        r_rev1 = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={"shop_allowed_admin_uids": [MGR2_UID]},
        )
        assert r_rev1.status_code == 200
        gov_r1 = r_rev1.json()["governance"]
        assert gov_r1["shop_allowed_admin_uids"] == [OWNER_UID, MGR2_UID]
        assert gov_r1["shop_manager_uids"] == [MGR2_UID]
        assert gov_r1["shop_sister_admin_uid"] == MGR2_UID

        r_reload1 = await client.get("/api/v1/miniapp/governance", headers={"Authorization": "Bearer tok_own"})
        assert r_reload1.json()["governance"]["shop_manager_uids"] == [MGR2_UID]
        sis_after1 = next(m for m in r_reload1.json()["group_members"] if m["line_uid"] == SISTER_UID)
        assert sis_after1["has_shop_access"] is False

        # 5) Uncheck ALL managers (Owner-only) -> shop_manager_uids == [] & persists on reload!
        r_rev_all = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={"shop_allowed_admin_uids": []},
        )
        assert r_rev_all.status_code == 200
        assert r_rev_all.json()["governance"]["shop_allowed_admin_uids"] == [OWNER_UID]
        assert r_rev_all.json()["governance"]["shop_manager_uids"] == []
        assert r_rev_all.json()["governance"]["shop_sister_admin_uid"] == ""

        # 6) Re-add [SISTER_UID, MGR2_UID] and verify POST /governance/sync-rich-menus passes shop_manager_uids + layout="4tab"
        await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={"shop_allowed_admin_uids": [SISTER_UID, MGR2_UID]},
        )
        sync_kwargs: Dict[str, Any] = {}

        async def fake_sync(**kwargs):
            sync_kwargs.update(kwargs)
            return {"refreshed": True, "layout": kwargs.get("layout"), "linked_manager_uids": kwargs.get("shop_manager_uids")}

        monkeypatch.setattr(rich_menu, "sync_per_user_admin_rich_menus", fake_sync)
        r_sync_sis = await client.post("/api/v1/miniapp/governance/sync-rich-menus", headers={"Authorization": "Bearer tok_sis"})
        assert r_sync_sis.status_code == 403

        r_sync = await client.post("/api/v1/miniapp/governance/sync-rich-menus", headers={"Authorization": "Bearer tok_own"})
        assert r_sync.status_code == 200
        assert r_sync.json()["ok"] is True
        assert sync_kwargs["layout"] == "4tab"
        assert sync_kwargs["shop_manager_uids"] == [SISTER_UID, MGR2_UID]


# ---------------------------------------------------------------------------
# 5. Frontend Contract Checks (index.html, app.css, app.js, views/governance.js)
# ---------------------------------------------------------------------------

def test_r23_frontend_governance_shell_cards_4_5_6_7_and_palette_contract():
    index_html = (STATIC_ROOT / "index.html").read_text(encoding="utf-8")
    i18n_js = (STATIC_ROOT / "js" / "i18n.js").read_text(encoding="utf-8")
    app_css = (STATIC_ROOT / "css" / "app.css").read_text(encoding="utf-8")
    app_js = (STATIC_ROOT / "js" / "app.js").read_text(encoding="utf-8")
    gov_js = (STATIC_ROOT / "js" / "views" / "governance.js").read_text(encoding="utf-8")

    # Rebrand check: RichMeWell Admin in UI chrome & zero visible a14s strings
    assert "<title>RichMeWell Admin MiniApp</title>" in index_html
    assert "a14s" not in index_html.lower()
    assert "a14s" not in i18n_js.lower()
    assert "a14s" not in app_js.lower()
    for legacy_brand in ("a14s-trust", "a14s-admin", "a14s-shop"):
        assert legacy_brand not in gov_js.lower()

    # Card #4: #top-gov-btn removed from trading header; standalone .is-governance-shell hides trading chrome & .bottom-nav
    assert 'id="top-gov-btn"' not in index_html
    assert "top-gov-btn" not in app_js
    assert 'shell.classList.toggle("is-governance-shell", isGov)' in app_js
    for hidden_sel in (
        ".app-shell.is-governance-shell #mode-badge",
        ".app-shell.is-governance-shell #top-kss-pill",
        ".app-shell.is-governance-shell #top-lib-pill",
        ".app-shell.is-governance-shell #top-quota-pill",
        ".app-shell.is-governance-shell #top-inbox-btn",
        ".app-shell.is-governance-shell .bottom-nav",
    ):
        assert hidden_sel in app_css, f"Missing governance shell hide rule: {hidden_sel}"

    # Card #5: Responsive 4-OA KPI grid (2x2 mobile, 4-col desktop via container query)
    assert ".gov-quota-kpi-grid" in app_css
    assert "repeat(2, minmax(0, 1fr))" in app_css
    assert "repeat(4, minmax(0, 1fr))" in app_css
    assert 'class="gov-quota-kpi-grid"' in gov_js

    # Charter v2 (3-Tab Redesign): Store Name + Platform Fee in Business tab; Access Charter governs roles (no legacy shop_notify_uid or raw UID inputs)
    assert "a14s-shop" not in gov_js.lower()
    assert 'id="m-gov-store-name"' in gov_js
    assert 'data-gov-biz="team"' in gov_js
    assert 'data-gov-biz="comms"' in gov_js
    assert 'data-gov-biz="business"' in gov_js
    assert 'name="shop_manager_uid"' not in gov_js
    assert 'name="shop_notify_uid"' not in gov_js
    assert 'id="gov-sister-uid"' not in gov_js
    assert 'id="gov-owner-uid"' not in gov_js
    assert 'id="m-gov-staff-uid"' not in gov_js

    # Card #7: Audit Log card removed from governance.js
    assert "audit_logs" not in gov_js
    assert "ประวัติการเปลี่ยนแปลงสิทธิ์" not in gov_js
    assert "Audit Log" not in gov_js

    # Strict Warm Ivory / Forest palette purity: ZERO forbidden dark hexes across all 4 files
    for fname, content in (
        ("index.html", index_html),
        ("app.css", app_css),
        ("app.js", app_js),
        ("views/governance.js", gov_js),
    ):
        low = content.lower()
        for bad_hex in FORBIDDEN_DARK_HEXES:
            assert bad_hex not in low, f"Forbidden dark hex {bad_hex} found in {fname}"
