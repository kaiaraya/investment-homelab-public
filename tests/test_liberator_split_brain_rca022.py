# -*- coding: utf-8 -*-
"""Comprehensive regression suite for LIB-RCA-022 (Trello Cards #1–#8).

Covers all 5 architectural sections + boundary/edge cases:
1. Disk-backed OMS Revoked-Token Registry & Read-Alive vs Write-Revoked Split-Brain probe
   (never blacklisting bare Imperva WAF 403 or PIN typos; surviving Refresh & restarts).
2. Force Fresh OTP Reset (`force_fresh=True` / `--fresh`) purging `liberator_session.json`
   and clearing auth tokens while preserving Imperva WAF cookies (`visid_incap_*` / `incap_ses_*`).
3. Direct in-tab JS bookmarklets (`liberator_change.js` dynamic `accountNo`, `volume=0` fallback,
   `expectedSymbol`, `matched > 0` guard, HTML `403` safety; `liberator_check_pin.js`; no DOM
   fallback on rejected `_lib_execute_js`; `NegoScheduler` immediate LIB halt; `daily_readiness`
   pre-trade write check).
4. Application error status codes (`409` / `422` / `503` instead of `502` on order/session rejections),
   `sanitizeRawHtmlError` in `api.js` (Cloudflare `502` HTML stripping), and `severity="error"` +
   full failure reason in `line_service._summarize_for_inbox`.
5. X11/XWayland `--ozone-platform=x11` selection & zombie `session_daemon.py` auto-exit.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from httpx import ASGITransport, AsyncClient

from app.brokers.liberator import session_health
from app.core.config import settings
from app.main import app
from app.services.broker_cdp import order_executor, session_probe, trading_facade

REAL_CDP_SESSION_STATUS = session_probe.cdp_session_status
from app.services.line_cli import cards
from app.services.line_service import _infer_inbox_severity, _summarize_for_inbox
from scripts.broker_cdp import brokers as cdp_brokers
from scripts.broker_cdp import session_daemon
import scripts.daily_readiness as dr

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_jwt(exp_epoch: int, session_id: str = "sid-094024") -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    body = base64.urlsafe_b64encode(
        json.dumps({"username": "araya", "session_id": session_id, "exp": exp_epoch}).encode()
    ).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


# ─────────────────────────────────────────────────────────────────────────────
# Section 1: Disk-Backed OMS Revoked-Token Registry & Split-Brain Liveness
# ─────────────────────────────────────────────────────────────────────────────


def test_revoked_token_registry_atomic_persistence_and_guards(tmp_path):
    reg_file = str(tmp_path / "liberator_revoked_tokens.json")
    tok_old = _make_jwt(int(time.time()) + 7200, session_id="sid-mobile-kicked")
    tok_new = _make_jwt(int(time.time()) + 86400, session_id="sid-fresh-otp")

    # 1. Strict OMS auth rejection classification
    assert session_health.is_liberator_oms_auth_rejection(1001, "Unauthorized", http_status=200) is True
    assert session_health.is_liberator_oms_auth_rejection(-1, "Token Expired.", http_status=200) is True
    assert session_health.is_liberator_oms_auth_rejection(None, "", http_status=401) is True
    # Boundary guards: Imperva WAF 403, 502, and wrong PIN must NEVER be classified as OMS revocation
    assert session_health.is_liberator_oms_auth_rejection(None, "Forbidden", http_status=403) is False
    assert session_health.is_liberator_oms_auth_rejection(None, "Bad Gateway", http_status=502) is False
    assert session_health.is_liberator_oms_auth_rejection(4001, "Invalid PIN", http_status=200) is False
    assert session_health.is_liberator_oms_auth_rejection(4002, "PIN is incorrect", http_status=200) is False
    assert session_health.is_liberator_oms_auth_rejection(0, "", http_status=200) is False

    # 2. Disk persistence survives across reads & matches both token_hash and session_id
    assert session_health.is_liberator_token_revoked(tok_old, registry_path=reg_file)[0] is False
    h = session_health.mark_liberator_token_revoked(
        tok_old,
        reason="OMS Unauthorized",
        source="liberator_change",
        read_alive=True,
        registry_path=reg_file,
    )
    assert h is not None and os.path.exists(reg_file)

    rev, entry = session_health.is_liberator_token_revoked(tok_old, registry_path=reg_file)
    assert rev is True
    assert entry["session_id"] == "sid-mobile-kicked"
    assert entry["read_alive"] is True

    # Fresh OTP token is NOT affected
    assert session_health.is_liberator_token_revoked(tok_new, registry_path=reg_file)[0] is False


@pytest.mark.asyncio
async def test_split_brain_probe_survives_force_refresh_and_recovers_on_new_token(tmp_path, monkeypatch):
    reg_file = str(tmp_path / "revoked.json")
    monkeypatch.setattr(session_health, "DEFAULT_REVOKED_TOKENS_PATH", reg_file)
    session_probe.invalidate_liveness_cache()

    revoked_jwt = _make_jwt(int(time.time()) + 36000, session_id="sid-old")
    fresh_jwt = _make_jwt(int(time.time()) + 86400, session_id="sid-new")
    session_health.mark_liberator_token_revoked(
        revoked_jwt,
        reason="OMS Unauthorized",
        source="liberator_change",
        read_alive=True,
    )

    state = {"tok": revoked_jwt, "api_calls": 0}

    class _SplitBrainPage:
        url = "https://webtrade.liberator.co.th/Portfolio"

        async def evaluate(self, script, arg=None):
            if "matched_phrase" in script:
                return {
                    "ok": True,
                    "matched_phrase": None,
                    "modal_excerpt": "",
                    "has_error_modal": False,
                    "has_login_form": False,
                    "api_token": state["tok"],
                    "kss_account_no": None,
                }
            state["api_calls"] += 1
            return {"ok": True, "http_status": 200, "error_code": 0, "message": ""}

    page = _SplitBrainPage()

    # Read purpose stays AUTHENTICATED (Read-Alive) while flagging write_revoked=True
    verdict_read = await session_probe._verify_tab_liveness(page, "lib", "read", active_check=True)
    assert verdict_read["state"] == "AUTHENTICATED"
    assert verdict_read["read_alive"] is True
    assert verdict_read["write_revoked"] is True
    assert verdict_read["can_trade"] is False

    # Default/portfolio purpose reports SESSION_EXPIRED even when force_api_check=True (Refresh)
    verdict_refresh = await session_probe._verify_tab_liveness(
        page,
        "lib",
        "portfolio",
        active_check=True,
        force_api_check=True,
    )
    assert verdict_refresh["state"] == "SESSION_EXPIRED"
    assert verdict_refresh["read_alive"] is True
    assert verdict_refresh["write_revoked"] is True
    assert verdict_refresh["verified_by"] == "revoked_token_registry"
    assert state["api_calls"] == 0  # Does not let /va/profile 200 wipe revoked state!

    # Once user completes fresh OTP and gets a brand-new JWT, status immediately recovers to green
    state["tok"] = fresh_jwt
    verdict_new = await session_probe._verify_tab_liveness(
        page,
        "lib",
        "portfolio",
        active_check=True,
        force_api_check=True,
    )
    assert verdict_new["state"] == "AUTHENTICATED"
    assert verdict_new["write_revoked"] is False
    assert verdict_new["can_trade"] is True


@pytest.mark.asyncio
async def test_cdp_session_status_propagates_split_brain_fields_for_portfolio_and_read(tmp_path, monkeypatch):
    """End-to-end check on cdp_session_status() copying read_alive / write_revoked / can_trade."""
    real_probe_fn = REAL_CDP_SESSION_STATUS

    reg_file = str(tmp_path / "revoked_e2e.json")
    monkeypatch.setattr(session_health, "DEFAULT_REVOKED_TOKENS_PATH", reg_file)
    session_probe.invalidate_liveness_cache()

    revoked_jwt = _make_jwt(int(time.time()) + 36000, session_id="sid-e2e")
    session_health.mark_liberator_token_revoked(
        revoked_jwt,
        reason="OMS Unauthorized",
        source="liberator_change",
        read_alive=True,
    )

    class _Tab:
        url = "https://webtrade.liberator.co.th/Portfolio"

        async def evaluate(self, script, arg=None):
            return {
                "ok": True,
                "matched_phrase": None,
                "modal_excerpt": "",
                "has_error_modal": False,
                "has_login_form": False,
                "api_token": revoked_jwt,
                "kss_account_no": None,
            }

    fake_ctx = MagicMock()
    fake_ctx.pages = [_Tab()]
    fake_pw = MagicMock()
    fake_pw.stop = AsyncMock()

    monkeypatch.setattr(session_probe, "is_cdp_available", lambda *_a, **_kw: True)
    monkeypatch.setattr(session_probe, "get_cdp_daemon_pid", lambda _p: 9999)
    monkeypatch.setattr(session_probe, "connect_cdp", AsyncMock(return_value=(fake_pw, MagicMock(), fake_ctx)))
    monkeypatch.setattr(session_probe, "resolve_target_tab", AsyncMock(return_value=fake_ctx.pages[0]))

    res_port = await real_probe_fn("lib", purpose="portfolio", active_check=True, force_api_check=True)
    assert res_port["state"] == "SESSION_EXPIRED"
    assert res_port["read_alive"] is True
    assert res_port["write_revoked"] is True
    assert res_port["can_trade"] is False

    res_read = await real_probe_fn("lib", purpose="read", active_check=True)
    assert res_read["state"] == "AUTHENTICATED"
    assert res_read["read_alive"] is True
    assert res_read["write_revoked"] is True
    assert res_read["can_trade"] is False


@pytest.mark.asyncio
async def test_bare_imperva_waf_403_never_blacklists_token(tmp_path, monkeypatch):
    reg_file = str(tmp_path / "revoked_403.json")
    monkeypatch.setattr(session_health, "DEFAULT_REVOKED_TOKENS_PATH", reg_file)
    session_probe.invalidate_liveness_cache()
    tok = _make_jwt(int(time.time()) + 36000, session_id="sid-good")

    class _Waf403Page:
        url = "https://webtrade.liberator.co.th/Portfolio"

        async def evaluate(self, script, arg=None):
            if "matched_phrase" in script:
                return {
                    "ok": True,
                    "matched_phrase": None,
                    "modal_excerpt": "",
                    "has_login_form": False,
                    "api_token": tok,
                }
            return {"ok": True, "http_status": 403, "error_code": None, "message": ""}

    verdict = await session_probe._verify_tab_liveness(
        _Waf403Page(),
        "lib",
        "portfolio",
        active_check=True,
        force_api_check=True,
    )
    assert verdict["state"] == "AUTHENTICATED"
    assert session_health.is_liberator_token_revoked(tok)[0] is False


# ─────────────────────────────────────────────────────────────────────────────
# Section 2: Force Fresh OTP Reset Preserving Imperva WAF Cookies
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_liberator_login_force_fresh_skips_reuse_and_preserves_waf_cookies(tmp_path, monkeypatch):
    sess_file = tmp_path / "liberator_session.json"
    old_tok = _make_jwt(int(time.time()) + 50000, session_id="sid-stale")
    sess_file.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "api-token", "value": old_tok, "domain": ".liberator.co.th"},
                    {"name": "visid_incap_2965054", "value": "waf-visid-1", "domain": ".liberator.co.th"},
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(cdp_brokers, "LIBERATOR_SESSION_FILE", str(sess_file))
    monkeypatch.setattr(cdp_brokers, "set_login_progress", lambda *a, **kw: None)

    jar = [
        {"name": "api-token", "value": old_tok, "domain": ".liberator.co.th"},
        {"name": "ws-token", "value": "ws-old", "domain": ".liberator.co.th"},
        {"name": "visid_incap_2965054", "value": "waf-visid-1", "domain": ".liberator.co.th"},
        {"name": "incap_ses_888_2965054", "value": "waf-ses-1", "domain": ".liberator.co.th"},
    ]

    class _FakeCtx:
        pages = []

        async def cookies(self):
            return list(jar)

        async def clear_cookies(self, name=None):
            if name is None:
                jar.clear()
            else:
                jar[:] = [c for c in jar if not name.match(c["name"])]

        async def add_cookies(self, items):
            jar.extend(items)

    visited_urls = []

    class _FakeLoginPage:
        url = "https://webtrade.liberator.co.th/login"

        async def goto(self, u, **kw):
            visited_urls.append(u)
            self.url = u

        async def wait_for_timeout(self, ms):
            return None

        async def evaluate(self, script, arg=None):
            return None

    submit_mock = AsyncMock(return_value=("api_error", "stopped_before_otp_in_unit_test"))
    monkeypatch.setattr(cdp_brokers, "_submit_liberator_credentials_and_watch", submit_mock)

    ok = await cdp_brokers.liberator_login(_FakeCtx(), _FakeLoginPage(), force_fresh=True)
    assert ok is False
    # Saved session file was archived/removed (never loaded via Step 1b)
    assert not sess_file.exists()
    assert Path(f"{sess_file}.stale.bak").exists()
    # Skipped Step 1a (/Portfolio) completely and went straight to /login
    assert all("/Portfolio" not in u for u in visited_urls)
    assert any("/login" in u for u in visited_urls)
    # Auth cookies cleared, Imperva WAF cookies preserved 100%!
    remaining_names = {c["name"] for c in jar}
    assert "api-token" not in remaining_names
    assert "ws-token" not in remaining_names
    assert "visid_incap_2965054" in remaining_names
    assert "incap_ses_888_2965054" in remaining_names
    submit_mock.assert_awaited_once()


# ─────────────────────────────────────────────────────────────────────────────
# Section 3: Direct In-Tab JS Snippets, No DOM Fallback, Check-Pin & Auto-Nego Halt
# ─────────────────────────────────────────────────────────────────────────────


def test_liberator_js_bookmarklets_dynamic_account_volume_fallback_and_html_guard():
    """Execute actual JS bookmarklets in Node with mocked fetch + document.cookie."""
    change_js = (REPO_ROOT / "data" / "bookmarklets" / "liberator_change.js").read_text(encoding="utf-8")
    check_pin_js = (REPO_ROOT / "data" / "bookmarklets" / "liberator_check_pin.js").read_text(encoding="utf-8")

    node_harness = r"""
