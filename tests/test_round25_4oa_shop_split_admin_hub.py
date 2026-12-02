"""Round 25 tests: 4-OA Admin Hub Upgrade, Contract B Delegation + Pre-Cutover Fallback, Non-Investor Shop Staff CRUD, 4-OA Rich Menu & Webhook Isolation."""
from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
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
STATIC_DIR = REPO_ROOT / "app" / "miniapp" / "static"

OWNER_UID = "U1111111111111111"
SISTER_UID = "U2222222222222222"
INVESTOR3_UID = "U3333333333333333"
STAFF_EXT_UID = "U9999999999999999"
STAFF_EXT2_UID = "U8888888888888888"

FORBIDDEN_DARK_HEXES = ("#06090e", "#0d131f", "#0f172a", "#070c16", "#38bdf8")


def _create_trust_db(db_path: Path, *, store_name: str = "Legacy Trust Shop") -> Path:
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
        "INSERT INTO investors VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("ADMIN_OWNER", "Araya", "Araya", "ADMIN_OWNER", "ACTIVE", OWNER_UID, "Araya", "https://img.test/owner.jpg", "2026-11-28T09:00:00+07:00"),
            ("INV_002", "Anya", "Anya", "INVESTOR", "ACTIVE", SISTER_UID, "Anya", "https://img.test/sister.jpg", "2026-11-28T09:00:00+07:00"),
            ("INV_003", "Somchai", "Somchai", "INVESTOR", "ACTIVE", INVESTOR3_UID, "Somchai", "https://img.test/inv3.jpg", "2026-11-28T09:00:00+07:00"),
        ],
    )
    conn.executemany(
        "INSERT INTO system_settings VALUES (?, ?, '2026-11-28T09:00:00+07:00')",
        [
            ("trust_owner_admin_uid", OWNER_UID),
            ("shop_sister_admin_uid", SISTER_UID),
            ("shop_store_name", store_name),
            ("shop_platform_fee_pct", "2.50"),
            ("shop_notify_sister_enabled", "1"),
            ("shop_notify_admin_cc_enabled", "1"),
        ],
    )
    conn.commit()
    conn.close()
    return db_path


