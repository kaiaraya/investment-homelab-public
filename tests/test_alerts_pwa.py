"""End-to-end tests for RichMeWell Alert Hub PWA (/alerts/*, Host rewrite, RBAC, HMAC dispatch)."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import time
from urllib.parse import parse_qs, urlparse

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from httpx import ASGITransport, AsyncClient
import pytest

from app.alerts import auth as alerts_auth
from app.alerts import service as alerts_service
from app.alerts import store as alerts_store_mod
from app.alerts.store import alerts_store, count_user_subscriptions, purge_user_subscriptions
from app.core.config import settings
from app.main import app
from app.services import web_push


class _FakeCharter:
    """In-memory mock matching ``app.services.admin_charter`` contract."""

    def __init__(self) -> None:
        self.roles_by_uid: dict[str, list[str]] = {
            "U_OWNER": ["trade", "trust", "shop"],
            "U_SHOP_OP": ["shop"],
            "U_TRUST_ADMIN": ["trust"],
        }
        self.revoked_epoch: dict[str, int] = {}
        self.offboard_hooks = []

    def is_revoked(self, line_uid: str) -> bool:
        return line_uid in self.revoked_epoch

    def is_session_valid(self, line_uid: str, issued_at_ts: int) -> bool:
        if line_uid in self.revoked_epoch:
            return False
        if line_uid not in self.roles_by_uid:
            return False
        return len(self.roles_by_uid[line_uid]) > 0

    def get_authorized_rooms(self, line_uid: str) -> list[str]:
        if line_uid in self.revoked_epoch:
            return []
        return list(self.roles_by_uid.get(line_uid, []))

    def list_room_recipient_uids(self, room: str) -> list[str]:
        return [
            uid
            for uid, rooms in self.roles_by_uid.items()
            if uid not in self.revoked_epoch and room in rooms
        ]

    def list_charter_members(self) -> list[dict]:
        return [
            {"line_uid": uid, "display_name": f"User-{uid}", "picture_url": None, "roles": {}}
            for uid in self.roles_by_uid
        ]

    def register_offboard_hook(self, fn) -> None:
        if fn not in self.offboard_hooks:
            self.offboard_hooks.append(fn)

    def revoke(self, uid: str) -> None:
        self.revoked_epoch[uid] = int(time.time()) + 1
        self.roles_by_uid[uid] = []
        for fn in self.offboard_hooks:
            fn(uid)


@pytest.fixture
def isolated_alerts(tmp_path, monkeypatch):
    charter = _FakeCharter()
    charter.register_offboard_hook(purge_user_subscriptions)

    monkeypatch.setattr(settings, "ALERTS_DB_PATH", str(tmp_path / "alerts_hub.db"))
    monkeypatch.setattr(settings, "VAPID_KEYS_PATH", str(tmp_path / "vapid_keys.json"))
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", None)
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", None)
    monkeypatch.setattr(settings, "ALERTS_DISPATCH_SECRET", "test-alerts-dispatch-secret-123")
    monkeypatch.setattr(settings, "HOMELAB_SECRET_KEY", "test-homelab-secret-123")
    monkeypatch.delenv("ALERTS_LINE_LOGIN_CHANNEL_ID", raising=False)
    monkeypatch.delenv("ALERTS_LINE_LOGIN_CHANNEL_SECRET", raising=False)
    monkeypatch.setattr(settings, "ALERTS_LINE_LOGIN_CHANNEL_ID", None)
    monkeypatch.setattr(settings, "ALERTS_LINE_LOGIN_CHANNEL_SECRET", None)
    monkeypatch.setattr(settings, "LINE_LOGIN_CHANNEL_ID", "2000123456")
    monkeypatch.setattr(settings, "LINE_LOGIN_CHANNEL_SECRET", "line-login-secret-xyz")
    monkeypatch.setattr(settings, "ALERTS_DEV_MOCK_UID", None)
    monkeypatch.setattr(settings, "MINIAPP_DEV_BYPASS_LOCAL", False)
    monkeypatch.setattr(settings, "ALERTS_PUBLIC_HOSTS", "alerts.a14s.dev")
    monkeypatch.setattr(settings, "ALERTS_PUBLIC_BASE_URL", "https://alerts.a14s.dev")

    monkeypatch.setattr(alerts_auth, "_get_charter_module", lambda: charter)
    monkeypatch.setattr(
        alerts_service,
        "_charter_list_room_recipient_uids",
        charter.list_room_recipient_uids,
    )
    alerts_store._initialized_paths.clear()
    return charter


def _gen_sub_payload(endpoint: str = "https://fcm.googleapis.com/fcm/send/dev-1", label: str = "iPhone") -> tuple[ec.EllipticCurvePrivateKey, dict]:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_b64 = web_push.b64url_encode(
        priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    )
    auth_b64 = web_push.b64url_encode(os.urandom(16))
    return priv, {
        "endpoint": endpoint,
        "keys": {"p256dh": pub_b64, "auth": auth_b64},
        "device_label": label,
    }


def _sign_dispatch(body_bytes: bytes, secret: str, ts: int | None = None, prefix_sha256: bool = False) -> dict[str, str]:
    eff_ts = str(int(time.time()) if ts is None else ts)
    msg = f"{eff_ts}.".encode("utf-8") + body_bytes
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    if prefix_sha256:
        sig = f"sha256={sig}"
    return {
        "X-Alerts-Timestamp": eff_ts,
        "X-Alerts-Signature": sig,
        "Content-Type": "application/json",
    }


def test_pwa_static_assets_have_no_internal_branding_or_dark_hexes():
    static_dir = Path("app/alerts/static")
    forbidden = ("a14s", "#06090e", "#0d131f", "#0f172a", "#070c16", "#38bdf8")
    for fname in ("index.html", "alerts.css", "app.js", "sw.js"):
        content = (static_dir / fname).read_text(encoding="utf-8").lower()
        for bad in forbidden:
            assert bad not in content, f"{bad!r} found in {fname}"
    assert (static_dir / "icons" / "icon-192.png").is_file()
    assert (static_dir / "icons" / "icon-512.png").is_file()


def test_real_admin_charter_offboard_hook_is_registered():
    from app.services import admin_charter

    alerts_store_mod._hook_registered = False
    assert alerts_store_mod.ensure_offboard_hook_registered() is True
    assert purge_user_subscriptions in admin_charter.admin_charter._offboard_hooks


@pytest.mark.asyncio
async def test_auth_line_oauth2_bridge_dev_mock_and_revocation(isolated_alerts, monkeypatch):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Fail closed when unauthenticated, while /api/session stays 200
        assert (await client.get("/alerts/api/me")).status_code == 401
        assert (await client.get("/alerts/api/rooms")).status_code == 401
        sess = await client.get("/alerts/api/session")
        assert sess.status_code == 200
        assert sess.json()["authenticated"] is False

        # 2. LINE Login redirect sets CSRF state cookie & targets access.line.me
        login_res = await client.get("/alerts/auth/line/login", follow_redirects=False)
        assert login_res.status_code == 302
        loc = login_res.headers["location"]
        assert loc.startswith("https://access.line.me/oauth2/v2.1/authorize?")
        qs = parse_qs(urlparse(loc).query)
        assert qs["client_id"] == ["2000123456"]
        state_param = qs["state"][0]
        assert "a14s_alerts_oauth_state" in login_res.cookies

        # 3. Mismatched state is rejected
        bad_cb = await client.get(f"/alerts/auth/callback?code=c1&state=wrong-state", follow_redirects=False)
        assert bad_cb.status_code == 400

        # 4. Valid OAuth callback exchanges code, checks Charter, sets 30-day HttpOnly cookie
        class _MockLineResp:
            def __init__(self, code: int, data: dict):
                self.status_code = code
                self._data = data

            def json(self):
                return self._data

        class _MockLineClient:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, data=None):
                if url == alerts_auth.LINE_OAUTH_TOKEN_URL:
                    return _MockLineResp(200, {"id_token": "mock-id-tok", "access_token": "mock-acc"})
                if url == alerts_auth.LINE_OAUTH_VERIFY_URL:
                    return _MockLineResp(200, {"sub": "U_OWNER", "name": "Owner Admin", "picture": "https://example.com/a.png"})
                raise AssertionError(f"Unexpected URL {url}")

        monkeypatch.setattr("app.alerts.auth.httpx.AsyncClient", _MockLineClient)
        cb_res = await client.get(f"/alerts/auth/callback?code=auth-code-1&state={state_param}", follow_redirects=False)
        assert cb_res.status_code == 302
        assert "a14s_alerts_sess" in cb_res.cookies
        set_cookie_hdr = cb_res.headers.get("set-cookie", "")
        assert "HttpOnly" in set_cookie_hdr
        assert "samesite=lax" in set_cookie_hdr.lower()

        me_res = await client.get("/alerts/api/me")
        assert me_res.status_code == 200
        assert me_res.json()["uid"] == "U_OWNER"
        assert me_res.json()["authorized_rooms"] == ["trade", "trust", "shop"]

        # 5. Revoking U_OWNER immediately invalidates existing session cookie on next request
        isolated_alerts.revoke("U_OWNER")
        revoked_me = await client.get("/alerts/api/me")
        assert revoked_me.status_code == 401

    # 6. Bridge ticket login + tampered ticket rejection + proxy-header dev mock guard
    async with AsyncClient(transport=transport, base_url="http://testserver") as c2:
        bad_ticket = await c2.get("/alerts/auth/bridge?ticket=ab1.ZmFrZQ.bad", follow_redirects=False)
        assert bad_ticket.status_code == 401

        shop_ticket = alerts_auth.issue_bridge_ticket("U_SHOP_OP", name="Shop Operator")
        br_res = await c2.get(f"/alerts/auth/bridge?ticket={shop_ticket}&format=json")
        assert br_res.status_code == 200
        assert br_res.json()["authorized_rooms"] == ["shop"]

        # Logout clears cookie
        await c2.post("/alerts/auth/logout")
        assert (await c2.get("/alerts/api/me")).status_code == 401

        # Dev mock mode works direct-local, fails closed when X-Forwarded-For is present
        monkeypatch.setattr(settings, "ALERTS_DEV_MOCK_UID", "U_SHOP_OP")
        assert (await c2.get("/alerts/api/me")).status_code == 200
        assert (await c2.get("/alerts/api/me", headers={"X-Forwarded-For": "1.2.3.4"})).status_code == 401


@pytest.mark.asyncio
async def test_room_rbac_preferences_subscriptions_410_pruning_and_offboard_purge(isolated_alerts, monkeypatch):
    transport = ASGITransport(app=app)
    op_ticket = alerts_auth.issue_bridge_ticket("U_SHOP_OP", name="Shop Op")
    owner_ticket = alerts_auth.issue_bridge_ticket("U_OWNER", name="Owner")

    async with AsyncClient(transport=transport, base_url="http://testserver") as op_client:
        await op_client.get(f"/alerts/auth/bridge?ticket={op_ticket}&format=json")

        # SHOP_OPERATOR sees #shop ONLY and gets 403 on #trade and #trust
        rooms_res = await op_client.get("/alerts/api/rooms")
        assert rooms_res.status_code == 200
        assert [r["room"] for r in rooms_res.json()["rooms"]] == ["shop"]
        assert (await op_client.get("/alerts/api/rooms/trade/messages")).status_code == 403
        assert (await op_client.get("/alerts/api/rooms/trust/messages")).status_code == 403
        assert (await op_client.post("/alerts/api/rooms/trade/read")).status_code == 403
        assert (await op_client.put("/alerts/api/rooms/trust/preferences", json={"muted": True, "min_severity": "info"})).status_code == 403
        assert (await op_client.get("/alerts/api/rooms/shop/messages")).status_code == 200

        # Register 2 Web Push subscriptions for U_SHOP_OP (1 valid 201, 1 stale 410)
        priv1, sub1 = _gen_sub_payload("https://fcm.googleapis.com/fcm/send/op-valid", "Pixel")
        _, sub2 = _gen_sub_payload("https://fcm.googleapis.com/fcm/send/op-gone", "OldBrowser")
        r_s1 = await op_client.post("/alerts/api/subscriptions", json=sub1)
        r_s2 = await op_client.post("/alerts/api/subscriptions", json=sub2)
        assert r_s1.status_code == 200
        assert r_s1.json()["subscription"]["endpoint_preview"] == "FCM · ...op-valid"
        assert r_s2.status_code == 200
        assert count_user_subscriptions("U_SHOP_OP") == 2

    async with AsyncClient(transport=transport, base_url="http://testserver") as owner_client:
        await owner_client.get(f"/alerts/auth/bridge?ticket={owner_ticket}&format=json")
        _, owner_sub = _gen_sub_payload("https://web.push.apple.com/owner-1", "iPhone Owner")
        await owner_client.post("/alerts/api/subscriptions", json=owner_sub)

        # Owner cannot delete Shop Operator's subscription
        op_sub_id = alerts_store.list_user_subscriptions("U_SHOP_OP")[0]["id"]
        assert (await owner_client.delete(f"/alerts/api/subscriptions/{op_sub_id}")).status_code == 404

        # Owner mutes #shop & sets min_severity on #trade to critical
        await owner_client.put("/alerts/api/rooms/shop/preferences", json={"muted": True, "min_severity": "info"})
        await owner_client.put("/alerts/api/rooms/trade/preferences", json={"muted": False, "min_severity": "critical"})

    # Mock web_push delivery: op-valid -> 201, op-gone -> 410 Gone, owner-1 -> 201
    pushed_urls = []
    decrypted_titles = []

    class _PushResp:
        def __init__(self, code: int):
            self.status_code = code
            self.text = ""

    class _MockPushClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, content=b"", headers=None):
            pushed_urls.append(url)
            if url.endswith("op-gone"):
                return _PushResp(410)
            if url.endswith("op-valid"):
                dec = json.loads(web_push.decrypt_payload_aes128gcm(content, priv1, sub1["keys"]["auth"]).decode("utf-8"))
                decrypted_titles.append(dec["title"])
            return _PushResp(201)

    monkeypatch.setattr("app.alerts.service.httpx.AsyncClient", _MockPushClient)

    # Dispatch #shop alert (includes unauthorized U_TRUST_ADMIN in target_uids -> must be ignored!)
    res_shop = await alerts_service.dispatch_alert(
        room="shop",
        severity="warning",
        title="ออเดอร์ใหม่ #ORD-101",
        body="ยอด ฿1,250 รอตรวจสลิป",
        target_uids=["U_SHOP_OP", "U_OWNER", "U_TRUST_ADMIN"],
    )
    assert res_shop["recipients"] == ["U_OWNER", "U_SHOP_OP"]
    assert res_shop["eligible_push_uids"] == ["U_SHOP_OP"]  # U_OWNER muted #shop!
    assert res_shop["web_push_sent"] == 1
    assert res_shop["web_push_pruned"] == 1
    assert decrypted_titles == ["ออเดอร์ใหม่ #ORD-101"]
    assert count_user_subscriptions("U_SHOP_OP") == 1  # 410 Gone subscription immediately pruned!

    # Dispatch #trade info alert -> skipped for U_OWNER because min_severity=critical
    res_trade_info = await alerts_service.dispatch_alert(
        room="trade",
        severity="info",
        title="Market Open",
        body="SET opened",
    )
    assert res_trade_info["eligible_push_uids"] == []
    assert res_trade_info["web_push_sent"] == 0

    # Read watermark & unread counters
    async with AsyncClient(transport=transport, base_url="http://testserver") as op_client:
        await op_client.get(f"/alerts/auth/bridge?ticket={op_ticket}&format=json")
        rooms_before = (await op_client.get("/alerts/api/rooms")).json()["rooms"]
        assert rooms_before[0]["unread_count"] == 1

        read_res = await op_client.post("/alerts/api/rooms/shop/read")
        assert read_res.status_code == 200 and read_res.json()["unread_count"] == 0

        # Same-second follow-up alert becomes unread = 1
        await alerts_service.dispatch_alert(room="shop", severity="info", title="Follow-up", body="Shipped")
        rooms_after = (await op_client.get("/alerts/api/rooms")).json()["rooms"]
        assert rooms_after[0]["unread_count"] == 1

    # Offboarding U_SHOP_OP triggers hook & purges remaining subscriptions
    isolated_alerts.revoke("U_SHOP_OP")
    assert count_user_subscriptions("U_SHOP_OP") == 0


@pytest.mark.asyncio
async def test_cross_repo_hmac_dispatch_and_host_rewrite_middleware(isolated_alerts):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        payload_bytes = json.dumps(
            {
                "room": "trust",
                "severity": "critical",
                "event_key": "trust_withdrawal_request",
                "title": "คำขอถอนเงินกองทุน",
                "body": "ผู้ลงทุน A ขอถอน ฿50,000",
                "action_url": "https://trust.a14s.dev/admin",
                "dedup_key": "wd-1",
            }
        ).encode("utf-8")

        # Missing headers -> 401
        assert (await client.post("/api/v1/alerts/dispatch", content=payload_bytes)).status_code == 401
        # Expired timestamp -> 401
        old_hdrs = _sign_dispatch(payload_bytes, "test-alerts-dispatch-secret-123", ts=int(time.time()) - 600)
        assert (await client.post("/api/v1/alerts/dispatch", content=payload_bytes, headers=old_hdrs)).status_code == 401
        # Wrong signature -> 401
        bad_hdrs = _sign_dispatch(payload_bytes, "wrong-secret")
        assert (await client.post("/api/v1/alerts/dispatch", content=payload_bytes, headers=bad_hdrs)).status_code == 401

        # Valid raw hex & sha256= hex both succeed
        good_hdrs = _sign_dispatch(payload_bytes, "test-alerts-dispatch-secret-123", prefix_sha256=False)
        res1 = await client.post("/api/v1/alerts/dispatch", content=payload_bytes, headers=good_hdrs)
        assert res1.status_code == 200
        body1 = res1.json()
        assert body1["ok"] is True
        assert body1["room"] == "trust"
        assert body1["recipients"] == ["U_OWNER", "U_TRUST_ADMIN"]

        good_hdrs_prefixed = _sign_dispatch(payload_bytes, "test-alerts-dispatch-secret-123", prefix_sha256=True)
        res2 = await client.post("/api/v1/alerts/dispatch", content=payload_bytes, headers=good_hdrs_prefixed)
        assert res2.status_code == 200

        # Default host still serves /console at / and /alerts/ at /alerts/
        root_console = await client.get("/")
        assert root_console.status_code == 200
        assert "RichMeWell Alert Hub" not in root_console.text

        alerts_path_html = await client.get("/alerts/")
        assert alerts_path_html.status_code == 200
        assert "RichMeWell Alert Hub" in alerts_path_html.text
        assert "/alerts/manifest.json" in alerts_path_html.text

        manifest_path = await client.get("/alerts/manifest.json")
        assert manifest_path.status_code == 200
        assert manifest_path.json()["start_url"] == "/alerts/"
        assert manifest_path.json()["display"] == "standalone"

        sw_res = await client.get("/alerts/sw.js")
        assert sw_res.status_code == 200
        assert sw_res.headers.get("service-worker-allowed") == "/"
        assert "no-cache" in sw_res.headers.get("cache-control", "")

        # Host: alerts.a14s.dev rewrites /, /manifest.json, /sw.js, /icons/*, /static/*, /api/session
        # while leaving /api/v1/*, /health, /sse, /messages/ untouched!
        h = {"Host": "alerts.a14s.dev"}
        pub_root = await client.get("/", headers=h)
        assert pub_root.status_code == 200
        assert "RichMeWell Alert Hub" in pub_root.text
        assert 'href="/manifest.json"' in pub_root.text

        pub_manifest = await client.get("/manifest.json", headers=h)
        assert pub_manifest.status_code == 200
        assert pub_manifest.json()["start_url"] == "/"
        assert pub_manifest.json()["display"] == "standalone"

        pub_sw = await client.get("/sw.js", headers=h)
        assert pub_sw.status_code == 200
        assert pub_sw.headers.get("service-worker-allowed") == "/"

        pub_icon = await client.get("/icons/icon-192.png", headers=h)
        assert pub_icon.status_code == 200
        assert pub_icon.headers.get("content-type", "").startswith("image/png")

        pub_css = await client.get("/static/alerts.css", headers=h)
        assert pub_css.status_code == 200

        pub_sess = await client.get("/api/session", headers=h)
        assert pub_sess.status_code == 200
        assert pub_sess.json()["public_host"] is True

        pub_health = await client.get("/health", headers=h)
        assert pub_health.status_code == 200
        assert pub_health.json() == {"status": "healthy"}

        pub_dispatch = await client.post("/api/v1/alerts/dispatch", content=payload_bytes, headers={**good_hdrs, **h})
        assert pub_dispatch.status_code == 200
        assert pub_dispatch.json()["ok"] is True


def test_dedicated_alerts_line_login_channel_overrides_miniapp(monkeypatch) -> None:
    from app.alerts import auth as alerts_auth
    from app.api.v1.endpoints import miniapp as miniapp_ep
    from app.core.config import settings

    monkeypatch.setattr(settings, "LIFF_ID", "2012540531-S5Ozs4US", raising=False)
    monkeypatch.setattr(settings, "LINE_LOGIN_CHANNEL_ID", None, raising=False)
    monkeypatch.setattr(settings, "LINE_LOGIN_CHANNEL_SECRET", "legacy-secret", raising=False)
    monkeypatch.setattr(settings, "ALERTS_LINE_LOGIN_CHANNEL_ID", "2099999999", raising=False)
    monkeypatch.setattr(settings, "ALERTS_LINE_LOGIN_CHANNEL_SECRET", "alerts-only-secret", raising=False)

    assert alerts_auth.resolve_line_login_client_id() == "2099999999"
    assert alerts_auth.resolve_line_login_client_secret() == "alerts-only-secret"
    # MiniApp LIFF verification keeps using LIFF_ID prefix untouched
    assert miniapp_ep._resolve_line_login_client_id() == "2012540531"


@pytest.mark.asyncio
async def test_oauth_mobile_handoff_single_use_state_without_cookie(isolated_alerts, monkeypatch):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        login_res = await client.get("/alerts/auth/line/login", follow_redirects=False)
        assert login_res.status_code == 302
        state_param = parse_qs(urlparse(login_res.headers["location"]).query)["state"][0]

    # Simulate Android LINE App handoff opening callback in a separate browser context (no cookies!)
    async with AsyncClient(transport=transport, base_url="http://testserver") as fresh_client:
        # Forged state without cookie is still rejected
        forged = await fresh_client.get("/alerts/auth/callback?code=c1&state=forged-state", follow_redirects=False)
        assert forged.status_code == 400

        async def _fake_exchange(**kwargs):
            return {"sub": "U_OWNER", "name": "Owner", "picture": ""}

        monkeypatch.setattr("app.alerts.router.exchange_line_oauth_code", _fake_exchange)
        ok_res = await fresh_client.get(f"/alerts/auth/callback?code=c1&state={state_param}", follow_redirects=False)
        assert ok_res.status_code == 302
        assert "a14s_alerts_sess" in ok_res.cookies

        # Replay of the exact same state without cookie is rejected (single-use!)
        replay_res = await fresh_client.get(f"/alerts/auth/callback?code=c1&state={state_param}", follow_redirects=False)
        assert replay_res.status_code == 400


@pytest.mark.asyncio
async def test_alerts_session_and_me_enriched_with_charter_photo_and_nickname(isolated_alerts):
    from pathlib import Path
    from app.alerts.auth import ALERTS_SESSION_COOKIE_NAME, issue_alerts_session_token
    from app.services.admin_charter import admin_charter

    admin_charter.reset_for_tests()
    admin_charter.record_oa_event(
        "U_OWNER",
        "follow",
        display_name="Araya LINE",
        picture_url="https://profile.line-scdn.net/araya-avatar",
    )
    admin_charter.update_nickname("U_OWNER", "เจ้าของระบบ", actor_uid="U_OWNER", actor_name="Owner")

    # Cookie created without picture (e.g., bridge or older session) should still get photo + nickname from Charter
    tok, _ = issue_alerts_session_token("U_OWNER", name="U_OWNER", picture=None, auth_mode="bridge")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        client.cookies.set(ALERTS_SESSION_COOKIE_NAME, tok)
        r_sess = await client.get("/alerts/api/session")
        assert r_sess.status_code == 200
        u = r_sess.json()["user"]
        assert u["name"] == "Araya LINE"
        assert u["picture"] == "https://profile.line-scdn.net/araya-avatar"
        assert u["nickname"] == "เจ้าของระบบ"

        r_me = await client.get("/alerts/api/me")
        assert r_me.status_code == 200
        me = r_me.json()
        assert me["picture"] == "https://profile.line-scdn.net/araya-avatar"
        assert me["nickname"] == "เจ้าของระบบ"

    alerts_js = Path("app/alerts/static/app.js").read_text(encoding="utf-8")
    assert "user-avatar-img" in alerts_js
    assert "user-nickname-pill" in alerts_js
    assert "a14s" not in alerts_js.lower()
    admin_charter.reset_for_tests()