const fs = require('fs');
const changeSrc = fs.readFileSync(process.argv[1], 'utf8').trim().replace(/\(\)\s*$/, '');
const checkPinSrc = fs.readFileSync(process.argv[2], 'utf8').trim().replace(/\(\)\s*$/, '');

global.document = { cookie: 'visid_incap=1; api-token=tok_live_123' };

(async () => {
  const putPayloads = [];
  let currentPrice = '12.00';
  let currentMatched = 0;
  let forceHtml403 = false;

  global.fetch = async (url, opts = {}) => {
    if (forceHtml403) {
      return { status: 403, ok: false, text: async () => '<!DOCTYPE html><html><body>Imperva 403</body></html>' };
    }
    if (url.endsWith('/va/profile')) {
      return { status: 200, ok: true, text: async () => JSON.stringify({ errorCode: 0, result: { accounts: [{ accountNo: '80000012', type: 'CASH BALANCE' }] } }) };
    }
    if (url.endsWith('/va/order') && opts.method === 'POST') {
      return {
        status: 200, ok: true,
        text: async () => JSON.stringify({
          errorCode: 0,
          result: { list: [{ orderNo: '10797', symbol: 'BCH', price: currentPrice, volume: 4000, balance: 4000, matched: currentMatched, status: 'PENDING' }] }
        })
      };
    }
    if (url.endsWith('/va/order') && opts.method === 'PUT') {
      const b = JSON.parse(opts.body);
      putPayloads.push(b);
      currentPrice = String(b.price);
      return { status: 200, ok: true, text: async () => JSON.stringify({ errorCode: 0, errMsg: '' }) };
    }
    if (url.endsWith('/va/check-pin')) {
      return { status: 200, ok: true, text: async () => JSON.stringify({ errorCode: 1001, errMsg: 'Unauthorized' }) };
    }
    throw new Error('Unexpected URL: ' + url);
  };

  const changeFn = eval(changeSrc);
  const checkPinFn = eval(checkPinSrc);

  // 1. Symbol mismatch blocks BEFORE PUT /va/order (0 mutations)
  const mis = await changeFn({ orderNo: '10797', price: 11.8, volume: 0, expectedSymbol: 'PTT', pin: '654321' });
  if (mis.ok !== false || mis.error !== 'SYMBOL_MISMATCH' || putPayloads.length !== 0) {
    throw new Error('Symbol mismatch guard failed: ' + JSON.stringify(mis));
  }

  // 2. Partial match blocks BEFORE PUT /va/order (C2 guard)
  currentMatched = 100;
  const part = await changeFn({ orderNo: '10797', price: 11.8, volume: 0, expectedSymbol: 'BCH', pin: '654321' });
  if (part.ok !== false || part.error !== 'PARTIAL_MATCHED' || putPayloads.length !== 0) {
    throw new Error('Partial match guard failed: ' + JSON.stringify(part));
  }
  currentMatched = 0;

  // 3. volume=0 resolves balance=4000 + dynamic accountNo='80000012' and verifies new price
  const okRes = await changeFn({ orderNo: '10797', price: 11.8, volume: 0, expectedSymbol: 'BCH', pin: '654321' });
  if (!okRes.ok || !okRes.verified || okRes.volume !== 4000 || putPayloads[0].volume !== 4000) {
    throw new Error('Volume=0 amend failed: ' + JSON.stringify(okRes));
  }

  // 4. HTML 403 never crashes JSON.parse
  forceHtml403 = true;
  const wafRes = await checkPinFn({ pin: '654321' });
  if (wafRes.ok !== false || !wafRes.wafBlocked) {
    throw new Error('HTML 403 guard failed: ' + JSON.stringify(wafRes));
  }
  forceHtml403 = false;

  // 5. check-pin returns OMS Unauthorized cleanly with apiToken attached
  const unauthRes = await checkPinFn({ pin: '654321' });
  if (unauthRes.ok !== false || unauthRes.errMsg !== 'Unauthorized' || unauthRes.apiToken !== 'tok_live_123') {
    throw new Error('check-pin Unauthorized failed: ' + JSON.stringify(unauthRes));
  }

  console.log('ALL_JS_CHECKS_PASSED');
})().catch(e => { console.error(e); process.exit(1); });
"""
    script_file = REPO_ROOT / "data" / "bookmarklets"
    proc = subprocess.run(
        [
            "node",
            "-e",
            node_harness,
            str(script_file / "liberator_change.js"),
            str(script_file / "liberator_check_pin.js"),
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, f"Node harness failed: {proc.stderr}\n{proc.stdout}"
    assert "ALL_JS_CHECKS_PASSED" in proc.stdout


@pytest.mark.asyncio
async def test_lib_execute_never_falls_back_to_dom_on_oms_unauthorized(tmp_path, monkeypatch):
    reg_file = str(tmp_path / "revoked_exec.json")
    monkeypatch.setattr(session_health, "DEFAULT_REVOKED_TOKENS_PATH", reg_file)
    tok = _make_jwt(int(time.time()) + 36000, session_id="sid-place-revoked")

    fake_snippet = AsyncMock(
        return_value={
            "success": True,
            "data": {
                "ok": False,
                "step": "pre-place",
                "httpStatus": 200,
                "errorCode": 1001,
                "errMsg": "Unauthorized",
                "apiToken": tok,
            },
        }
    )
    dom_spy = AsyncMock(return_value={"success": True})
    monkeypatch.setattr("scripts.broker_cdp.js_runner.run_snippet", fake_snippet)
    monkeypatch.setattr(order_executor, "_lib_execute_dom", dom_spy)

    res = await order_executor._lib_execute(
        MagicMock(),
        side="BUY",
        symbol="BCH",
        volume=100,
        price=11.5,
        pin="654321",
        known=set(),
    )
    assert res["success"] is False
    assert res["error_code"] == "E_SESSION_EXPIRED"
    assert res["write_revoked"] is True
    dom_spy.assert_not_awaited()
    assert session_health.is_liberator_token_revoked(tok)[0] is True


@pytest.mark.asyncio
async def test_nego_scheduler_halts_lib_immediately_on_write_revoked_while_kss_continues(tmp_path, monkeypatch):
    from app.services.nego_scheduler import NegoScheduler

    sched = NegoScheduler(state_path=tmp_path / "nego_state.json")
    now_dt = datetime(2026, 11, 26, 15, 8, 5, tzinfo=ZoneInfo("Asia/Bangkok"))

    monkeypatch.setattr(
        "app.services.nego_scheduler.probe_ready_brokers",
        AsyncMock(return_value=(["lib", "kss"], {}, [])),
    )

    async def _fake_orders(broker="all"):
        if broker == "lib":
            return {
                "brokers": {"lib": {"available": True}},
                "orders": [
                    {"broker": "lib", "order_no": "101", "symbol": "BCH", "side": "BUY", "price": 11.5, "balance": 1000, "cancellable": True},
                    {"broker": "lib", "order_no": "102", "symbol": "PTT", "side": "BUY", "price": 31.0, "balance": 1000, "cancellable": True},
                ],
            }
        return {
            "brokers": {"kss": {"available": True}},
            "orders": [
                {"broker": "kss", "order_no": "201", "symbol": "ADVANC", "side": "BUY", "price": 280.0, "balance": 100, "cancellable": True},
            ],
        }

    called_orders = []

    async def _fake_amend(**kw):
        called_orders.append((kw["broker"], kw["order_no"]))
        if kw["broker"] == "lib":
            raise trading_facade.FacadeHttpError(409, "E_SESSION_EXPIRED", "OMS Unauthorized")
        return {"ok": True, "no_change": False, "new_price": 281.0}

    monkeypatch.setattr(trading_facade, "fetch_orders_overview", _fake_orders)
    monkeypatch.setattr(trading_facade, "execute_nego_amend", _fake_amend)
    monkeypatch.setattr(
        "app.services.suggest_entry_service.suggest_entry_service.check_and_notify_from_schedule",
        AsyncMock(return_value={"status": "SKIPPED", "selectable_count": 0, "selectable_tickers": []}),
    )

    snap = await sched.run_window_now("w4_afternoon", source="manual", now=now_dt)
    # Order #101 on LIB triggered E_SESSION_EXPIRED -> #102 on LIB was NEVER called, while #201 on KSS ran!
    assert called_orders == [("lib", "101"), ("kss", "201")]
    run_entry = next(w for w in snap["windows"] if w["id"] == "w4_afternoon")["run"]
    assert "lib" in run_entry["broker_errors"]


def test_daily_readiness_catches_split_brain_liberator_via_check_pin(monkeypatch):
    monkeypatch.setattr(
        session_probe,
        "cdp_session_status",
        AsyncMock(return_value={"broker": "lib", "purpose": "portfolio", "state": "AUTHENTICATED", "port": 9334}),
    )
    monkeypatch.setattr(
        order_executor,
        "verify_liberator_write_authority",
        AsyncMock(
            return_value={
                "ok": False,
                "can_trade": False,
                "write_revoked": True,
                "read_alive": True,
                "state": "SESSION_EXPIRED",
                "error_code": "E_SESSION_EXPIRED",
                "message": "OMS Unauthorized",
            }
        ),
    )

    # 1. --no-login must report expired=True (NO-GO), never a false GO!
    out_report = asyncio.run(dr.ensure_liberator(dr.parse_args(["--no-login"]), bridge_ok=True))
    assert out_report["status"] == "SKIPPED"
    assert out_report["expired"] is True
    assert dr._liberator_ready(out_report) is False

    # 2. bridge_ok=False must block SMS OTP (Invariant 9)
    out_bridge_down = asyncio.run(dr.ensure_liberator(dr.parse_args([]), bridge_ok=False))
    assert out_bridge_down["status"] == "BRIDGE_DOWN"


# ─────────────────────────────────────────────────────────────────────────────
# Section 4: Non-502 Status Codes, Raw HTML Sanitizer & Failed Inbox Severity
# ─────────────────────────────────────────────────────────────────────────────


def test_api_js_sanitizes_cloudflare_502_raw_html():
    api_js = (REPO_ROOT / "app" / "miniapp" / "static" / "js" / "api.js").read_text(encoding="utf-8")
    # Extract sanitizeRawHtmlError function body and run in Node
    start = api_js.index("export function sanitizeRawHtmlError")
    end = api_js.index("const DEFAULT_TIMEOUT_MS")
    fn_src = api_js[start:end].replace("export function ", "function ")

    cf_html = """<!DOCTYPE html>