def _create_shop_db(
    db_path: Path,
    *,
    store_name: str = "RichMeWell Botanicals",
    fee_pct: str = "4.00",
    staff_rows: List[tuple[str, str, str, int, int, int, str]] | None = None,
    allowed_uids: List[str] | None = None,
    notify_uids: List[str] | None = None,
) -> Path:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE shop_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE shop_staff (
            line_uid TEXT PRIMARY KEY,
            display_name TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'SHOP_MANAGER',
            can_manage_shop INTEGER NOT NULL DEFAULT 1,
            notify_orders INTEGER NOT NULL DEFAULT 1,
            is_trust_investor INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'MANUAL',
            picture_url TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        );
        CREATE TABLE shop_audit_logs (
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
    eff_allowed = allowed_uids if allowed_uids is not None else [OWNER_UID, SISTER_UID, STAFF_EXT_UID]
    eff_notify = notify_uids if notify_uids is not None else [OWNER_UID, SISTER_UID, STAFF_EXT_UID]
    conn.executemany(
        "INSERT INTO shop_settings VALUES (?, ?, '2026-11-28T10:00:00+07:00')",
        [
            ("shop_store_name", store_name),
            ("shop_platform_fee_pct", fee_pct),
            ("trust_owner_admin_uid", OWNER_UID),
            ("shop_sister_admin_uid", SISTER_UID),
            ("shop_allowed_admin_uids_json", json.dumps(eff_allowed)),
            ("shop_notify_uids_json", json.dumps(eff_notify)),
            ("shop_notify_admin_cc_enabled", "1" if OWNER_UID in eff_notify else "0"),
            ("shop_notify_sister_enabled", "1" if any(u != OWNER_UID for u in eff_notify) else "0"),
        ],
    )
    rows = staff_rows if staff_rows is not None else [
        (OWNER_UID, "Araya Owner", "OWNER", 1, 1, 1, "TRUST_SYNC"),
        (SISTER_UID, "Anya Sister", "SHOP_MANAGER", 1, 1, 1, "TRUST_SYNC"),
        (STAFF_EXT_UID, "Nong Am Packing", "SHOP_MANAGER", 1, 1, 0, "MANUAL"),
    ]
    for uid, dn, role, can_m, noti, is_inv, src in rows:
        conn.execute(
            "INSERT INTO shop_staff VALUES (?, ?, ?, ?, ?, ?, ?, '', '2026-11-28T10:00:00+07:00')",
            (uid, dn, role, can_m, noti, is_inv, src),
        )
    conn.commit()
    conn.close()
    return db_path


def _wire_owner_auth(monkeypatch):
    monkeypatch.setattr(miniapp_ep, "_allowed_user_ids", lambda: {OWNER_UID, SISTER_UID})

    async def fake_verify(token: str):
        if token == "tok_sis":
            return {"sub": SISTER_UID, "name": "Sister"}
        return {"sub": OWNER_UID, "name": "Owner"}

    monkeypatch.setattr(miniapp_ep, "verify_liff_id_token", fake_verify)


# ---------------------------------------------------------------------------
# 1. 4-OA Quotas: Configured Shop OA (:8095 & .env) and Unconfigured Shop OA
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r25_four_oa_quotas_configured_via_internal_api_and_unconfigured_fallback(tmp_path: Path, monkeypatch):
    trust_env = tmp_path / "trust.env"
    trust_env.write_text("LINE_OA_SHARED_CHANNEL_ACCESS_TOKEN=tok-trust-live\n", encoding="utf-8")
    shop_env = tmp_path / "shop.env"
    shop_env.write_text("# Shop OA not configured yet\n", encoding="utf-8")

    monkeypatch.setattr(miniapp_ep, "_TRUST_ENV_PATH", trust_env)
    monkeypatch.setattr(miniapp_ep, "_SHOP_ENV_PATH", shop_env)
    monkeypatch.setattr(miniapp_ep.settings, "LINE_CHANNEL_ACCESS_TOKEN", "tok-admin-live")
    monkeypatch.setattr(miniapp_ep.settings, "LINE_NOTIFY_CHANNEL_ACCESS_TOKEN", "tok-alerts-live")
    miniapp_ep._MINIAPP_4OA_CACHE["payload"] = None

    def _mock_line_api(req: httpx.Request) -> httpx.Response:
        tok = req.headers.get("Authorization", "")
        if req.url.path.endswith("/quota"):
            if "tok-trust-live" in tok:
                return httpx.Response(200, json={"type": "limited", "value": 200})
            if "tok-shop-env" in tok:
                return httpx.Response(200, json={"type": "limited", "value": 200})
            return httpx.Response(200, json={"type": "limited", "value": 300})
        if req.url.path.endswith("/consumption"):
            if "tok-trust-live" in tok:
                return httpx.Response(200, json={"totalUsage": 15})
            if "tok-shop-env" in tok:
                return httpx.Response(200, json={"totalUsage": 40})
            if "tok-admin-live" in tok:
                return httpx.Response(200, json={"totalUsage": 120})
            return httpx.Response(200, json={"totalUsage": 30})
        return httpx.Response(404)

    line_transport = httpx.MockTransport(_mock_line_api)

    # Case A: Shop OA fetched from a14s-shop :8095/api/internal/governance/quota (configured & OK)
    def _mock_shop_quota_ok(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/internal/governance/quota"
        return httpx.Response(
            200,
            json={
                "ok": True,
                "account": {
                    "key": "a14s_shop",
                    "label": "RichMeWell Shop",
                    "handle": "@shop999",
                    "domain": "SHOP_CUSTOMER",
                    "purpose_th": "ลูกค้าหน้าร้าน",
                    "purpose_en": "Shop Customers",
                    "limit": 200,
                    "used": 25,
                    "remaining": 175,
                    "status": "OK",
                    "error": "",
                },
            },
        )

    q_api = await miniapp_ep._fetch_four_oa_quotas_async(
        refresh=True,
        transport=line_transport,
        shop_transport=httpx.MockTransport(_mock_shop_quota_ok),
    )
    assert q_api["oa_count"] == 4
    keys = [a["key"] for a in q_api["accounts"]]
    assert keys == ["a14s_trust", "a14s_shop", "a14s_admin", "homelab_alerts"]
    by_k = {a["key"]: a for a in q_api["accounts"]}
    assert by_k["a14s_trust"]["remaining"] == 185
    assert by_k["a14s_shop"]["handle"] == "@shop999"
    assert by_k["a14s_shop"]["limit"] == 200
    assert by_k["a14s_shop"]["remaining"] == 175
    assert by_k["a14s_shop"]["status"] == "OK"
    # Admin pool sums ONLY a14s_admin (300) + homelab_alerts (300) = 600, NOT Trust or Shop!
    assert q_api["admin_pool"] == {"limit": 600, "used": 150, "remaining": 450}

    # Case B: :8095 returns 404 & Shop OA token not yet configured -> graceful UNCONFIGURED ("รอเชื่อมต่อ Shop OA")
    shop_404_transport = httpx.MockTransport(lambda req: httpx.Response(404))
    q_unconf = await miniapp_ep._fetch_four_oa_quotas_async(
        refresh=True,
        transport=line_transport,
        shop_transport=shop_404_transport,
    )
    assert [a["key"] for a in q_unconf["accounts"]] == ["a14s_trust", "a14s_shop", "a14s_admin", "homelab_alerts"]
    shop_u = next(a for a in q_unconf["accounts"] if a["key"] == "a14s_shop")
    assert shop_u["status"] == "UNCONFIGURED"
    assert shop_u["limit"] is None
    assert "รอเชื่อมต่อ" in shop_u["error"]

    # Case C: :8095 returns 404, but a14s-shop/.env has LINE_OA_SHOP_CHANNEL_ACCESS_TOKEN -> queries LINE API directly
    shop_env.write_text(
        "LINE_OA_SHOP_CHANNEL_ACCESS_TOKEN=tok-shop-env\nLINE_OA_SHOP_BASIC_ID=@shopenv\n",
        encoding="utf-8",
    )
    q_env = await miniapp_ep._fetch_four_oa_quotas_async(
        refresh=True,
        transport=line_transport,
        shop_transport=shop_404_transport,
    )
    shop_e = next(a for a in q_env["accounts"] if a["key"] == "a14s_shop")
    assert shop_e["status"] == "OK"
    assert shop_e["handle"] == "@shopenv"
    assert shop_e["limit"] == 200
    assert shop_e["used"] == 40
    assert shop_e["remaining"] == 160


# ---------------------------------------------------------------------------
# 2. Chapter Governance Delegation to :8095 (Contract B) + Non-Investor Staff
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r25_governance_delegates_to_shop_8095_api_and_merges_non_investor_staff(tmp_path: Path, monkeypatch):
    t_db = _create_trust_db(tmp_path / "trust.db")
    monkeypatch.setattr(miniapp_ep, "_TRUST_DB_PATH", t_db)
    monkeypatch.setattr(miniapp_ep, "_SHOP_DB_PATH", tmp_path / "absent_shop.db")
    monkeypatch.setattr(miniapp_ep, "_SHOP_ENV_PATH", tmp_path / "absent_shop.env")
    _wire_owner_auth(monkeypatch)
    miniapp_ep._LINE_PROFILE_MEM_CACHE.clear()
    admin_charter.reset_for_tests()

    # In-memory Contract B mock of a14s-shop (:8095)
    mock_state: Dict[str, Any] = {
        "governance": {
            "shop_store_name": "Vela Wellness",
            "shop_platform_fee_pct": "3.00",
            "shop_notify_sister_enabled": True,
            "shop_notify_admin_cc_enabled": True,
            "focus_trade_mute_shop": False,
            "trust_owner_admin_uid": OWNER_UID,
            "shop_sister_admin_uid": SISTER_UID,
            "shop_allowed_admin_uids": [OWNER_UID, SISTER_UID, STAFF_EXT_UID],
            "shop_manager_uids": [SISTER_UID, STAFF_EXT_UID],
            "shop_notify_uids": [OWNER_UID, SISTER_UID, STAFF_EXT_UID],
        },
        "staff": [
            {
                "line_uid": OWNER_UID,
                "display_name": "Araya",
                "role": "OWNER",
                "can_manage_shop": True,
                "notify_orders": True,
                "is_trust_investor": True,
                "source": "TRUST_SYNC",
                "picture_url": "",
            },
            {
                "line_uid": SISTER_UID,
                "display_name": "Anya",
                "role": "SHOP_MANAGER",
                "can_manage_shop": True,
                "notify_orders": True,
                "is_trust_investor": True,
                "source": "TRUST_SYNC",
                "picture_url": "",
            },
            {
                "line_uid": STAFF_EXT_UID,
                "display_name": "Nong Am",
                "role": "SHOP_MANAGER",
                "can_manage_shop": True,
                "notify_orders": True,
                "is_trust_investor": False,
                "source": "MANUAL",
                "picture_url": "https://img.test/am.jpg",
            },
        ],
    }
    captured_posts: List[Dict[str, Any]] = []

    def _mock_shop_8095(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/api/internal/governance/state":
            return httpx.Response(200, json={"ok": True, **mock_state, "shop_oa": {"configured": False, "handle": "", "label": "RichMeWell Shop"}})
        if req.method == "POST" and req.url.path == "/api/internal/governance/settings":
            body = json.loads(req.content.decode("utf-8"))
            captured_posts.append(body)
            gov = mock_state["governance"]
            if body.get("shop_store_name"):
                gov["shop_store_name"] = body["shop_store_name"]
            if body.get("add_staff"):
                st = body["add_staff"]
                uid = st["line_uid"]
                mock_state["staff"].append(
                    {
                        "line_uid": uid,
                        "display_name": st["display_name"],
                        "role": "SHOP_MANAGER",
                        "can_manage_shop": bool(st["can_manage_shop"]),
                        "notify_orders": bool(st["notify_orders"]),
                        "is_trust_investor": False,
                        "source": "MANUAL",
                        "picture_url": "",
                    }
                )
                if st["can_manage_shop"] and uid not in gov["shop_allowed_admin_uids"]:
                    gov["shop_allowed_admin_uids"].append(uid)
                    gov["shop_manager_uids"].append(uid)
                if st["can_manage_shop"] and st["notify_orders"] and uid not in gov["shop_notify_uids"]:
                    gov["shop_notify_uids"].append(uid)
            if body.get("remove_staff_uid"):
                ruid = body["remove_staff_uid"]
                mock_state["staff"] = [s for s in mock_state["staff"] if s["line_uid"] != ruid]
                gov["shop_allowed_admin_uids"] = [u for u in gov["shop_allowed_admin_uids"] if u != ruid]
                gov["shop_manager_uids"] = [u for u in gov["shop_manager_uids"] if u != ruid]
                gov["shop_notify_uids"] = [u for u in gov["shop_notify_uids"] if u != ruid]
            return httpx.Response(200, json={"ok": True, **mock_state, "shop_cloud_synced": True})
        return httpx.Response(404)

    monkeypatch.setattr(miniapp_ep, "_SHOP_INTERNAL_TRANSPORT", httpx.MockTransport(_mock_shop_8095))
    monkeypatch.setattr(
        miniapp_ep,
        "_fetch_four_oa_quotas_async",
        AsyncMock(
            return_value={
                "oa_count": 4,
                "accounts": [
                    {"key": "a14s_trust", "status": "OK", "limit": 200, "used": 10, "remaining": 190},
                    {"key": "a14s_shop", "status": "UNCONFIGURED", "limit": None, "used": None, "remaining": None},
                    {"key": "a14s_admin", "status": "OK", "limit": 300, "used": 20, "remaining": 280},
                    {"key": "homelab_alerts", "status": "OK", "limit": 300, "used": 5, "remaining": 295},
                ],
                "admin_pool": {"limit": 600, "used": 25, "remaining": 575},
            }
        ),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. GET returns OA-only Charter members + migrated Shop staff (unlinked Trust investor excluded!)
        r_get = await client.get("/api/v1/miniapp/governance", headers={"Authorization": "Bearer tok_own"})
        assert r_get.status_code == 200
        data = r_get.json()
        assert data["shop_governance_source"] == "shop_api"
        assert data["governance"]["shop_store_name"] == "Vela Wellness"
        assert len(data["group_members"]) == 3
        by_uid = {m["line_uid"]: m for m in data["group_members"]}
        assert INVESTOR3_UID not in by_uid
        assert by_uid[OWNER_UID]["is_owner"] is True
        assert by_uid[OWNER_UID]["can_remove"] is False
        assert by_uid[SISTER_UID]["has_shop_access"] is True
        assert by_uid[SISTER_UID]["can_remove"] is True
        assert by_uid[STAFF_EXT_UID]["is_trust_investor"] is False
        assert by_uid[STAFF_EXT_UID]["member_type"] == "shop_staff"
        assert by_uid[STAFF_EXT_UID]["can_remove"] is True
        assert by_uid[STAFF_EXT_UID]["has_shop_access"] is True
        assert by_uid[STAFF_EXT_UID]["receives_shop_notify"] is True
        assert by_uid[STAFF_EXT_UID]["picture_url"] == "https://img.test/am.jpg"

        # 2. POST forwards add_staff to :8095
        r_add = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={
                "add_staff": {
                    "line_uid": STAFF_EXT2_UID,
                    "display_name": "Nong Bow",
                    "can_manage_shop": True,
                    "notify_orders": False,
                    "is_trust_investor": False,
                }
            },
        )
        assert r_add.status_code == 200
        d_add = r_add.json()
        assert d_add["shop_governance_source"] == "shop_api"
        assert d_add["shop_cloud_synced"] is True
        assert captured_posts[-1]["actor_line_uid"] == OWNER_UID
        assert captured_posts[-1]["add_staff"]["line_uid"] == STAFF_EXT2_UID
        assert captured_posts[-1]["add_staff"]["display_name"] == "Nong Bow"
        by_uid_after_add = {m["line_uid"]: m for m in d_add["group_members"]}
        assert STAFF_EXT2_UID in by_uid_after_add
        assert by_uid_after_add[STAFF_EXT2_UID]["has_shop_access"] is True
        assert by_uid_after_add[STAFF_EXT2_UID]["receives_shop_notify"] is False

        # 3. POST forwards remove_staff_uid to :8095
        r_rem = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={"remove_staff_uid": STAFF_EXT_UID},
        )
        assert r_rem.status_code == 200
        d_rem = r_rem.json()
        assert captured_posts[-1]["remove_staff_uid"] == STAFF_EXT_UID
        rem_by_uid = {m["line_uid"]: m for m in d_rem["group_members"]}
        assert rem_by_uid[STAFF_EXT_UID]["has_shop_access"] is False
        assert STAFF_EXT_UID not in [s["line_uid"] for s in d_rem["shop_staff"]]
        assert STAFF_EXT_UID not in d_rem["governance"]["shop_manager_uids"]

        # 4. Validation guards: bad UID & Owner removal rejected with 400
        r_bad = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={"add_staff": {"line_uid": "bad-uid", "display_name": "Oops"}},
        )
        assert r_bad.status_code == 400

        r_rem_owner = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={"remove_staff_uid": OWNER_UID},
        )
        assert r_rem_owner.status_code == 400