<html lang="en-US">
<head><title>line.a14s.dev | 502: Bad gateway</title></head>
<body><h1>Bad gateway</h1><span>Cloudflare Ray ID: <strong>8e8899aabbcc1122</strong></span></body>
</html>"""

    node_code = (
        fn_src
        + f"\nconst out = sanitizeRawHtmlError({json.dumps(cf_html)}, 502);\n"
        + "if (out.includes('<html') || out.includes('<!DOCTYPE') || !out.includes('8e8899aabbcc1122')) process.exit(1);\n"
        + "console.log(out);\n"
    )
    proc = subprocess.run(["node", "-e", node_code], capture_output=True, text=True, timeout=5, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "HTTP 502" in proc.stdout
    assert "Ray ID: 8e8899aabbcc1122" in proc.stdout
    assert "<!DOCTYPE" not in proc.stdout


def test_failed_negotiate_card_preserves_reason_and_sets_error_severity():
    card = cards.negotiate_card(
        order_no="10797",
        symbol="BCH",
        side="BUY",
        outcome="FAILED",
        current_price=11.50,
        target_price=11.60,
        volume=4000,
        reason="เซสชัน Liberator ถูกยึดสิทธิ์ส่งคำสั่ง (OMS Unauthorized)",
        submitted=False,
        ts="15:14:37",
        is_test=False,
        dry_run=False,
    )
    title, body = _summarize_for_inbox(card)
    sev = _infer_inbox_severity(card, title, body)
    assert sev == "error"
    assert "❌" in title or "ไม่สำเร็จ" in title
    assert "OMS Unauthorized" in body


@pytest.mark.asyncio
async def test_miniapp_check_authority_endpoint(monkeypatch):
    monkeypatch.setattr(settings, "MINIAPP_DEV_BYPASS_LOCAL", True)
    monkeypatch.setattr(settings, "LINE_ADMIN_USER_ID", "U_ADMIN_TEST")
    mock_verify = AsyncMock(
        return_value={
            "ok": False,
            "can_trade": False,
            "write_revoked": True,
            "read_alive": True,
            "waf_blocked": False,
            "state": "SESSION_EXPIRED",
            "error_code": "E_SESSION_EXPIRED",
            "message": "เซสชันถูกยึดจากมือถือ",
        }
    )
    monkeypatch.setattr(
        order_executor,
        "verify_liberator_write_authority",
        mock_verify,
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        resp = await client.post("/api/v1/miniapp/brokers/lib/check-authority")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert body["write_revoked"] is True
    assert body["read_alive"] is True
    assert body["state"] == "SESSION_EXPIRED"
    mock_verify.assert_awaited_once_with(notify_on_revoked=True, source="miniapp_manual_check")


# ─────────────────────────────────────────────────────────────────────────────
# Section 5: X11/XWayland Ozone Flag & Zombie Daemon Exit
# ─────────────────────────────────────────────────────────────────────────────


def test_select_chrome_ozone_prefers_x11_when_xwayland_socket_exists(monkeypatch):
    monkeypatch.setattr(
        "app.services.broker_cdp.daemon_launcher._resolve_gui_env",
        lambda _b=None: {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0", "XDG_SESSION_TYPE": "wayland"},
    )
    monkeypatch.setattr(os.path, "exists", lambda p: p == "/tmp/.X11-unix/X0")

    flag, env = session_daemon._select_chrome_ozone_flag_and_env()
    assert flag == "--ozone-platform=x11"
    assert "WAYLAND_DISPLAY" not in env
    assert env["XDG_SESSION_TYPE"] == "x11"


@pytest.mark.asyncio
async def test_keepalive_loop_exits_cleanly_when_cdp_port_drops_instead_of_zombie(monkeypatch):
    ctx = MagicMock()
    ctx.pages = []
    ctx.browser = None

    monkeypatch.setattr(session_daemon.asyncio, "sleep", AsyncMock(return_value=None))
    monkeypatch.setattr(session_daemon, "is_cdp_available", lambda _url, timeout=1.5: False)

    # Should return cleanly on first heartbeat rather than looping forever with active tabs: 0
    await asyncio.wait_for(
        session_daemon.run_keepalive_loop(
            ctx,
            interval_seconds=1,
            label="Liberator",
            broker="liberator",
            cdp_port=9334,
        ),
        timeout=2.0,
    )


@pytest.mark.asyncio
async def test_verify_liberator_write_authority_real_execution_and_pin_guard(tmp_path, monkeypatch):
    """Calls REAL verify_liberator_write_authority() (not mocked) for ok, Unauthorized, and wrong PIN."""
    reg_file = str(tmp_path / "revoked_auth_real.json")
    monkeypatch.setattr(session_health, "DEFAULT_REVOKED_TOKENS_PATH", reg_file)
    monkeypatch.setattr(settings, "LIBERATOR_PIN", "654321")
    session_probe.invalidate_liveness_cache()

    tok = _make_jwt(int(time.time()) + 36000, session_id="sid-real-check")
    monkeypatch.setattr(
        session_probe,
        "cdp_session_status",
        AsyncMock(return_value={"broker": "lib", "purpose": "portfolio", "state": "AUTHENTICATED", "port": 9334}),
    )

    snippet_Queue = [
        {"success": True, "data": {"ok": True, "httpStatus": 200, "result": True}},
        {
            "success": True,
            "data": {
                "ok": False,
                "step": "check-pin",
                "httpStatus": 200,
                "errorCode": 1001,
                "errMsg": "Unauthorized",
                "apiToken": tok,
            },
        },
    ]
    monkeypatch.setattr("scripts.broker_cdp.js_runner.run_snippet", AsyncMock(side_effect=snippet_Queue))

    # 1. Healthy write authority
    ok_res = await order_executor.verify_liberator_write_authority(source="unit_test")
    assert ok_res["ok"] is True
    assert ok_res["can_trade"] is True
    assert ok_res["write_revoked"] is False

    # 2. OMS Unauthorized -> marks token revoked without locking pin_guard
    rev_res = await order_executor.verify_liberator_write_authority(source="unit_test")
    assert rev_res["ok"] is False
    assert rev_res["write_revoked"] is True
    assert rev_res["read_alive"] is True
    assert rev_res["state"] == "SESSION_EXPIRED"
    assert session_health.is_liberator_token_revoked(tok)[0] is True

    # 3. Wrong PIN -> does NOT mark fresh token revoked, DOES trip pin_guard, blocking change/cancel
    fresh_tok = _make_jwt(int(time.time()) + 86400, session_id="sid-fresh-pin")
    session_probe.invalidate_liveness_cache()
    wrong_pin_mock = AsyncMock(
        return_value={
            "success": True,
            "data": {
                "ok": False,
                "step": "check-pin",
                "httpStatus": 200,
                "errorCode": 4001,
                "errMsg": "Invalid PIN",
                "apiToken": fresh_tok,
            },
        }
    )
    monkeypatch.setattr("scripts.broker_cdp.js_runner.run_snippet", wrong_pin_mock)

    pin_res = await order_executor.verify_liberator_write_authority(source="unit_test")
    assert pin_res["ok"] is False
    assert pin_res["write_revoked"] is False
    assert pin_res["state"] == "PIN_LOCKED"
    assert session_health.is_liberator_token_revoked(fresh_tok)[0] is False

    # Subsequent change/cancel/check-pin must fail-closed at pin_guard before calling run_snippet again
    chg_blocked = await order_executor.execute_liberator_change_js("10797", 11.8, volume=1000)
    can_blocked = await order_executor.execute_liberator_cancel_js("10797")
    assert chg_blocked["status"] == "PIN_LOCKED"
    assert can_blocked["status"] == "PIN_LOCKED"
    assert wrong_pin_mock.await_count == 1


@pytest.mark.asyncio
async def test_trigger_cdp_login_force_fresh_does_not_return_premature_old_authenticated_state(monkeypatch):
    """When Liberator is green (AUTHENTICATED) and user clicks Force Fresh OTP, trigger_cdp_login must wait for OTP_PAGE."""
    from app.services import otp_relay_registry
    from app.services.broker_cdp import daemon_launcher

    pending_holder = {"req": None}

    async def _fake_login(ctx, page, **kwargs):
        assert kwargs.get("force_fresh") is True
        await asyncio.sleep(0.08)
        pending_holder["req"] = MagicMock(is_expired=False, broker="LIBERATOR", ref="FRESH99")
        await asyncio.sleep(0.6)
        return False

    fake_ctx = MagicMock()
    fake_ctx.pages = [MagicMock(url="https://webtrade.liberator.co.th/Portfolio")]
    fake_pw = MagicMock()
    fake_pw.stop = AsyncMock()

    monkeypatch.setattr(daemon_launcher, "_is_pytest_unmocked_cdp", lambda _fn: False)
    monkeypatch.setattr(daemon_launcher, "is_waf_cooldown_active", lambda _b: False)
    monkeypatch.setattr(daemon_launcher, "is_port_open", lambda _p: True)
    monkeypatch.setattr(
        daemon_launcher,
        "daemon_state",
        AsyncMock(return_value={"state": "AUTHENTICATED", "port": 9334, "pid": 4321, "page_url": "https://webtrade.liberator.co.th/Portfolio"}),
    )
    monkeypatch.setattr(
        "scripts.broker_cdp.client.connect_cdp",
        AsyncMock(return_value=(fake_pw, MagicMock(), fake_ctx)),
    )
    monkeypatch.setitem(cdp_brokers.BROKERS["liberator"], "login", _fake_login)
    monkeypatch.setattr(otp_relay_registry, "clear_pending_request", lambda _b: None)
    monkeypatch.setattr(otp_relay_registry, "resolve_pending_request", AsyncMock(side_effect=lambda: pending_holder["req"]))

    res = await daemon_launcher.trigger_cdp_login(
        "liberator",
        wait_for_prompt_s=0.5,
        force_fresh=True,
    )
    assert res["state"] == "OTP_PAGE"
    assert res["ref"] == "FRESH99"


@pytest.mark.asyncio
async def test_login_via_daemon_passes_force_fresh_to_ensure_daemon_when_daemon_down(monkeypatch):
    from app.services.broker_cdp import daemon_launcher
    from app.services.line_cli import handlers

    seen_kwargs = {}

    async def _spy_ensure(broker, **kwargs):
        seen_kwargs.update(kwargs)
        return {"status": "OTP_PAGE", "state": "OTP_PAGE", "port": 9334, "pid": 5555}

    monkeypatch.setattr(daemon_launcher, "ensure_daemon", _spy_ensure)
    monkeypatch.setattr(daemon_launcher, "trigger_cdp_login", AsyncMock(return_value={"state": "OTP_PAGE", "ref": "R1"}))
    res = await handlers._login_via_daemon("lib", force=False, force_fresh=True)
    assert seen_kwargs.get("force_fresh") is True
    assert res["state"] == "OTP_PAGE"


@pytest.mark.asyncio
async def test_passive_dom_unauthorized_overlay_preserves_split_brain_read_alive_and_meta(tmp_path, monkeypatch):
    """Trello Card #1 exact DOM state: visible <div class='overlay'>Unauthorized</div> + unexpired JWT."""
    reg_file = str(tmp_path / "revoked_dom_overlay.json")
    monkeypatch.setattr(session_health, "DEFAULT_REVOKED_TOKENS_PATH", reg_file)
    session_probe.invalidate_liveness_cache()
    tok = _make_jwt(int(time.time()) + 36000, session_id="sid-dom-overlay")

    class _OverlayPage:
        url = "https://webtrade.liberator.co.th/Portfolio"

        async def evaluate(self, script, arg=None):
            return {
                "ok": True,
                "matched_phrase": "unauthorized",
                "modal_excerpt": "Unauthorized ตกลง",
                "has_error_modal": False,
                "has_login_form": False,
                "api_token": tok,
                "kss_account_no": None,
            }

    v_port = await session_probe._verify_tab_liveness(_OverlayPage(), "lib", "portfolio", active_check=True)
    assert v_port["state"] == "SESSION_EXPIRED"
    assert v_port["read_alive"] is True
    assert v_port["write_revoked"] is True
    assert v_port["can_trade"] is False
    assert v_port["verified_by"] == "passive_dom"
    assert "token_expires_hhmm" in v_port

    v_read = await session_probe._verify_tab_liveness(_OverlayPage(), "lib", "read", active_check=True)
    assert v_read["state"] == "AUTHENTICATED"
    assert v_read["read_alive"] is True
    assert v_read["write_revoked"] is True
    assert v_read["can_trade"] is False


@pytest.mark.asyncio
async def test_eod_summary_push_keeps_split_brain_liberator_read_alive(tmp_path, monkeypatch):
    from app.services import eod_summary_push as eod_mod

    reg_file = str(tmp_path / "revoked_eod.json")
    monkeypatch.setattr(session_health, "DEFAULT_REVOKED_TOKENS_PATH", reg_file)
    session_probe.invalidate_liveness_cache()
    revoked_jwt = _make_jwt(int(time.time()) + 36000, session_id="sid-eod")
    session_health.mark_liberator_token_revoked(revoked_jwt, reason="OMS Unauthorized", read_alive=True)

    class _Tab:
        url = "https://webtrade.liberator.co.th/Portfolio"

        async def evaluate(self, script, arg=None):
            return {
                "ok": True,
                "matched_phrase": None,
                "modal_excerpt": "",
                "has_error_modal": False,
                "has_login_form": False,
                "api_token": revoked_jwt,
                "kss_account_no": None,
            }

    fake_ctx = MagicMock()
    fake_ctx.pages = [_Tab()]
    fake_pw = MagicMock()
    fake_pw.stop = AsyncMock()
    monkeypatch.setattr(session_probe, "is_cdp_available", lambda *_a, **_kw: True)
    monkeypatch.setattr(session_probe, "get_cdp_daemon_pid", lambda _p: 9999)
    monkeypatch.setattr(session_probe, "connect_cdp", AsyncMock(return_value=(fake_pw, MagicMock(), fake_ctx)))
    monkeypatch.setattr(session_probe, "resolve_target_tab", AsyncMock(return_value=fake_ctx.pages[0]))
    monkeypatch.setattr(eod_mod.session_probe, "cdp_session_status", REAL_CDP_SESSION_STATUS)

    svc = eod_mod.EodSummaryPushService()
    states = await svc._probe_brokers_readonly()
    assert states["lib"]["available"] is True
    assert states["lib"]["state"] == "AUTHENTICATED"