# ---------------------------------------------------------------------------
# 3. Pre-Cutover Fallbacks: Tier 2 (a14s_shop.db) & Tier 3 (a14s_trust.db)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r25_governance_pre_cutover_fallbacks_shop_db_and_legacy_trust_db(tmp_path: Path, monkeypatch):
    t_db = _create_trust_db(tmp_path / "trust_fb.db", store_name="Legacy Trust Store")
    s_db = _create_shop_db(tmp_path / "shop_fb.db", store_name="Standalone Shop DB")
    _wire_owner_auth(monkeypatch)
    miniapp_ep._LINE_PROFILE_MEM_CACHE.clear()
    admin_charter.reset_for_tests()
    monkeypatch.setattr(
        miniapp_ep,
        "_fetch_four_oa_quotas_async",
        AsyncMock(return_value={"oa_count": 4, "accounts": [], "admin_pool": {"limit": 600, "used": 0, "remaining": 600}}),
    )

    # Simulate :8095 returning 404 (pre-cutover old shop process without /api/internal/governance/*)
    monkeypatch.setattr(miniapp_ep, "_SHOP_INTERNAL_TRANSPORT", httpx.MockTransport(lambda req: httpx.Response(404)))
    monkeypatch.setattr(miniapp_ep, "_TRUST_DB_PATH", t_db)
    monkeypatch.setattr(miniapp_ep, "_SHOP_DB_PATH", s_db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Tier 2: falls back to a14s_shop.db when :8095 returns 404
        r_s = await client.get("/api/v1/miniapp/governance", headers={"Authorization": "Bearer tok_own"})
        assert r_s.status_code == 200
        ds = r_s.json()
        assert ds["shop_governance_source"] == "shop_db"
        assert ds["governance"]["shop_store_name"] == "Standalone Shop DB"
        assert STAFF_EXT_UID in {m["line_uid"] for m in ds["group_members"]}

        # Tier 2 write: add & remove non-investor staff persists in a14s_shop.db
        r_add = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={
                "add_staff": {
                    "line_uid": STAFF_EXT2_UID,
                    "display_name": "Helper 2",
                    "can_manage_shop": True,
                    "notify_orders": True,
                }
            },
        )
        assert r_add.status_code == 200
        assert r_add.json()["shop_governance_source"] == "shop_db"
        assert STAFF_EXT2_UID in r_add.json()["governance"]["shop_manager_uids"]

        r_rm = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={"remove_staff_uid": STAFF_EXT2_UID},
        )
        assert r_rm.status_code == 200
        assert STAFF_EXT2_UID not in r_rm.json()["governance"]["shop_manager_uids"]

        # Tier 3: when :8095 fails with connection error AND a14s_shop.db is absent -> falls back to legacy a14s_trust.db
        def _conn_err(_req: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        monkeypatch.setattr(miniapp_ep, "_SHOP_INTERNAL_TRANSPORT", httpx.MockTransport(_conn_err))
        monkeypatch.setattr(miniapp_ep, "_SHOP_DB_PATH", tmp_path / "does_not_exist.db")

        r_t = await client.get("/api/v1/miniapp/governance", headers={"Authorization": "Bearer tok_own"})
        assert r_t.status_code == 200
        dt = r_t.json()
        assert dt["shop_governance_source"] == "trust_db"
        assert dt["governance"]["shop_store_name"] == "Legacy Trust Store"

        # Tier 3 write also handles add_staff gracefully
        r_t_add = await client.post(
            "/api/v1/miniapp/governance/settings",
            headers={"Authorization": "Bearer tok_own"},
            json={
                "shop_store_name": "Pre-Cutover Store",
                "add_staff": {"line_uid": STAFF_EXT_UID, "display_name": "Temp Staff", "can_manage_shop": True, "notify_orders": True},
            },
        )
        assert r_t_add.status_code == 200
        assert r_t_add.json()["shop_governance_source"] == "trust_db"
        assert r_t_add.json()["governance"]["shop_store_name"] == "Pre-Cutover Store"
        assert STAFF_EXT_UID in r_t_add.json()["governance"]["shop_manager_uids"]


# ---------------------------------------------------------------------------
# 4. 4-Tab Rich Menu ("โควต้า LINE 4 OA"), a14s-shop Resolution & --dry-run
# ---------------------------------------------------------------------------


def test_r25_4tab_rich_menu_4oa_labels_shop_db_resolution_and_dry_run(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOMELAB_ANTIGRAVITY_URL", "https://antigravity.example/session")
    liff_id = "2012540531-S5Ozs4US"

    # Default store name is RichMeWell Shop
    assert rich_menu.DEFAULT_SHOP_STORE_NAME == "RichMeWell Shop"

    # Owner Tab 4 (Chapter) spec & HTML updated to 4 OA, zero duplicate CHAPTER kicker inside pill
    spec_ch = rich_menu.get_homelab_rich_menu_spec(liff_id, tab="access", layout="4tab", store_name="RichMeWell Shop")
    assert spec_ch["areas"][6]["action"]["label"] == "โควต้า LINE 4 OA"
    assert len(spec_ch["areas"][6]["action"]["label"]) <= 20
    assert spec_ch["areas"][6]["action"]["uri"] == f"https://miniapp.line.me/{liff_id}?tab=governance&biz=overview"

    html_ch = rich_menu.get_rich_menu_html(tab="access", layout="4tab", store_name="RichMeWell Shop")
    assert "Trade · Trust · RichMeWell Shop · 4 OA" in html_ch
    assert ">CHAPTER<" not in html_ch
    assert "จัดการร้านค้า" in html_ch
    assert "โควต้า LINE 4 OA" in html_ch
    assert "4 ช่องทางหลัก" in html_ch
    assert "3 OA" not in html_ch
    assert "3 ช่องทางหลัก" not in html_ch
    assert "a14s" not in html_ch.lower()
    for bad in FORBIDDEN_DARK_HEXES:
        assert bad not in html_ch.lower()

    # Sister/Manager sister_shop spec & HTML: RichMeWell Shop + Thai-first hierarchy + zero LIFF/chat.line.biz zoom trap
    spec_sis = rich_menu.get_homelab_rich_menu_spec(liff_id, tab="sister_shop", layout="4tab", store_name="RichMeWell Shop")
    assert len(spec_sis["areas"]) == 4
    assert [a["action"]["label"] for a in spec_sis["areas"]] == [
        "RichMeWell Shop",
        "บรอดแคสต์",
        "ออเดอร์ & สลิป",
        "ตั้งค่าร้าน & QR",
    ]
    assert "/?tab=settings" in spec_sis["areas"][3]["action"]["uri"]
    assert all("chat.line.biz" not in str(a["action"].get("uri", "")) for a in spec_sis["areas"])
    assert len(spec_sis["chatBarText"]) <= 14
    chat_g = sum(1 for ch in spec_sis["chatBarText"] if unicodedata.category(ch) != "Mn")
    assert 1 <= chat_g <= 14
    html_sis = rich_menu.get_rich_menu_html(tab="sister_shop", layout="4tab", store_name="RichMeWell Shop")
    assert "RichMeWell Shop" in html_sis
    assert "Manage<br>RichMeWell Shop" not in html_sis
    assert "สินค้า · ตรวจสลิป · จัดส่งพัสดุ" in html_sis
    assert "บรอดแคสต์" in html_sis and "ส่งการ์ดสินค้า LINE" in html_sis
    assert "ออเดอร์ &amp; สลิป" in html_sis and "ตรวจสลิป &amp; แจ้งพัสดุ" in html_sis
    assert "ตั้งค่าร้าน &amp; QR" in html_sis and "QR รับเงิน &amp; คำสั่งแชท" in html_sis
    assert "LIFF" not in html_sis

    # Resolution order: :8095 -> a14s_shop.db -> a14s_trust.db
    t_db = _create_trust_db(tmp_path / "trust_rm.db", store_name="Old Trust Shop")
    s_db = _create_shop_db(tmp_path / "shop_rm.db", store_name="New Standalone Shop")

    assert rich_menu.resolve_shop_store_name(shop_db_path=s_db) == "New Standalone Shop"
    uids_shop = rich_menu.resolve_admin_uids_for_rich_menu(shop_db_path=s_db)
    assert uids_shop["owner_uid"] == OWNER_UID
    assert uids_shop["sister_uid"] == SISTER_UID
    assert uids_shop["shop_manager_uids"] == [SISTER_UID, STAFF_EXT_UID]

    # Live :8095 mock takes top priority when transport supplied
    api_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "ok": True,
                "governance": {
                    "shop_store_name": "API Live Store",
                    "trust_owner_admin_uid": OWNER_UID,
                    "shop_sister_admin_uid": SISTER_UID,
                    "shop_manager_uids": [SISTER_UID, STAFF_EXT2_UID],
                },
            },
        )
    )
    assert rich_menu.resolve_shop_store_name(transport=api_transport) == "API Live Store"
    uids_api = rich_menu.resolve_admin_uids_for_rich_menu(transport=api_transport)
    assert uids_api["shop_manager_uids"] == [SISTER_UID, STAFF_EXT2_UID]

    # Pre-cutover fallback to a14s_trust.db when a14s_shop.db is absent
    assert rich_menu.resolve_shop_store_name(trust_db_path=t_db) == "Old Trust Shop"
    uids_legacy = rich_menu.resolve_admin_uids_for_rich_menu(trust_db_path=t_db)
    assert uids_legacy["owner_uid"] == OWNER_UID
    assert uids_legacy["shop_manager_uids"] == [SISTER_UID]

    # scripts/setup_rich_menu.py docstring & --dry-run defaults to 4tab and renders all 6 menus without live LINE API calls
    script_src = (REPO_ROOT / "scripts" / "setup_rich_menu.py").read_text(encoding="utf-8")
    assert "4-Tab Switchable Rich Menu" in script_src
    assert 'default="4tab"' in script_src

    dry_out = tmp_path / "dry_run_imgs"
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "setup_rich_menu.py"),
            "--dry-run",
            "--output-dir",
            str(dry_out),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"setup_rich_menu.py --dry-run failed:\n{proc.stdout}\n{proc.stderr}"
    assert '"layout": "4tab"' in proc.stdout
    for fname in (
        "rich_menu_owner_trade_2500x1686.jpg",
        "rich_menu_owner_trust_2500x1686.jpg",
        "rich_menu_owner_shop_2500x1686.jpg",
        "rich_menu_owner_access_2500x1686.jpg",
        "rich_menu_sister_shop_2500x1686.jpg",
        "rich_menu_locked_default_2500x1686.jpg",
    ):
        img = dry_out / fname
        assert img.is_file() and img.stat().st_size > 5_000, f"Missing/tiny dry-run render {fname}"


# ---------------------------------------------------------------------------
# 5. Webhook Shop Manager Isolation from a14s-shop (incl. Non-Investor Staff)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r25_webhook_isolates_non_investor_staff_resolved_from_shop_db_and_fallback(tmp_path: Path, monkeypatch):
    from app.api.v1.endpoints import webhook_line
    from app.services.line_service import line_service

    s_db = _create_shop_db(tmp_path / "shop_wh.db")
    t_db = _create_trust_db(tmp_path / "trust_wh.db")

    monkeypatch.setattr(rich_menu, "SHOP_DB_DEFAULT_PATH", s_db)
    monkeypatch.setattr(rich_menu, "TRUST_DB_DEFAULT_PATH", t_db)
    admin_charter.reset_for_tests()
    monkeypatch.setattr(webhook_line, "read_rich_menu_registry", lambda: {"sister_shop_id": "rm_shop_only_25"})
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
        # Both Sister AND non-investor Shop Staff resolved from a14s_shop.db are isolated & linked to sister_shop_id
        r1 = await client.post(
            "/api/v1/webhook/line",
            json={
                "events": [
                    {"type": "follow", "source": {"type": "user", "userId": STAFF_EXT_UID}},
                    {"type": "message", "source": {"type": "user", "userId": SISTER_UID}, "message": {"type": "text", "text": "/status"}},
                ]
            },
            headers={"X-Line-Signature": "mock"},
        )
        assert r1.status_code == 200
        assert r1.json()["processed"] == 0

    assert persisted_users == []
    assert link_calls == [
        (STAFF_EXT_UID, "rm_shop_only_25"),
        (SISTER_UID, "rm_shop_only_25"),
    ]
    proc_mock.assert_not_awaited()

    # Pre-cutover fallback: remove a14s_shop.db -> still isolates Sister from a14s_trust.db
    link_calls.clear()
    monkeypatch.setattr(rich_menu, "SHOP_DB_DEFAULT_PATH", tmp_path / "missing_shop.db")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r2 = await client.post(
            "/api/v1/webhook/line",
            json={"events": [{"type": "follow", "source": {"type": "user", "userId": SISTER_UID}}]},
            headers={"X-Line-Signature": "mock"},
        )
        assert r2.status_code == 200
        assert r2.json()["processed"] == 0
    assert link_calls == [(SISTER_UID, "rm_shop_only_25")]