def test_daily_readiness_fails_closed_without_otp_when_check_pin_reports_pin_locked(monkeypatch):
    from app.services.broker_cdp import daemon_launcher

    monkeypatch.setattr(
        session_probe,
        "cdp_session_status",
        AsyncMock(return_value={"broker": "lib", "purpose": "portfolio", "state": "AUTHENTICATED", "port": 9334}),
    )
    monkeypatch.setattr(
        order_executor,
        "verify_liberator_write_authority",
        AsyncMock(
            return_value={
                "ok": False,
                "can_trade": False,
                "write_revoked": False,
                "read_alive": True,
                "state": "PIN_LOCKED",
                "error_code": "E_PIN_LOCKED",
                "message": "PIN Liberator ถูกล็อกชั่วคราว",
            }
        ),
    )
    login_spy = AsyncMock()
    monkeypatch.setattr(daemon_launcher, "trigger_cdp_login", login_spy)

    out = asyncio.run(dr.ensure_liberator(dr.parse_args([]), bridge_ok=True))
    assert out["authenticated"] is False
    assert out["status"] == "PIN_LOCKED"
    assert dr._liberator_ready(out) is False
    login_spy.assert_not_awaited()


@pytest.mark.asyncio
async def test_reactive_write_revoked_line_alert_includes_reclaim_otp_button_url_and_dedupes(tmp_path, monkeypatch):
    from app.services.broker_health_watchdog import BrokerHealthWatchdogService
    from app.services.notification_dispatcher import build_single_flex_message

    monkeypatch.setattr(settings, "LIFF_ID", "2009999999-testliff")
    dispatched = []

    async def _spy_dispatch(**kwargs):
        dispatched.append(kwargs)
        return {"pushed": True, "channel": "primary"}

    svc = BrokerHealthWatchdogService(state_path=str(tmp_path / "wd_state.json"))
    monkeypatch.setattr("app.services.broker_health_watchdog.notification_dispatcher.dispatch", _spy_dispatch)

    r1 = await svc.notify_reactive_write_revoked("lib", token_hash="deadbeef12345678", reason="OMS Unauthorized")
    r2 = await svc.notify_reactive_write_revoked("lib", token_hash="deadbeef12345678", reason="OMS Unauthorized")
    assert r1["notified"] is True
    assert r2["notified"] is False
    assert len(dispatched) == 1
    assert dispatched[0]["action_label"] == "🔑 ขอ OTP ดึงสิทธิ์กลับ"
    assert dispatched[0]["action_url"] == "https://miniapp.line.me/2009999999-testliff?tab=brokers"

    flex = build_single_flex_message(
        title=dispatched[0]["title"],
        body=dispatched[0]["body"],
        severity=dispatched[0]["severity"],
        action_label=dispatched[0]["action_label"],
        action_url=dispatched[0]["action_url"],
    )
    btn = flex["contents"]["footer"]["contents"][0]
    assert btn["action"]["type"] == "uri"
    assert btn["action"]["label"] == "🔑 ขอ OTP ดึงสิทธิ์กลับ"
    assert btn["action"]["uri"] == "https://miniapp.line.me/2009999999-testliff?tab=brokers"


@pytest.mark.asyncio
async def test_line_cli_read_commands_stay_alive_during_lib_split_brain_while_write_commands_block(
    tmp_path, monkeypatch, db_session
):
    """Q1/A1: LINE CLI /port lib, /port all, /cash lib, /orders lib stay Read-Alive on Split-Brain LIB,
    while /cancel, /nego, /buy, /sell, and /login require full write authority."""
    from app.brokers import liberator_plugin
    from app.services import otp_relay_readiness as relay_mod
    from app.services.kill_switch_service import kill_switch_service
    from app.services.line_cli import handlers
    from app.services.line_cli import parser as cli_parser

    reg_file = str(tmp_path / "revoked_cli.json")
    monkeypatch.setattr(session_health, "DEFAULT_REVOKED_TOKENS_PATH", reg_file)
    monkeypatch.setattr(settings, "LINE_CHAT_COMMANDS_ENABLED", True)
    monkeypatch.setattr(settings, "LINE_PUSH_MODE", "all")
    monkeypatch.setattr(settings, "LINE_NEGO_CDP_GATE", True)
    monkeypatch.setattr(kill_switch_service, "is_active", lambda: False)
    session_probe.invalidate_liveness_cache()
    handlers._LOCKS.clear()
    handlers._STARTED.clear()
    handlers._DRAFTS.clear()

    revoked_jwt = _make_jwt(int(time.time()) + 36000, session_id="sid-cli-split-brain")
    session_health.mark_liberator_token_revoked(
        revoked_jwt,
        reason="OMS Unauthorized",
        source="liberator_change",
        read_alive=True,
    )

    class _LibSplitTab:
        url = "https://webtrade.liberator.co.th/Portfolio"

        async def evaluate(self, script, arg=None):
            return {
                "ok": True,
                "matched_phrase": None,
                "modal_excerpt": "",
                "has_error_modal": False,
                "has_login_form": False,
                "api_token": revoked_jwt,
                "kss_account_no": None,
            }

    class _KssLiveTab:
        url = "https://wme1.settrade.com/realtime/streaming7/StreamingPage.jsp"

        async def evaluate(self, script, arg=None):
            return {
                "ok": True,
                "matched_phrase": None,
                "modal_excerpt": "",
                "has_error_modal": False,
                "has_login_form": False,
                "api_token": None,
                "kss_account_no": "9000001",
            }

    lib_tab = _LibSplitTab()
    kss_tab = _KssLiveTab()
    fake_pw = MagicMock()
    fake_pw.stop = AsyncMock()

    async def _fake_connect(cdp_url, broker=None):
        page = lib_tab if str(broker).lower() in ("lib", "liberator") else kss_tab
        ctx = MagicMock()
        ctx.pages = [page]
        return fake_pw, MagicMock(), ctx

    async def _fake_resolve(ctx, purpose, client_broker):
        return ctx.pages[0]

    monkeypatch.setattr(session_probe, "is_cdp_available", lambda *_a, **_kw: True)
    monkeypatch.setattr(session_probe, "get_cdp_daemon_pid", lambda _p: 4321)
    monkeypatch.setattr(session_probe, "connect_cdp", _fake_connect)
    monkeypatch.setattr(session_probe, "resolve_target_tab", _fake_resolve)
    monkeypatch.setattr(session_probe, "cdp_session_status", REAL_CDP_SESSION_STATUS)

    # Even if legacy in-process plugin reports True, write callers must NOT be fooled
    monkeypatch.setattr(
        liberator_plugin,
        "get_health",
        AsyncMock(return_value={"is_authenticated": True}),
    )

    monkeypatch.setattr(handlers, "_broker_sync_cdp", AsyncMock(return_value={"broker": "LIBERATOR"}))
    monkeypatch.setattr(handlers, "_broker_sync_orders_cdp", AsyncMock(return_value={"new_manual_count": 0}))
    monkeypatch.setattr(
        "app.services.broker_cdp.sync_service.scrape_portfolio_from_cdp",
        AsyncMock(
            side_effect=lambda b, **_kw: {
                "broker": "KRUNGSRI" if b == "kss" else "LIBERATOR",
                "account_no": "9000001" if b == "kss" else "8000001",
                "account_type": "MARGIN" if b == "kss" else "CASH_BALANCE",
                "cash_balance": 120000.0,
                "line_available": 120000.0,
                "excess_equity": 120000.0,
                "holdings": [
                    {
                        "symbol": "PTT",
                        "position_type": "LONG",
                        "volume": 1000,
                        "available_volume": 1000,
                        "avg_cost": 31.0,
                        "market_price": 32.0,
                        "market_value": 32000.0,
                        "unrealized_pnl": 1000.0,
                        "unrealized_pnl_pct": 3.22,
                    }
                ],
            }
        ),
    )
    monkeypatch.setattr(
        "app.services.broker_cdp.sync_service.scrape_orders_from_cdp",
        AsyncMock(
            return_value={
                "broker": "LIBERATOR",
                "account_no": "8000001",
                "orders": [
                    {
                        "broker_order_no": "10797",
                        "symbol": "PTT",
                        "side": "BUY",
                        "volume": 1000,
                        "matched_volume": 0,
                        "balance": 1000,
                        "price": 31.5,
                        "status": "Open(O)",
                    }
                ],
            }
        ),
    )
    monkeypatch.setattr(handlers, "_live_sbl_lots", AsyncMock(return_value=([], "live")))

    class _FakeCliSvc:
        def __init__(self):
            self.replies = []
            self.pushes = []

        async def _send_reply(self, _tok, msg):
            self.replies.append(msg)

        async def push_message(self, msg, to_user_id=None):
            self.pushes.append((msg, to_user_id))
            return True

    raw_ev = {"source": {"type": "user", "userId": "U_OP"}, "replyToken": "tok-rca022"}

    # 1. Read-Alive commands succeed on Split-Brain LIB
    for cmd_txt in ("/port lib", "/port all", "/cash lib", "/orders lib"):
        svc = _FakeCliSvc()
        res = await handlers.handle(cli_parser.parse(cmd_txt), db=db_session, raw_event=raw_ev, service=svc)
        assert res["status"] == "CLI_SYNC", f"{cmd_txt} unexpectedly failed: {res}"
        assert svc.pushes, f"{cmd_txt} did not push live Read-Alive card"

    # 2. Write / trading / login commands require full write authority and block Split-Brain LIB
    svc_cancel = _FakeCliSvc()
    res_cancel = await handlers.handle(
        cli_parser.parse("/cancel 10797 lib"), db=db_session, raw_event=raw_ev, service=svc_cancel
    )
    assert res_cancel["status"] == "CLI_SESSION_DOWN"
    assert res_cancel["broker"] == "lib"

    monkeypatch.setattr(handlers, "_in_nego_window", lambda: True)
    svc_nego = _FakeCliSvc()
    res_nego = await handlers.handle(
        cli_parser.parse("/nego lib"), db=db_session, raw_event=raw_ev, service=svc_nego
    )
    assert res_nego["status"] == "CLI_SESSION_DOWN"
    assert res_nego["broker"] == "lib"

    for trade_cmd in ("/buy lib:cash PTT 100 31.50", "/sell lib:cash PTT 100 32.00"):
        svc_trd = _FakeCliSvc()
        res_trd = await handlers.handle(
            cli_parser.parse(trade_cmd), db=db_session, raw_event=raw_ev, service=svc_trd
        )
        assert res_trd["status"] == "CLI_TRADE_REJECTED"
        assert res_trd["code"] == "E_SESSION_EXPIRED"

    # /login lib must NOT treat Split-Brain as already_alive/attached; block cleanly at relay gate (Invariant 9)
    monkeypatch.setattr(
        relay_mod,
        "assert_push_deliverable",
        AsyncMock(return_value=(False, "relay test gate")),
    )
    login_spy = AsyncMock()
    monkeypatch.setattr(handlers, "_login_via_daemon", login_spy)
    svc_login = _FakeCliSvc()
    res_login = await handlers.handle(
        cli_parser.parse("/login lib"), db=db_session, raw_event=raw_ev, service=svc_login
    )
    assert res_login["status"] == "CLI_RELAY_NOT_READY"
    login_spy.assert_not_awaited()

    # 3. Boundary: once LIB JWT genuinely expires (read_alive=False), /port lib must fail closed
    expired_jwt = _make_jwt(int(time.time()) - 300, session_id="sid-cli-expired")
    lib_tab.evaluate = AsyncMock(
        return_value={
            "ok": True,
            "matched_phrase": None,
            "modal_excerpt": "",
            "has_error_modal": False,
            "has_login_form": False,
            "api_token": expired_jwt,
            "kss_account_no": None,
        }
    )
    session_probe.invalidate_liveness_cache()
    svc_dead = _FakeCliSvc()
    res_dead = await handlers.handle(
        cli_parser.parse("/port lib"), db=db_session, raw_event=raw_ev, service=svc_dead
    )
    assert res_dead["status"] == "CLI_SESSION_DOWN"


@pytest.mark.asyncio
async def test_reactive_write_revoked_suppresses_30min_watchdog_reminder_until_recovery(tmp_path, monkeypatch):
    """Q1/A1: notify_reactive_write_revoked sends 1 alert and suppresses the 30-min generic reminder while on Mobile."""
    from app.services.broker_health_watchdog import BrokerHealthWatchdogService
    from app.services.kill_switch_service import kill_switch_service

    bkk = ZoneInfo("Asia/Bangkok")
    t0 = datetime(2026, 11, 26, 10, 0, tzinfo=bkk)
    cur_box = {"now": t0}

    monkeypatch.setattr(settings, "LIFF_ID", "2009999999-testliff")
    monkeypatch.setattr(kill_switch_service, "is_active", lambda: False)

    state_file = tmp_path / "wd_reactive_single.json"
    svc = BrokerHealthWatchdogService(
        clock_fn=lambda: cur_box["now"],
        state_path=str(state_file),
        reminder_sec=1800,
    )

    dispatched = []

    async def _spy_dispatch(**kwargs):
        dispatched.append(kwargs)
        return {"pushed": True, "channel": "primary", "skip_reason": None}

    monkeypatch.setattr("app.services.broker_health_watchdog.notification_dispatcher.dispatch", _spy_dispatch)

    probe_lib = {
        "state": "SESSION_EXPIRED",
        "write_revoked": True,
        "read_alive": True,
        "token_hash": "tokhash_mob_01",
        "drop_reason": "OMS Unauthorized",
        "verified_by": "revoked_token_registry",
    }

    async def _fake_probe(broker, purpose=None, active_check=False):
        if broker == "kss":
            return {"state": "AUTHENTICATED", "daemon_up": True, "verified_by": "piggyback"}
        return dict(probe_lib)

    monkeypatch.setattr(session_probe, "cdp_session_status", _fake_probe)

    # 10:00 — Reactive write-revoked fires 1 immediate Split-Brain alert
    r_react = await svc.notify_reactive_write_revoked("lib", token_hash="tokhash_mob_01", reason="OMS Unauthorized")
    assert r_react["notified"] is True
    assert len(dispatched) == 1
    assert dispatched[0]["title"] == "🟠 เซสชัน Liberator ถูกยึดสิทธิ์ส่งคำสั่งจากมือถือ"
    assert dispatched[0]["action_label"] == "🔑 ขอ OTP ดึงสิทธิ์กลับ"

    saved_after_reactive = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved_after_reactive["brokers"]["lib"]["reminder_sent_for_current_drop"] is True

    # 10:05 (+5m), 10:35 (+35m > reminder_sec), 11:30 (+90m) — zero follow-up reminders while using Mobile
    for hh, mm in ((10, 5), (10, 35), (11, 30)):
        cur_box["now"] = datetime(2026, 11, 26, hh, mm, tzinfo=bkk)
        r_tick = await svc.check_now(now=cur_box["now"])
        assert r_tick["notified"] is False
        assert r_tick.get("reminder", False) is False
    assert len(dispatched) == 1

    # 12:00 — User reclaims OTP on Homelab -> AUTHENTICATED resets incident flags
    probe_lib.update({"state": "AUTHENTICATED", "write_revoked": False, "read_alive": True, "token_hash": "tokhash_fresh_02", "drop_reason": None})
    cur_box["now"] = datetime(2026, 11, 26, 12, 0, tzinfo=bkk)
    r_rec = await svc.check_now(now=cur_box["now"])
    assert r_rec["status"] == "all_healthy"
    saved_after_rec = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved_after_rec["brokers"]["lib"]["alerted_for_current_drop"] is False
    assert saved_after_rec["brokers"]["lib"]["reminder_sent_for_current_drop"] is False
    assert saved_after_rec["brokers"]["lib"]["alerted_revoked_token_hash"] is None

    # 13:10 — New token gets revoked again -> sends 1 fresh Split-Brain alert
    cur_box["now"] = datetime(2026, 11, 26, 13, 10, tzinfo=bkk)
    r_react2 = await svc.notify_reactive_write_revoked("lib", token_hash="tokhash_fresh_02", reason="OMS Unauthorized")
    assert r_react2["notified"] is True
    assert len(dispatched) == 2


@pytest.mark.asyncio
async def test_passive_watchdog_split_brain_sends_single_reclaim_alert_suppresses_reminder_and_dedupes_reactive(
    tmp_path, monkeypatch
):
    """When check_now() passively detects Split-Brain first (e.g. DOM Unauthorized overlay + unexpired JWT),
    it sends the single Split-Brain reclaim alert, suppresses 30-min reminders, and dedupes later reactive calls."""
    from app.services.broker_health_watchdog import BrokerHealthWatchdogService
    from app.services.kill_switch_service import kill_switch_service

    bkk = ZoneInfo("Asia/Bangkok")
    reg_file = str(tmp_path / "revoked_passive_wd.json")
    monkeypatch.setattr(session_health, "DEFAULT_REVOKED_TOKENS_PATH", reg_file)
    monkeypatch.setattr(settings, "LIFF_ID", "2009999999-testliff")
    monkeypatch.setattr(kill_switch_service, "is_active", lambda: False)
    session_probe.invalidate_liveness_cache()

    tok = _make_jwt(int(time.time()) + 36000, session_id="sid-passive-wd")
    expected_hash = session_probe._hash_token(tok)

    class _OverlayTab:
        url = "https://webtrade.liberator.co.th/Portfolio"

        async def evaluate(self, script, arg=None):
            return {
                "ok": True,
                "matched_phrase": "unauthorized",
                "modal_excerpt": "Unauthorized ตกลง",
                "has_error_modal": False,
                "has_login_form": False,
                "api_token": tok,
                "kss_account_no": None,
            }

    class _KssTab:
        url = "https://wme1.settrade.com/realtime/streaming7/StreamingPage.jsp"

        async def evaluate(self, script, arg=None):
            return {
                "ok": True,
                "matched_phrase": None,
                "modal_excerpt": "",
                "has_error_modal": False,
                "has_login_form": False,
                "api_token": None,
                "kss_account_no": "9000001",
            }

    overlay_tab = _OverlayTab()
    kss_tab = _KssTab()
    fake_pw = MagicMock()
    fake_pw.stop = AsyncMock()

    async def _fake_connect(cdp_url, broker=None):
        page = overlay_tab if str(broker).lower() in ("lib", "liberator") else kss_tab
        ctx = MagicMock()
        ctx.pages = [page]
        return fake_pw, MagicMock(), ctx

    monkeypatch.setattr(session_probe, "is_cdp_available", lambda *_a, **_kw: True)
    monkeypatch.setattr(session_probe, "get_cdp_daemon_pid", lambda _p: 9334)
    monkeypatch.setattr(session_probe, "connect_cdp", _fake_connect)
    monkeypatch.setattr(session_probe, "resolve_target_tab", AsyncMock(side_effect=lambda ctx, _p, _b: ctx.pages[0]))
    monkeypatch.setattr("app.services.broker_health_watchdog.session_probe.cdp_session_status", REAL_CDP_SESSION_STATUS)

    t_check = datetime(2026, 11, 26, 10, 5, tzinfo=bkk)
    cur_box = {"now": t_check}
    svc = BrokerHealthWatchdogService(
        clock_fn=lambda: cur_box["now"],
        state_path=str(tmp_path / "wd_passive_split.json"),
        reminder_sec=1800,
    )

    dispatched = []

    async def _spy_dispatch(**kwargs):
        dispatched.append(kwargs)
        return {"pushed": True, "channel": "primary", "skip_reason": None}

    monkeypatch.setattr("app.services.broker_health_watchdog.notification_dispatcher.dispatch", _spy_dispatch)

    # 1. Passive check_now() detects <div class="overlay">Unauthorized</div> first -> sends Split-Brain reclaim alert
    r1 = await svc.check_now(now=t_check)
    assert r1["notified"] is True
    assert r1["status"] == "alerted"
    assert r1["broker_states"]["lib"]["write_revoked"] is True
    assert r1["broker_states"]["lib"]["read_alive"] is True
    assert r1["broker_states"]["lib"]["token_hash"] == expected_hash
    assert len(dispatched) == 1
    assert dispatched[0]["title"] == "🟠 เซสชัน Liberator ถูกยึดสิทธิ์ส่งคำสั่งจากมือถือ"
    assert dispatched[0]["action_label"] == "🔑 ขอ OTP ดึงสิทธิ์กลับ"
    assert dispatched[0]["dedup_key"] == f"lib_write_revoked:2026-11-26:{expected_hash}"

    # 2. +35m later (past 30-min reminder_sec) -> NO generic 30-min reminder
    cur_box["now"] = datetime(2026, 11, 26, 10, 40, tzinfo=bkk)
    r2 = await svc.check_now(now=cur_box["now"])
    assert r2["notified"] is False
    assert r2["reminder"] is False
    assert len(dispatched) == 1

    # 3. Later reactive order/nego rejection for the same token -> deduped (still 1 alert total)
    cur_box["now"] = datetime(2026, 11, 26, 11, 0, tzinfo=bkk)
    r3 = await svc.notify_reactive_write_revoked("lib", token_hash=expected_hash, reason="OMS Unauthorized")
    assert r3["notified"] is False
    assert r3["skipped_reason"] == "already_alerted_for_token"
    assert len(dispatched) == 1