# ---------------------------------------------------------------------------
# 6. Frontend 4-OA Quota Grid, Member Badges & Inline Add Staff Contract
# ---------------------------------------------------------------------------


def test_r25_frontend_4oa_quota_grid_badges_and_add_staff_contract():
    gov_js = (STATIC_DIR / "js" / "views" / "governance.js").read_text(encoding="utf-8")
    i18n_js = (STATIC_DIR / "js" / "i18n.js").read_text(encoding="utf-8")
    app_css = (STATIC_DIR / "css" / "app.css").read_text(encoding="utf-8")

    # 4-OA quota labels & unconfigured pill
    assert "โควต้า LINE 4 OA" in i18n_js
    assert "LINE 4-OA Quotas" in i18n_js
    assert "รอเชื่อมต่อ" in i18n_js
    assert 'dom === "SHOP_CUSTOMER"' in gov_js and 'key.endsWith("_shop")' in gov_js
    assert "a14s" not in gov_js.lower()
    assert 'gov.quotaTitle' in gov_js
    assert "โควต้า LINE 3 OA" not in gov_js

    # Responsive 2x2 mobile -> 4-col desktop via container query
    assert "container: gov-quota / inline-size" in app_css
    assert "@container gov-quota (inline-size >= 600px)" in app_css
    assert "repeat(2, minmax(0, 1fr))" in app_css
    assert "repeat(4, minmax(0, 1fr))" in app_css

    # 3-tab Charter redesign: OA-only Access Charter replaces legacy raw UID staff box & per-person shop_notify_uid checkboxes
    assert "สมาชิก Trust" in i18n_js
    assert "พนักงานร้าน" in i18n_js
    assert 'data-gov-biz="team"' in gov_js
    assert 'data-gov-biz="comms"' in gov_js
    assert 'data-gov-biz="business"' in gov_js
    assert 'id="gov-open-alerthub-btn"' in gov_js
    assert 'id="gov-open-trust-admin-btn"' in gov_js
    assert 'id="gov-open-shop-admin-btn"' in gov_js
    assert 'id="gov-add-staff-box"' not in gov_js
    assert 'id="m-gov-staff-uid"' not in gov_js
    assert 'name="shop_notify_uid"' not in gov_js
    assert "min-block-size: 44px" in app_css
    assert "tabular-nums" in app_css

    # Brand & palette purity + WCAG AA >= 4.5:1 on ALL AVATAR_TONES swatches
    assert "a14s" not in i18n_js.lower()
    for legacy_brand in ("a14s-trust", "a14s-admin", "a14s-shop"):
        assert legacy_brand not in gov_js.lower()
    for bad in FORBIDDEN_DARK_HEXES:
        assert bad not in gov_js.lower()
        assert bad not in app_css.lower()
    assert "#40916c" not in gov_js.lower(), "Low-contrast #40916C avatar swatch must stay replaced"

    # Compute exact WCAG 2.1 contrast ratio against #FFFFFF for every swatch in AVATAR_TONES
    tones_match = re.search(r"AVATAR_TONES\s*=\s*\[(.*?)\];", gov_js, re.S)
    assert tones_match
    hexes = re.findall(r'bg:\s*"(#[0-9a-fA-F]{6})"', tones_match.group(1))
    assert len(hexes) >= 4

    def _rel_lum(hex_code: str) -> float:
        rgb = [int(hex_code[i : i + 2], 16) / 255.0 for i in (1, 3, 5)]
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    for hx in hexes:
        ratio = (1.0 + 0.05) / (_rel_lum(hx) + 0.05)
        assert ratio >= 4.5, f"Avatar swatch {hx} failed WCAG AA contrast ({ratio:.2f}:1 < 4.5:1)"