@pytest.mark.asyncio
async def test_line_cli_postbacks_and_cold_cache_executor_block_lib_split_brain(tmp_path, monkeypatch, db_session):
    """Buttons on Read-Alive /orders cards (nego_mode, nego_menu), pre-existing draft confirms
    (nego_confirm, order_cancel_confirm, trade_draft_confirm), and cold-cache executor calls
    after Gateway restart must all fail closed when LIB is in Split-Brain."""
    import app.services.market_clock as mc
    from app.services.kill_switch_service import kill_switch_service
    from app.services.line_cli import handlers
    from app.services.line_cli import parser as cli_parser

    reg_file = str(tmp_path / "revoked_postbacks.json")
    monkeypatch.setattr(session_health, "DEFAULT_REVOKED_TOKENS_PATH", reg_file)
    monkeypatch.setattr(settings, "LINE_CHAT_COMMANDS_ENABLED", True)
    monkeypatch.setattr(settings, "DRY_RUN_MODE", True)
    monkeypatch.setattr(kill_switch_service, "is_active", lambda: False)
    monkeypatch.setattr(mc, "is_nego_window", lambda now=None: True)
    session_probe.invalidate_liveness_cache()
    handlers._LOCKS.clear()
    handlers._STARTED.clear()
    handlers._DRAFTS.clear()

    revoked_jwt = _make_jwt(int(time.time()) + 36000, session_id="sid-pb-split")
    session_health.mark_liberator_token_revoked(
        revoked_jwt,
        reason="OMS Unauthorized",
        source="liberator_change",
        read_alive=True,
    )

    class _LibSplitTab:
        url = "https://webtrade.liberator.co.th/Portfolio"

        async def evaluate(self, script, arg=None):
            return {
                "ok": True,
                "matched_phrase": None,
                "modal_excerpt": "",
                "has_error_modal": False,
                "has_login_form": False,
                "api_token": revoked_jwt,
                "kss_account_no": None,
            }

    class _KssLiveTab:
        url = "https://wme1.settrade.com/realtime/streaming7/StreamingPage.jsp"

        async def evaluate(self, script, arg=None):
            return {
                "ok": True,
                "matched_phrase": None,
                "modal_excerpt": "",
                "has_error_modal": False,
                "has_login_form": False,
                "api_token": None,
                "kss_account_no": "9000001",
            }

    lib_tab = _LibSplitTab()
    kss_tab = _KssLiveTab()
    fake_pw = MagicMock()
    fake_pw.stop = AsyncMock()

    async def _fake_connect(cdp_url, broker=None):
        page = lib_tab if str(broker).lower() in ("lib", "liberator") else kss_tab
        ctx = MagicMock()
        ctx.pages = [page]
        return fake_pw, MagicMock(), ctx

    monkeypatch.setattr(session_probe, "is_cdp_available", lambda *_a, **_kw: True)
    monkeypatch.setattr(session_probe, "get_cdp_daemon_pid", lambda _p: 4321)
    monkeypatch.setattr(session_probe, "connect_cdp", _fake_connect)
    monkeypatch.setattr(session_probe, "resolve_target_tab", AsyncMock(side_effect=lambda ctx, _p, _b: ctx.pages[0]))
    monkeypatch.setattr(session_probe, "cdp_session_status", REAL_CDP_SESSION_STATUS)
    monkeypatch.setattr(handlers, "_broker_sync_cdp", AsyncMock(return_value={"broker": "LIBERATOR"}))
    monkeypatch.setattr(handlers, "_broker_sync_orders_cdp", AsyncMock(return_value={"new_manual_count": 0}))
    monkeypatch.setattr(handlers, "_live_sbl_lots", AsyncMock(return_value=([], "live")))
    monkeypatch.setattr(
        "app.services.broker_cdp.sync_service.scrape_portfolio_from_cdp",
        AsyncMock(
            side_effect=lambda b, **_kw: {
                "broker": "KRUNGSRI" if b == "kss" else "LIBERATOR",
                "account_no": "9000001" if b == "kss" else "8000001",
                "account_type": "MARGIN" if b == "kss" else "CASH_BALANCE",
                "cash_balance": 100000.0,
                "line_available": 100000.0,
                "excess_equity": 100000.0,
                "holdings": [],
            }
        ),
    )
    monkeypatch.setattr(
        "app.services.broker_cdp.sync_service.scrape_orders_from_cdp",
        AsyncMock(
            side_effect=lambda b, **_kw: {
                "broker": "KRUNGSRI" if b == "kss" else "LIBERATOR",
                "account_no": "9000001" if b == "kss" else "8000001",
                "orders": [
                    {
                        "broker_order_no": "2001" if b == "kss" else "10797",
                        "symbol": "ADVANC" if b == "kss" else "PTT",
                        "side": "BUY",
                        "volume": 1000,
                        "matched_volume": 0,
                        "balance": 1000,
                        "price": 31.5,
                        "status": "Open(O)",
                    }
                ],
            }
        ),
    )

    class _FakeCliSvc:
        def __init__(self):
            self.replies = []
            self.pushes = []

        async def _send_reply(self, _tok, msg):
            self.replies.append(msg)

        async def push_message(self, msg, to_user_id=None):
            self.pushes.append((msg, to_user_id))
            return True

    raw_ev = {"source": {"type": "user", "userId": "U_OP"}, "replyToken": "tok-pb"}

    # 1. /cash all and /orders all stay Read-Alive
    for cmd_txt in ("/cash all", "/orders all"):
        svc = _FakeCliSvc()
        r_read = await handlers.handle(cli_parser.parse(cmd_txt), db=db_session, raw_event=raw_ev, service=svc)
        assert r_read["status"] == "CLI_SYNC"
        assert svc.pushes

    # 2. nego_mode button on /orders lib card immediately blocks Split-Brain LIB
    svc_mode = _FakeCliSvc()
    r_mode = await handlers.handle_postback(
        "action=nego_mode&broker=lib&order_no=10797&mode=lure",
        db=db_session,
        raw_event=raw_ev,
        service=svc_mode,
    )
    assert r_mode["status"] == "CLI_SESSION_DOWN"
    assert r_mode["write_revoked"] is True

    # 3. nego_menu skips Split-Brain LIB orders while keeping KSS orders
    nego_orders = await handlers._scrape_nego_orders()
    assert [o["broker"] for o in nego_orders] == ["kss"]

    # 4. Pre-existing drafts confirmed AFTER Split-Brain occurred must all fail closed
    handlers._store_draft(
        {
            "draft_id": "D-NEGO-LIB",
            "created_at": time.time(),
            "broker": "lib",
            "order_no": "10797",
            "symbol": "PTT",
            "side": "BUY",
            "volume": 1000,
            "old_price": 31.5,
            "new_price": 31.75,
            "mode": "lure",
        }
    )
    r_nego_conf = await handlers.handle_postback(
        "action=nego_confirm&draft_id=D-NEGO-LIB",
        db=db_session,
        raw_event=raw_ev,
        service=_FakeCliSvc(),
    )
    assert r_nego_conf["status"] == "NEGO_FAILED"
    assert r_nego_conf["code"] == "E_SESSION_EXPIRED"

    handlers._store_draft(
        {
            "draft_id": "D-CAN-LIB",
            "created_at": time.time(),
            "kind": "cancel",
            "broker": "lib",
            "order_no": "10797",
            "symbol": "PTT",
            "side": "BUY",
            "volume": 1000,
            "price": 31.5,
        }
    )
    r_can_conf = await handlers.handle_postback(
        "action=order_cancel_confirm&draft_id=D-CAN-LIB",
        db=db_session,
        raw_event=raw_ev,
        service=_FakeCliSvc(),
    )
    assert r_can_conf["status"] == "ORDER_CANCEL_FAILED"
    assert r_can_conf["code"] == "E_SESSION_EXPIRED"

    handlers._store_draft(
        {
            "draft_id": "D-TRD-LIB",
            "created_at": time.time(),
            "cmd": "buy",
            "side_letter": "B",
            "symbol": "PTT",
            "volume": 100,
            "price": 31.5,
            "total_thb": 3150.0,
            "broker": "lib",
            "account": "cash",
            "account_no": "8000001",
        }
    )
    svc_trd_conf = _FakeCliSvc()
    r_trd_conf = await handlers.handle_postback(
        "action=trade_draft_confirm&draft_id=D-TRD-LIB",
        db=db_session,
        raw_event=raw_ev,
        service=svc_trd_conf,
    )
    assert r_trd_conf["status"] == "TRADE_DRAFT_CONFIRMED"
    assert r_trd_conf["execution"]["success"] is False
    assert r_trd_conf["execution"]["error_code"] == "E_SESSION_EXPIRED"
    assert svc_trd_conf.replies == []  # Never sends premature 'confirmed' receipt card

    # 5. Cold _LIVENESS_CACHE after Gateway restart still blocks execute_liberator_change_js & cancel_js
    session_probe.invalidate_liveness_cache()
    snippet_spy = AsyncMock()
    monkeypatch.setattr("scripts.broker_cdp.js_runner.run_snippet", snippet_spy)
    chg_res = await order_executor.execute_liberator_change_js("10797", 31.75, volume=1000, pin="654321")
    can_res = await order_executor.execute_liberator_cancel_js("10797", pin="654321")
    assert chg_res["error_code"] == "E_SESSION_EXPIRED"
    assert can_res["error_code"] == "E_SESSION_EXPIRED"
    snippet_spy.assert_not_awaited()


@pytest.mark.asyncio
async def test_auto_nego_split_brain_sends_strictly_one_alert_without_duplicate_amend_fail_push(
    tmp_path, monkeypatch
):
    """When Auto-Nego hits LIB Split-Brain SESSION_EXPIRED, it must fire 1 Split-Brain alert via
    watchdog and NOT push a duplicate generic 'amend_fail_*' LINE error alert."""
    from app.services.broker_health_watchdog import BrokerHealthWatchdogService, broker_health_watchdog
    from app.services.nego_scheduler import NegoScheduler

    bkk = ZoneInfo("Asia/Bangkok")
    now_dt = datetime(2026, 11, 26, 15, 8, 5, tzinfo=bkk)
    monkeypatch.setattr(settings, "LIFF_ID", "2009999999-testliff")
    monkeypatch.setattr(settings, "LINE_PUSH_MODE", "all")

    local_wd = BrokerHealthWatchdogService(
        clock_fn=lambda: now_dt,
        state_path=str(tmp_path / "wd_autonego.json"),
    )
    dispatched = []

    async def _spy_dispatch(**kwargs):
        dispatched.append(kwargs)
        return {"pushed": True, "channel": "primary", "skip_reason": None}

    monkeypatch.setattr("app.services.broker_health_watchdog.notification_dispatcher.dispatch", _spy_dispatch)
    monkeypatch.setattr(
        broker_health_watchdog,
        "notify_reactive_write_revoked",
        local_wd.notify_reactive_write_revoked,
    )

    crit_spy = AsyncMock(return_value=True)
    sched = NegoScheduler(state_path=tmp_path / "nego_single_alert.json")
    monkeypatch.setattr(sched, "_notify_critical_error_once", crit_spy)
    monkeypatch.setattr(
        "app.services.nego_scheduler.probe_ready_brokers",
        AsyncMock(return_value=(["lib", "kss"], {}, [])),
    )
    monkeypatch.setattr(
        "app.services.suggest_entry_service.suggest_entry_service.check_and_notify_from_schedule",
        AsyncMock(return_value={"status": "SKIPPED", "selectable_count": 0, "selectable_tickers": []}),
    )

    async def _fake_orders(broker="all"):
        if broker == "lib":
            return {
                "brokers": {"lib": {"available": True}},
                "orders": [
                    {
                        "broker": "lib",
                        "order_no": "101",
                        "symbol": "BCH",
                        "side": "BUY",
                        "price": 11.5,
                        "balance": 1000,
                        "cancellable": True,
                    }
                ],
            }
        return {"brokers": {"kss": {"available": True}}, "orders": []}

    async def _fake_amend(**_kw):
        session_probe.mark_session_expired("lib", "OMS Unauthorized", token_hash="tok_autonego_1")
        raise trading_facade.FacadeHttpError(409, "E_SESSION_EXPIRED", "OMS Unauthorized")

    monkeypatch.setattr(trading_facade, "fetch_orders_overview", _fake_orders)
    monkeypatch.setattr(trading_facade, "execute_nego_amend", _fake_amend)

    await sched.run_window_now("w4_afternoon", source="manual", now=now_dt)
    assert len(dispatched) == 1
    assert dispatched[0]["title"] == "🟠 เซสชัน Liberator ถูกยึดสิทธิ์ส่งคำสั่งจากมือถือ"
    crit_spy.assert_not_awaited()


@pytest.mark.asyncio
async def test_watchdog_combined_kss_drop_plus_lib_split_brain_and_token_hash_backfill(
    tmp_path, monkeypatch
):
    """Covers simultaneous KSS drop + LIB Split-Brain (KSS reminds at +31m while LIB stays silent)
    and token_hash backfill when notify_reactive_write_revoked initially ran without token_hash."""
    from app.services.broker_health_watchdog import BrokerHealthWatchdogService
    from app.services.kill_switch_service import kill_switch_service

    bkk = ZoneInfo("Asia/Bangkok")
    t0 = datetime(2026, 11, 26, 10, 0, tzinfo=bkk)
    cur_box = {"now": t0}

    monkeypatch.setattr(settings, "LIFF_ID", "2009999999-testliff")
    monkeypatch.setattr(kill_switch_service, "is_active", lambda: False)

    dispatched = []

    async def _spy_dispatch(**kwargs):
        dispatched.append(kwargs)
        return {"pushed": True, "channel": "primary", "skip_reason": None}

    monkeypatch.setattr("app.services.broker_health_watchdog.notification_dispatcher.dispatch", _spy_dispatch)

    probes = {
        "kss": {"state": "SESSION_EXPIRED", "daemon_up": True, "drop_reason": "KSS timeout"},
        "lib": {
            "state": "SESSION_EXPIRED",
            "daemon_up": True,
            "write_revoked": True,
            "read_alive": True,
            "token_hash": "tok_combo_01",
            "drop_reason": "OMS Unauthorized",
        },
    }

    async def _fake_probe(broker, purpose=None, active_check=False):
        return dict(probes[broker])

    monkeypatch.setattr("app.services.broker_health_watchdog.session_probe.cdp_session_status", _fake_probe)

    svc = BrokerHealthWatchdogService(
        clock_fn=lambda: cur_box["now"],
        state_path=str(tmp_path / "wd_combo.json"),
        reminder_sec=1800,
    )

    # 1. Simultaneous KSS full drop + LIB Split-Brain -> 1 combined alert with reclaim CTA
    r1 = await svc.check_now(now=t0)
    assert r1["notified"] is True
    assert r1["dropped"] == ["kss", "lib"]
    assert len(dispatched) == 1
    assert dispatched[0]["action_label"] == "🔑 ขอ OTP ดึงสิทธิ์กลับ"

    # 2. +31m -> KSS sends 1 reminder, LIB stays reminder-suppressed
    cur_box["now"] = datetime(2026, 11, 26, 10, 31, tzinfo=bkk)
    r2 = await svc.check_now(now=cur_box["now"])
    assert r2["notified"] is True
    assert r2["reminder"] is True
    assert r2["dropped"] == ["kss"]
    assert len(dispatched) == 2
    assert "(KSS)" in dispatched[1]["title"]

    # 3. Reactive LIB notification for same token is still deduped
    r3 = await svc.notify_reactive_write_revoked("lib", token_hash="tok_combo_01", reason="OMS Unauthorized")
    assert r3["notified"] is False
    assert len(dispatched) == 2

    # 4. Token-hash backfill: reactive call without token_hash -> check_now backfills hash_A -> brand-new hash_B alerts!
    svc2 = BrokerHealthWatchdogService(
        clock_fn=lambda: cur_box["now"],
        state_path=str(tmp_path / "wd_backfill.json"),
        reminder_sec=1800,
    )
    probes["kss"] = {"state": "AUTHENTICATED", "daemon_up": True}
    probes["lib"]["token_hash"] = "hash_A"

    r_no_hash = await svc2.notify_reactive_write_revoked("lib", token_hash=None, reason="OMS Unauthorized")
    assert r_no_hash["notified"] is True
    assert len(dispatched) == 3

    cur_box["now"] = datetime(2026, 11, 26, 10, 36, tzinfo=bkk)
    await svc2.check_now(now=cur_box["now"])
    assert len(dispatched) == 3  # no duplicate alert

    # Operator reclaims hash_B and Mobile immediately steals hash_B before next check_now()
    r_new_hash = await svc2.notify_reactive_write_revoked("lib", token_hash="hash_B", reason="OMS Unauthorized")
    assert r_new_hash["notified"] is True
    assert len(dispatched) == 4