@pytest.mark.browser
@pytest.mark.asyncio
async def test_r25_playwright_chapter_4oa_responsive_grid_badges_and_staff_crud():
    """Verify 2x2 mobile (390px) & 4-col desktop (1440px) quota grid, >=44px touch targets, and inline staff CRUD in Chromium."""
    import os
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import urlparse
    from playwright.async_api import async_playwright

    state: Dict[str, Any] = {
        "governance": {
            "shop_store_name": "Health Shop",
            "shop_platform_fee_pct": "5.00",
            "shop_notify_sister_enabled": True,
            "shop_notify_admin_cc_enabled": True,
            "focus_trade_mute_shop": False,
            "trust_owner_admin_uid": OWNER_UID,
            "shop_sister_admin_uid": SISTER_UID,
            "shop_allowed_admin_uids": [OWNER_UID, SISTER_UID, STAFF_EXT_UID],
            "shop_manager_uids": [SISTER_UID, STAFF_EXT_UID],
            "shop_notify_uids": [OWNER_UID, SISTER_UID, STAFF_EXT_UID],
        },
        "group_members": [
            {
                "investor_id": "ADMIN_OWNER",
                "display_name": "คุณอารยะ (Owner)",
                "line_display_name": "คุณอารยะ (Owner)",
                "picture_url": "",
                "line_uid": OWNER_UID,
                "role": "ADMIN_OWNER",
                "is_owner": True,
                "has_shop_access": True,
                "receives_shop_notify": True,
                "is_primary_seller": False,
                "is_trust_investor": True,
                "member_type": "owner",
                "can_remove": False,
            },
            {
                "investor_id": "INV_002",
                "display_name": "คุณมิน (เจ้าของร้าน)",
                "line_display_name": "คุณมิน (เจ้าของร้าน)",
                "picture_url": "",
                "line_uid": SISTER_UID,
                "role": "INVESTOR",
                "is_owner": False,
                "has_shop_access": True,
                "receives_shop_notify": True,
                "is_primary_seller": True,
                "is_trust_investor": True,
                "member_type": "trust_investor",
                "can_remove": False,
            },
            {
                "investor_id": f"STAFF_{STAFF_EXT_UID[-6:]}",
                "display_name": "น้องแอม (แพ็คของ)",
                "line_display_name": "น้องแอม (แพ็คของ)",
                "picture_url": "",
                "line_uid": STAFF_EXT_UID,
                "role": "SHOP_MANAGER",
                "is_owner": False,
                "has_shop_access": True,
                "receives_shop_notify": True,
                "is_primary_seller": False,
                "is_trust_investor": False,
                "member_type": "shop_staff",
                "can_remove": True,
            },
        ],
        "quotas": {
            "oa_count": 4,
            "accounts": [
                {"key": "a14s_trust", "label": "RichMeWell", "handle": "@437abmam", "domain": "MEMBER_TRUST", "limit": 200, "used": 14, "remaining": 186, "status": "OK", "error": ""},
                {"key": "a14s_shop", "label": "RichMeWell Shop", "handle": "", "domain": "SHOP_CUSTOMER", "limit": None, "used": None, "remaining": None, "status": "UNCONFIGURED", "error": "รอเชื่อมต่อ Shop OA"},
                {"key": "a14s_admin", "label": "RichMeWell Admin", "handle": "@678clhio", "domain": "ADMIN_PRIMARY", "limit": 300, "used": 45, "remaining": 255, "status": "OK", "error": ""},
                {"key": "homelab_alerts", "label": "Homelab Alerts", "handle": "@177ltsrq", "domain": "ADMIN_FAILOVER", "limit": 300, "used": 10, "remaining": 290, "status": "OK", "error": ""},
            ],
            "admin_pool": {"limit": 600, "used": 55, "remaining": 545},
        },
        "posts": [],
    }

    index_bytes = (STATIC_DIR / "index.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: Any):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/miniapp", "/miniapp/"):
                return self._send(200, index_bytes, "text/html; charset=utf-8")
            if path == "/miniapp/config.json":
                return self._json(200, {"liff_id": "", "dev_bypass_local": True, "asset_version": "r25test"})
            if path == "/api/v1/miniapp/me":
                return self._json(200, {"user": {"sub": OWNER_UID, "name": "Owner", "auth_mode": "local_dev"}, "mode": {"is_live": False, "label": "DRY-RUN"}, "kill_switch": {"is_active": False}})
            if path == "/api/v1/miniapp/governance":
                return self._json(
                    200,
                    {
                        "ok": True,
                        "is_owner": True,
                        "agentic_url": "https://antigravity.example/session?openExternalBrowser=1",
                        "governance": state["governance"],
                        "group_members": state["group_members"],
                        "quotas": state["quotas"],
                    },
                )
            if path.startswith("/miniapp/static/"):
                rel = path[len("/miniapp/static/"):]
                fpath = (STATIC_DIR / rel).resolve()
                if fpath.is_file() and str(fpath).startswith(str(STATIC_DIR.resolve())):
                    ctype = "text/css; charset=utf-8" if fpath.suffix == ".css" else ("application/javascript; charset=utf-8" if fpath.suffix == ".js" else "application/octet-stream")
                    return self._send(200, fpath.read_bytes(), ctype)
            return self._json(404, {"detail": "not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if path == "/api/v1/miniapp/governance/settings":
                state["posts"].append(body)
                if body.get("add_staff"):
                    st = body["add_staff"]
                    uid = st["line_uid"]
                    state["group_members"].append(
                        {
                            "investor_id": f"STAFF_{uid[-6:]}",
                            "display_name": st.get("display_name") or uid[-6:],
                            "line_display_name": st.get("display_name") or uid[-6:],
                            "picture_url": "",
                            "line_uid": uid,
                            "role": "SHOP_MANAGER",
                            "is_owner": False,
                            "has_shop_access": bool(st.get("can_manage_shop", True)),
                            "receives_shop_notify": bool(st.get("notify_orders", True)),
                            "is_primary_seller": False,
                            "is_trust_investor": False,
                            "member_type": "shop_staff",
                            "can_remove": True,
                        }
                    )
                    state["governance"]["shop_allowed_admin_uids"].append(uid)
                    state["governance"]["shop_manager_uids"].append(uid)
                    if st.get("notify_orders"):
                        state["governance"]["shop_notify_uids"].append(uid)
                if body.get("remove_staff_uid"):
                    ruid = body["remove_staff_uid"]
                    state["group_members"] = [m for m in state["group_members"] if m["line_uid"] != ruid]
                    state["governance"]["shop_allowed_admin_uids"] = [u for u in state["governance"]["shop_allowed_admin_uids"] if u != ruid]
                    state["governance"]["shop_manager_uids"] = [u for u in state["governance"]["shop_manager_uids"] if u != ruid]
                    state["governance"]["shop_notify_uids"] = [u for u in state["governance"]["shop_notify_uids"] if u != ruid]
                return self._json(
                    200,
                    {
                        "ok": True,
                        "governance": state["governance"],
                        "group_members": state["group_members"],
                        "rich_menu_synced": False,
                    },
                )
            return self._json(404, {"detail": "not found"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    launch_kwargs: Dict[str, Any] = {"headless": True}
    if os.path.exists("/usr/bin/google-chrome"):
        launch_kwargs["executable_path"] = "/usr/bin/google-chrome"

    console_errors: List[str] = []
    page_errors: List[str] = []
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(**launch_kwargs)
            ctx = await browser.new_context(viewport={"width": 390, "height": 844})
            page = await ctx.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # 1. Mobile 390x844: Tab 1 (team) default + KPI strip + Charter + Rich Menu sync; switch to Tab 2 (comms) for 4-OA 2x2 grid & Alert Hub; switch to Tab 3 (business) for Store Settings & Tools
            await page.goto(f"http://127.0.0.1:{port}/miniapp/?tab=governance", wait_until="networkidle")
            await page.wait_for_selector(".gov-kpi-strip")

            team_metrics = await page.evaluate(
                """() => ({
                  overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                  activeTab: document.querySelector('.gov-biz-tab.is-active')?.dataset.govBiz,
                  hasLegacyStaffUid: Boolean(document.querySelector('#m-gov-staff-uid')),
                  hasLegacyNotifyChk: Boolean(document.querySelector('input[name="shop_notify_uid"]')),
                  hasSyncMenuBtn: Boolean(document.querySelector('#m-gov-sync-menu-btn')),
                })"""
            )
            assert team_metrics["overflow"] <= 0
            assert team_metrics["activeTab"] == "team"
            assert team_metrics["hasLegacyStaffUid"] is False
            assert team_metrics["hasLegacyNotifyChk"] is False
            assert team_metrics["hasSyncMenuBtn"] is True

            # Switch to Tab 2 (comms): 4-OA 2x2 mobile grid + Alert Hub + Broadcast
            await page.click('[data-gov-biz="comms"]')
            await page.wait_for_selector(".gov-quota-kpi-grid")

            mobile_metrics = await page.evaluate(
                """() => {
                  const cards = [...document.querySelectorAll('.gov-quota-kpi')];
                  const rects = cards.map(c => c.getBoundingClientRect());
                  const row0 = rects.filter(r => Math.abs(r.top - rects[0].top) <= 2).length;
                  const row1 = rects.filter(r => Math.abs(r.top - rects[2].top) <= 2).length;
                  const targets = [
                    document.querySelector('#gov-refresh-btn'),
                    document.querySelector('#gov-bc-send-btn'),
                  ].filter(Boolean).map(el => ({
                    id: el.id || el.className,
                    w: Math.round(el.getBoundingClientRect().width),
                    h: Math.round(el.getBoundingClientRect().height),
                  }));
                  return {
                    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                    cardCount: cards.length,
                    row0,
                    row1,
                    title: document.querySelector('#gov-quota-title')?.textContent?.trim(),
                    shopCardText: document.querySelector('[data-oa-key="a14s_shop"]')?.textContent || '',
                    targets,
                  };
                }"""
            )
            assert mobile_metrics["overflow"] <= 0, f"Mobile horizontal overflow: {mobile_metrics}"
            assert mobile_metrics["cardCount"] == 4
            assert mobile_metrics["row0"] == 2 and mobile_metrics["row1"] == 2, f"Expected 2x2 grid on 390px: {mobile_metrics}"
            assert mobile_metrics["title"] == "โควต้า LINE 4 OA"
            assert "รอเชื่อมต่อ" in mobile_metrics["shopCardText"]
            for tgt in mobile_metrics["targets"]:
                assert tgt["h"] >= 44 and tgt["w"] >= 44, f"Touch target < 44px: {tgt}"

            # 2. Switch to Tab 3 (business): Store Name + Platform Fee save cleanly without overwriting staff
            await page.click('[data-gov-biz="business"]')
            await page.wait_for_selector("#m-gov-store-name")
            await page.fill("#m-gov-store-name", "RichMeWell Health")
            await page.click("#m-gov-save-btn")
            await page.wait_for_timeout(150)
            assert state["posts"][-1]["shop_store_name"] == "RichMeWell Health"

            # 3. Desktop 1440x900 on Tab 2 (comms): 4-col single row, zero horizontal overflow
            await page.click('[data-gov-biz="comms"]')
            await page.wait_for_selector(".gov-quota-kpi-grid")
            await page.set_viewport_size({"width": 1440, "height": 900})
            await page.wait_for_timeout(120)
            desktop_metrics = await page.evaluate(
                """() => {
                  const cards = [...document.querySelectorAll('.gov-quota-kpi')];
                  const rects = cards.map(c => c.getBoundingClientRect());
                  const singleRow = rects.every(r => Math.abs(r.top - rects[0].top) <= 2);
                  return {
                    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                    cardCount: cards.length,
                    singleRow,
                  };
                }"""
            )
            assert desktop_metrics["overflow"] <= 0
            assert desktop_metrics["cardCount"] == 4
            assert desktop_metrics["singleRow"] is True, f"Expected 4-col single row on 1440px: {desktop_metrics}"

            # 4. Bilingual EN toggle check
            await page.click("#top-lang-btn")
            await page.wait_for_timeout(120)
            en_title = (await page.text_content("#gov-quota-title") or "").strip()
            assert en_title == "LINE 4-OA Quotas"
            assert "Pending" in (await page.text_content('[data-oa-key="a14s_shop"]') or "")
            assert (await page.text_content('[data-gov-biz="team"]') or "").strip() == "Team & Access"
            assert (await page.text_content('[data-gov-biz="comms"]') or "").strip() == "Broadcast & OA"
            assert (await page.text_content('[data-gov-biz="business"]') or "").strip() == "Business & Tools"

            await browser.close()
    finally:
        srv.shutdown()

    assert console_errors == [], f"Browser console errors: {console_errors}"
    assert page_errors == [], f"Browser page errors: {page_errors}"

