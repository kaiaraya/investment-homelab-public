# -*- coding: utf-8 -*-
"""Comprehensive unit & API tests for Deposit QR & Withdraw eService (KSS + Liberator).

Strictly mocked CDP/page fixtures — NEVER touches live broker tabs or submits real funds.
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any, Callable, Dict, List, Optional

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.v1.endpoints import miniapp as miniapp_ep
from app.main import app
from app.services import pin_guard
from app.services.broker_cdp import funds_service
from app.services.broker_cdp.manager import lock_for
from scripts.broker_cdp import client as cdp_client
from scripts.broker_cdp import probe_eservice_funds

import base64

FAKE_QR_PNG_URI = "data:image/png;base64," + ("A" * 160)


def _make_test_jwt() -> str:
    def _b64(obj: Dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
    return ".".join([
        _b64({"alg": "HS256", "typ": "JWT"}),
        _b64({"session_id": "ses_test", "exp": 9999999999}),
        "c2lnbmF0dXJlX3Rlc3Q",
    ])


FAKE_JWT = _make_test_jwt()


# --------------------------------------------------------------------------- #
# Lightweight Mock Playwright / CDP Objects
# --------------------------------------------------------------------------- #
class FakeFrame:
    def __init__(
        self,
        url: str,
        *,
        for_margin_value: str = "**2495|M||Credit_Balance|Credit_Balance|***4959",
        step2_dom: Optional[Dict[str, Any]] = None,
        post_submit_text: str = "บันทึกข้อมูลเรียบร้อย เลขที่อ้างอิง WD20261202001",
        post_submit_dialog: Optional[str] = None,
        parent_page: Optional["FakePage"] = None,
    ):
        self.url = url
        self.for_margin_value = for_margin_value
        self.step2_dom = step2_dom or {
            "disp_for_account": "**2495 / Credit_Balance",
            "for_account_hidden": "**2495|M||Credit_Balance|Credit_Balance|***4959",
            "account_header": "***4959 - Credit_Balance",
            "balance_text": (
                "ยอดเงินที่สามารถถอนได้ (EE) : 108,432.89 บาท (ข้อมูล ณ ต้นวันที่ 02/12/2026) "
                "เงินสดคงเหลือ (Cash Balance) : 374,960.89 บาท"
            ),
            "tran_dates": ["04/12/2026", "08/12/2026"],
            "bank_rows": [
                ["ชื่อบัญชี", "นายสมชาย ทดสอบ"],
                ["ธนาคาร", "ธนาคารกรุงเทพ จำกัด (มหาชน)"],
                ["ประเภทบัญชี", "บัญชีสะสมทรัพย์"],
                ["เลขที่บัญชี", "123-4-564473"],
                ["PIN *", ""],
            ],
        }
        self.post_submit_text = post_submit_text
        self.post_submit_dialog = post_submit_dialog
        self.parent_page = parent_page
        self.actions: List[tuple] = []
        self.submitted = False

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if "#for_margin" in script:
            return self.for_margin_value
        if "dispForAccount" in script:
            return dict(self.step2_dom)
        if "document.body" in script:
            return self.post_submit_text if self.submitted else ""
        return {}

    async def check(self, selector: str) -> None:
        self.actions.append(("check", selector))

    async def select_option(self, selector: str, value: str) -> None:
        self.actions.append(("select_option", selector, value))

    async def fill(self, selector: str, value: str) -> None:
        self.actions.append(("fill", selector, value))

    async def click(self, selector: str) -> None:
        self.actions.append(("click", selector))
        if "_start" in self.url.lower():
            self.url = "https://www.krungsrisecurities.com/th/asp/TH/EForm/CSTransfer_Withdrawal.aspx"
        else:
            self.submitted = True
            self.url = "https://www.krungsrisecurities.com/th/asp/TH/EForm/do_add_fund_withdraw.aspx"
            if self.post_submit_dialog and self.parent_page is not None:
                await self.parent_page._emit_dialog(self.post_submit_dialog)


class FakeDialog:
    def __init__(self, message: str):
        self.message = message
        self.accepted = False

    async def accept(self) -> None:
        self.accepted = True


class FakePage:
    def __init__(
        self,
        *,
        url: str = "about:blank",
        goto_handler: Optional[Callable[["FakePage", str], None]] = None,
        eval_handler: Optional[Callable[[str, Any], Any]] = None,
        frames: Optional[List[FakeFrame]] = None,
    ):
        self.url = url
        self._goto_handler = goto_handler
        self._eval_handler = eval_handler
        self.frames: List[FakeFrame] = frames or []
        for fr in self.frames:
            fr.parent_page = self
        self.clicked: List[str] = []
        self.waited: List[str] = []
        self._closed = False
        self._listeners: Dict[str, List[Callable]] = {}

    def on(self, event: str, cb: Callable) -> None:
        self._listeners.setdefault(event, []).append(cb)

    def remove_listener(self, event: str, cb: Callable) -> None:
        if event in self._listeners and cb in self._listeners[event]:
            self._listeners[event].remove(cb)

    async def _emit_dialog(self, msg: str) -> None:
        dlg = FakeDialog(msg)
        for cb in list(self._listeners.get("dialog", [])):
            res = cb(dlg)
            if hasattr(res, "__await__"):
                await res

    async def goto(self, url: str, **_kwargs: Any) -> None:
        self.url = url
        if self._goto_handler is not None:
            self._goto_handler(self, url)

    async def wait_for_load_state(self, state: str, **_kwargs: Any) -> None:
        self.waited.append(f"load:{state}")

    async def wait_for_selector(self, selector: str, **_kwargs: Any) -> None:
        self.waited.append(f"sel:{selector}")

    async def click(self, selector: str) -> None:
        self.clicked.append(selector)

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if self._eval_handler is not None:
            return self._eval_handler(script, arg)
        return ""

    def is_closed(self) -> bool:
        return self._closed

    async def close(self) -> None:
        self._closed = True


class FakeContext:
    def __init__(self, *, pages: Optional[List[FakePage]] = None, cookies: Optional[List[Dict[str, Any]]] = None):
        self.pages: List[FakePage] = list(pages or [])
        self._cookies = list(cookies or [])
        self._listeners: Dict[str, List[Callable]] = {}

    def on(self, event: str, cb: Callable) -> None:
        self._listeners.setdefault(event, []).append(cb)

    def remove_listener(self, event: str, cb: Callable) -> None:
        if event in self._listeners and cb in self._listeners[event]:
            self._listeners[event].remove(cb)

    async def cookies(self, _urls: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        return list(self._cookies)


# --------------------------------------------------------------------------- #
# Autouse test isolation fixture
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def _isolate_funds_env(monkeypatch, tmp_path):
    funds_service.clear_funds_cache()
    monkeypatch.setattr(funds_service, "IDEMPOTENCY_STORE_PATH", tmp_path / "funds_idempotency.json")
    monkeypatch.setattr(funds_service, "AUDIT_LOG_PATH", tmp_path / "funds_audit.jsonl")
    monkeypatch.setattr(funds_service, "LIBERATOR_ESERVICE_FORM_PROBED", False)
    monkeypatch.setattr(funds_service.settings, "DRY_RUN_MODE", True)
    monkeypatch.setattr(funds_service.settings, "KRUNGSRI_PIN", "")
    monkeypatch.setattr(funds_service.settings, "STREAMING_ACCOUNT_NO_MARGIN", "9000001")
    monkeypatch.setattr(funds_service.settings, "LIBERATOR_ACCOUNT_NO", "9012345")
    monkeypatch.setattr(pin_guard.settings, "PIN_GUARD_STATE_PATH", str(tmp_path / "pin_guard.json"))
    monkeypatch.setattr(pin_guard.settings, "PIN_GUARD_ENABLED", True)
    monkeypatch.setattr(miniapp_ep.settings, "MINIAPP_DEV_BYPASS_LOCAL", True)
    monkeypatch.setattr(miniapp_ep.settings, "LINE_ADMIN_USER_ID", "U_ADMIN_TEST")
    miniapp_ep._TOKEN_CACHE.clear()
    yield
    funds_service.clear_funds_cache()


def _patch_cdp(monkeypatch, ctx: FakeContext, page: FakePage, counter: Optional[List[int]] = None):
    monkeypatch.setattr(funds_service, "is_cdp_available", lambda _url: True)

    @asynccontextmanager
    async def _fake_open(broker: str, port: Optional[int] = None):
        if counter is not None:
            counter.append(1)
        yield ctx, page

    monkeypatch.setattr(funds_service, "open_temp_cdp_page", _fake_open)


# --------------------------------------------------------------------------- #
# 1. KSS QuickDeposit Static QR + Swapped #lblRef2 / #lblRef1 Quirk
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_kss_quick_deposit_qr_extraction_swapped_ids_cache_and_audit(monkeypatch, tmp_path):
    open_calls: List[int] = []
    raw_citizen_id = "1100200305286"

    def _goto(pg: FakePage, _url: str):
        pg.url = "https://www.krungsrisecurities.com/eservice/SSOWeb/QuickDeposit.aspx"

    def _eval(script: str, _arg: Any):
        if "rptPayment_ctl02_btnPayment" in script:
            return {"found": True, "id": "rptPayment_ctl02_btnPayment", "row_text": "Credit Balance 900000-1"}
        if "#imgQrCode" in script:
            return {
                "qr_src": FAKE_QR_PNG_URI,
                "lblSelectAccType": "900000-1",
                # SWAPPED-ID QUIRK verified on KSS: #lblRef2 holds visible REF 1; #lblRef1 holds REF 2
                "lblRef2": "REF 1 : 900000-1",
                "lblRef1": f"REF 2 : {raw_citizen_id}",
            }
        return "QuickDeposit"

    page = FakePage(goto_handler=_goto, eval_handler=_eval)
    _patch_cdp(monkeypatch, FakeContext(), page, counter=open_calls)

    res1 = await funds_service.get_kss_deposit_qr(force_refresh=False)
    assert res1["ok"] is True
    assert res1["broker"] == "kss"
    assert res1["account"] == "margin"
    assert res1["mode"] == "static_qr"
    assert res1["qr_image_data_uri"] == FAKE_QR_PNG_URI
    assert res1["ref1"] == "900000-1"
    assert res1["ref2"] == raw_citizen_id
    assert res1["ref2_masked"] == "*********5286"
    assert res1["cached"] is False
    # Never click #btn_Download
    assert "#rptPayment_ctl02_btnPayment" in page.clicked
    assert "#btn_Download" not in page.clicked
    assert len(open_calls) == 1

    # Second call uses 5-min cache without touching CDP
    res2 = await funds_service.get_kss_deposit_qr(force_refresh=False)
    assert res2["ok"] is True
    assert res2["cached"] is True
    assert len(open_calls) == 1

    # force_refresh bypasses cache
    res3 = await funds_service.get_kss_deposit_qr(force_refresh=True)
    assert res3["ok"] is True
    assert res3["cached"] is False
    assert len(open_calls) == 2

    # Audit log MUST NOT contain raw citizen ID or base64 QR payload
    audit_raw = (tmp_path / "funds_audit.jsonl").read_text(encoding="utf-8")
    assert raw_citizen_id not in audit_raw
    assert "AAAA" * 10 not in audit_raw
    assert "*********5286" in audit_raw


@pytest.mark.asyncio
async def test_kss_quick_deposit_session_expired(monkeypatch):
    def _goto(pg: FakePage, _url: str):
        pg.url = "https://www.krungsrisecurities.com/th/login.aspx"

    page = FakePage(goto_handler=_goto, eval_handler=lambda _s, _a: "กรุณาเข้าสู่ระบบ")
    _patch_cdp(monkeypatch, FakeContext(), page)

    res = await funds_service.get_kss_deposit_qr(force_refresh=True)
    assert res["ok"] is False
    assert res["error_code"] == "SESSION_EXPIRED"


# --------------------------------------------------------------------------- #
# 2. KSS Withdraw ATS — Credit Balance Guard, DRY_RUN, PIN Guard, Idempotency
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_kss_withdraw_aborts_on_cash_balance_mismatch(monkeypatch):
    bad_frame = FakeFrame(
        "https://www.krungsrisecurities.com/th/asp/TH/EForm/CSTransfer_Withdrawal_ATS_Start.aspx",
        step2_dom={
            "disp_for_account": "**2495 / Cash_Balance",
            "for_account_hidden": "**2495|C|CB|Cash Balance|Cash_Balance|***4952",
            "account_header": "***4952 - Cash_Balance",
            "balance_text": "ยอดเงินคงเหลือที่สามารถถอนได้ : 50,000.00 บาท",
            "tran_dates": ["04/12/2026"],
            "bank_rows": [],
        },
    )
    page = FakePage(frames=[bad_frame])
    _patch_cdp(monkeypatch, FakeContext(), page)
    monkeypatch.setattr(funds_service.settings, "DRY_RUN_MODE", False)
    monkeypatch.setattr(funds_service.settings, "KRUNGSRI_PIN", "909090")

    res = await funds_service.execute_kss_withdraw(
        amount=5000.0,
        amt_mode="AMT",
        tran_date="04/12/2026",
        idempotency_key="wd-mismatch-001",
        confirm=True,
    )
    assert res["ok"] is False
    assert res["error_code"] == "ACCOUNT_MISMATCH"
    assert res["submitted"] is False
    assert not any(a[0] == "fill" and a[1] == "#pin" for a in bad_frame.actions)
    assert bad_frame.submitted is False


@pytest.mark.asyncio
async def test_kss_withdraw_preview_balances_and_margin_warning(monkeypatch):
    frame = FakeFrame(
        "https://www.krungsrisecurities.com/th/asp/TH/EForm/CSTransfer_Withdrawal_ATS_Start.aspx",
        step2_dom={
            "disp_for_account": "**2495 / Credit_Balance",
            "for_account_hidden": "**2495|M||Credit_Balance|Credit_Balance|***4959",
            "account_header": "***4959 - Credit_Balance",
            "balance_text": (
                "ยอดเงินที่สามารถถอนได้ (EE) : 200,000.00 บาท (ข้อมูล ณ ต้นวันที่ 02/12/2026) "
                "เงินสดคงเหลือ (Cash Balance) : 50,000.00 บาท"
            ),
            "tran_dates": ["04/12/2026", "08/12/2026"],
            "bank_rows": [
                ["ชื่อบัญชี", "นายความลับ มากมาก"],
                ["ธนาคาร", "ธนาคารกรุงเทพ จำกัด (มหาชน)"],
                ["ประเภทบัญชี", "บัญชีสะสมทรัพย์"],
                ["เลขที่บัญชี", "123-4-564473"],
            ],
        },
    )
    page = FakePage(frames=[frame])
    _patch_cdp(monkeypatch, FakeContext(), page)

    # Exceeding Cash Balance (50k) but within EE (200k) warns about margin interest
    prev = await funds_service.preview_kss_withdraw(amount=80000.0, amt_mode="AMT", tran_date="04/12/2026")
    assert prev["ok"] is True
    assert prev["withdrawable_ee_thb"] == 200000.0
    assert prev["cash_balance_thb"] == 50000.0
    assert prev["balance_as_of"] == "02/12/2026"
    assert prev["bank_display"] == "ธนาคารกรุงเทพ จำกัด (มหาชน) · ******4473"
    assert prev["margin_interest_warning"] is not None
    assert "ความลับ" not in json.dumps(prev, ensure_ascii=False)

    # Exceeding EE rejected
    too_high = await funds_service.preview_kss_withdraw(amount=250000.0, amt_mode="AMT", tran_date="04/12/2026")
    assert too_high["ok"] is False
    assert too_high["error_code"] == "EXCEEDS_WITHDRAWABLE"

    # Invalid tran_date rejected
    bad_date = await funds_service.preview_kss_withdraw(amount=10000.0, amt_mode="AMT", tran_date="99/99/2099")
    assert bad_date["ok"] is False
    assert bad_date["error_code"] == "INVALID_TRAN_DATE"


@pytest.mark.asyncio
async def test_kss_withdraw_dry_run_idempotency_replay_and_audit(monkeypatch, tmp_path):
    open_calls: List[int] = []
    frame = FakeFrame(
        "https://www.krungsrisecurities.com/th/asp/TH/EForm/CSTransfer_Withdrawal_ATS_Start.aspx",
    )
    page = FakePage(frames=[frame])
    _patch_cdp(monkeypatch, FakeContext(), page, counter=open_calls)
    monkeypatch.setattr(funds_service.settings, "DRY_RUN_MODE", True)

    r1 = await funds_service.execute_kss_withdraw(
        amount=10000.0,
        amt_mode="AMT",
        tran_date="04/12/2026",
        idempotency_key="wd-kss-dry-001",
        confirm=True,
    )
    assert r1["ok"] is True
    assert r1["status"] == "DRY_RUN"
    assert r1["submitted"] is False
    assert r1["dry_run"] is True
    assert r1["idempotent_replay"] is False
    assert frame.submitted is False
    assert not any(a[0] == "fill" and a[1] == "#pin" for a in frame.actions)
    assert len(open_calls) == 1

    # Replay with same idempotency_key returns prior result without re-opening CDP
    r2 = await funds_service.execute_kss_withdraw(
        amount=10000.0,
        amt_mode="AMT",
        tran_date="04/12/2026",
        idempotency_key="wd-kss-dry-001",
        confirm=True,
    )
    assert r2["ok"] is True
    assert r2["status"] == "DRY_RUN"
    assert r2["idempotent_replay"] is True
    assert len(open_calls) == 1

    audit_lines = [
        json.loads(line)
        for line in (tmp_path / "funds_audit.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(audit_lines) == 2
    assert audit_lines[0]["idempotent_replay"] is False
    assert audit_lines[1]["idempotent_replay"] is True


@pytest.mark.asyncio
async def test_kss_withdraw_live_pin_guard_and_pin_redaction(monkeypatch, tmp_path):
    secret_pin = "808080"
    monkeypatch.setattr(funds_service.settings, "DRY_RUN_MODE", False)

    # Missing PIN rejected before opening CDP
    open_calls: List[int] = []
    frame_ok = FakeFrame(
        "https://www.krungsrisecurities.com/th/asp/TH/EForm/CSTransfer_Withdrawal_ATS_Start.aspx",
    )
    _patch_cdp(monkeypatch, FakeContext(), FakePage(frames=[frame_ok]), counter=open_calls)

    no_pin = await funds_service.execute_kss_withdraw(
        amount=5000.0, amt_mode="AMT", tran_date="04/12/2026",
        idempotency_key="wd-nopin-1", confirm=True,
    )
    assert no_pin["ok"] is False
    assert no_pin["error_code"] == "PIN_NOT_CONFIGURED"
    assert len(open_calls) == 0

    # Live submit with configured PIN succeeds & never leaks PIN to audit/response
    monkeypatch.setattr(funds_service.settings, "KRUNGSRI_PIN", secret_pin)
    ok_res = await funds_service.execute_kss_withdraw(
        amount=5000.0, amt_mode="AMT", tran_date="04/12/2026",
        idempotency_key="wd-live-ok-1", confirm=True,
    )
    assert ok_res["ok"] is True
    assert ok_res["status"] == "SUBMITTED"
    assert ok_res["submitted"] is True
    assert ok_res["reference_no"] == "WD20261202001"
    assert ("fill", "#pin", secret_pin) in frame_ok.actions
    assert ("fill", "#withdraw_amount", "5000.00") in frame_ok.actions
    assert secret_pin not in json.dumps(ok_res, ensure_ascii=False)
    assert secret_pin not in (tmp_path / "funds_audit.jsonl").read_text(encoding="utf-8")

    # PIN rejection triggers pin_guard quarantine, blocking subsequent call before CDP
    frame_bad_pin = FakeFrame(
        "https://www.krungsrisecurities.com/th/asp/TH/EForm/CSTransfer_Withdrawal_ATS_Start.aspx",
        post_submit_text="รหัส PIN ไม่ถูกต้อง",
        post_submit_dialog="Invalid PIN",
    )
    _patch_cdp(monkeypatch, FakeContext(), FakePage(frames=[frame_bad_pin]), counter=open_calls)
    bad_pin = await funds_service.execute_kss_withdraw(
        amount=5000.0, amt_mode="AMT", tran_date="04/12/2026",
        idempotency_key="wd-live-badpin-1", confirm=True,
    )
    assert bad_pin["ok"] is False
    assert bad_pin["error_code"] == pin_guard.E_PIN_REJECTED

    calls_before_guard = len(open_calls)
    blocked = await funds_service.execute_kss_withdraw(
        amount=5000.0, amt_mode="AMT", tran_date="04/12/2026",
        idempotency_key="wd-live-after-guard-2", confirm=True,
    )
    assert blocked["ok"] is False
    assert blocked["error_code"] == pin_guard.E_PIN_GUARD
    assert len(open_calls) == calls_before_guard
    assert secret_pin not in (tmp_path / "funds_audit.jsonl").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_kss_withdraw_unconfirmed_response_anti_mock(monkeypatch):
    monkeypatch.setattr(funds_service.settings, "DRY_RUN_MODE", False)
    monkeypatch.setattr(funds_service.settings, "KRUNGSRI_PIN", "707070")
    frame_ambig = FakeFrame(
        "https://www.krungsrisecurities.com/th/asp/TH/EForm/CSTransfer_Withdrawal_ATS_Start.aspx",
        post_submit_text="",
    )
    _patch_cdp(monkeypatch, FakeContext(), FakePage(frames=[frame_ambig]))

    res = await funds_service.execute_kss_withdraw(
        amount=1000.0, amt_mode="AMT", tran_date="04/12/2026",
        idempotency_key="wd-unconf-1", confirm=True,
    )
    assert res["ok"] is False
    assert res["status"] == "UNCONFIRMED"
    assert res["error_code"] == "UNCONFIRMED"
    assert res["reference_no"] is None


# --------------------------------------------------------------------------- #
# 3. Liberator eService — OUT_OF_HOURS, SESSION_EXPIRED, PENDING_PROBE, Rules
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_liberator_out_of_hours_and_no_jwt_leakage(monkeypatch, tmp_path):
    def _goto_ooh(pg: FakePage, _url: str):
        pg.url = "https://alternative.liberator.co.th/eservice/OutOfTime"

    page = FakePage(goto_handler=_goto_ooh, eval_handler=lambda _s, _a: "ขณะนี้อยู่นอกเวลาทำการ")
    ctx = FakeContext(
        cookies=[{"name": "api-token", "domain": "webtrade.liberator.co.th", "value": FAKE_JWT}]
    )
    _patch_cdp(monkeypatch, ctx, page)

    st = await funds_service.get_liberator_funds_status(force_refresh=True)
    assert st["session_status"] == "OUT_OF_HOURS"
    assert st["error_code"] == "OUT_OF_HOURS"
    assert st["withdraw"]["withdrawable_thb"] is None  # Anti-Mock

    qr = await funds_service.generate_liberator_deposit_qr(25000.0)
    assert qr["ok"] is False
    assert qr["error_code"] == "OUT_OF_HOURS"

    audit_raw = (tmp_path / "funds_audit.jsonl").read_text(encoding="utf-8")
    assert FAKE_JWT not in audit_raw
    assert FAKE_JWT not in json.dumps(qr)


@pytest.mark.asyncio
async def test_liberator_session_expired(monkeypatch):
    def _goto_unauth(pg: FakePage, _url: str):
        pg.url = "https://alternative.liberator.co.th/EService/Unauthorized"

    page = FakePage(goto_handler=_goto_unauth, eval_handler=lambda _s, _a: "กรุณา Login ก่อนเข้าใช้งาน")
    ctx = FakeContext(
        cookies=[{"name": "api-token", "domain": "webtrade.liberator.co.th", "value": FAKE_JWT}]
    )
    _patch_cdp(monkeypatch, ctx, page)

    st = await funds_service.get_liberator_funds_status(force_refresh=True)
    assert st["session_status"] == "SESSION_EXPIRED"
    assert st["error_code"] == "SESSION_EXPIRED"

    qr = await funds_service.generate_liberator_deposit_qr(10000.0)
    assert qr["ok"] is False
    assert qr["error_code"] == "SESSION_EXPIRED"


@pytest.mark.asyncio
async def test_liberator_pending_probe_deposit_max_and_withdraw_min_rules(monkeypatch):
    # Max 2,000,000 validation (before touching CDP)
    for bad_amt in (None, 0, -500, 2_000_000.01):
        res = await funds_service.generate_liberator_deposit_qr(bad_amt)
        assert res["ok"] is False
        assert res["error_code"] == "INVALID_AMOUNT"

    # Min 3,000 validation unless withdraw_all=True
    low_wd = await funds_service.preview_liberator_withdraw(amount=2999.99, withdraw_all=False)
    assert low_wd["ok"] is False
    assert low_wd["error_code"] == "MIN_WITHDRAW_NOT_MET"

    # Live READY page while LIBERATOR_ESERVICE_FORM_PROBED=False
    def _goto_ready(pg: FakePage, url: str):
        pg.url = url.split("?", 1)[0]

    page = FakePage(goto_handler=_goto_ready, eval_handler=lambda _s, _a: "Deposit / Withdraw Form")
    ctx = FakeContext(
        cookies=[{"name": "api-token", "domain": "webtrade.liberator.co.th", "value": FAKE_JWT}]
    )
    _patch_cdp(monkeypatch, ctx, page)

    qr = await funds_service.generate_liberator_deposit_qr(50000.0)
    assert qr["ok"] is False
    assert qr["error_code"] == "PENDING_BUSINESS_HOURS_PROBE"

    # withdraw_all=True bypasses min 3,000 rule
    prev_all = await funds_service.preview_liberator_withdraw(amount=None, withdraw_all=True)
    assert prev_all["ok"] is True
    assert prev_all["withdraw_all"] is True
    assert prev_all["form_probed"] is False

    # DRY_RUN execute passes cleanly
    exec_dry = await funds_service.execute_liberator_withdraw(
        amount=5000.0, withdraw_all=False, idempotency_key="lib-dry-001", confirm=True, dry_run=True,
    )
    assert exec_dry["ok"] is True
    assert exec_dry["status"] == "DRY_RUN"
    assert exec_dry["submitted"] is False

    # LIVE execute while form not probed returns honest PENDING_BUSINESS_HOURS_PROBE
    exec_live = await funds_service.execute_liberator_withdraw(
        amount=5000.0, withdraw_all=False, idempotency_key="lib-live-001", confirm=True, dry_run=False,
    )
    assert exec_live["ok"] is False
    assert exec_live["error_code"] == "PENDING_BUSINESS_HOURS_PROBE"
    assert exec_live["submitted"] is False


# --------------------------------------------------------------------------- #
# 4. Disjoint Locks & Non-Destructive Temp Page Lifecycle
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_eservice_locks_are_disjoint_and_temp_page_only_closes_self(monkeypatch):
    assert lock_for("kss", "eservice") is not lock_for("kss", "streaming")
    assert lock_for("liberator", "eservice") is not lock_for("liberator", "trade")
    assert lock_for("liberator", "eservice") is not lock_for("liberator", "portfolio")

    existing_tab = FakePage(url="https://www.krungsrisecurities.com/streamingpage")
    temp_tab = FakePage(url="about:blank")
    browser_closed = False
    pw_stopped = False

    class _FakeBrowser:
        async def close(self):
            nonlocal browser_closed
            browser_closed = True

    class _FakePw:
        async def stop(self):
            nonlocal pw_stopped
            pw_stopped = True

    class _FakeCtx(FakeContext):
        async def new_page(self):
            self.pages.append(temp_tab)
            return temp_tab

    fake_ctx = _FakeCtx(pages=[existing_tab])

    async def _fake_connect(_url: str, broker: str = ""):
        return _FakePw(), _FakeBrowser(), fake_ctx

    monkeypatch.setattr(cdp_client, "connect_cdp", _fake_connect)

    async with cdp_client.open_temp_cdp_page("kss") as (ctx, pg):
        assert ctx is fake_ctx
        assert pg is temp_tab

    assert temp_tab.is_closed() is True
    assert existing_tab.is_closed() is False
    assert browser_closed is False
    assert pw_stopped is True


# --------------------------------------------------------------------------- #
# 5. MiniApp FastAPI Routes (/funds/* & Locked Trade Route Enforcement)
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_miniapp_funds_endpoints_and_locked_trade_routing(monkeypatch):
    monkeypatch.setattr(funds_service, "is_cdp_available", lambda _url: False)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # GET /funds/status exact schema
        r_st = await client.get("/api/v1/miniapp/funds/status?refresh=true")
        assert r_st.status_code == 200
        body = r_st.json()
        assert body["ok"] is True
        assert body["routing_locked"] is True
        assert isinstance(body["dry_run_mode"], bool)
        assert set(body["accounts"].keys()) == {"lib", "kss"}
        for key in ("lib", "kss"):
            acct = body["accounts"][key]
            for req_field in (
                "broker", "account", "side_role", "label", "account_no_masked",
                "session_status", "form_probed", "deposit", "withdraw",
                "error_code", "error", "as_of",
            ):
                assert req_field in acct

        # POST /funds/deposit-qr
        r_qr = await client.post("/api/v1/miniapp/funds/deposit-qr", json={"broker": "lib", "amount": 5_000_000})
        assert r_qr.status_code == 200
        assert r_qr.json()["ok"] is False
        assert r_qr.json()["error_code"] == "INVALID_AMOUNT"

        # POST /funds/withdraw/preview
        r_prev = await client.post("/api/v1/miniapp/funds/withdraw/preview", json={"broker": "lib", "amount": 1000})
        assert r_prev.status_code == 200
        assert r_prev.json()["ok"] is False
        assert r_prev.json()["error_code"] == "MIN_WITHDRAW_NOT_MET"

        # POST /funds/withdraw/execute rejects confirm != True with HTTP 400
        r_no_confirm = await client.post(
            "/api/v1/miniapp/funds/withdraw/execute",
            json={"broker": "kss", "amount": 5000, "idempotency_key": "k-1", "confirm": False},
        )
        assert r_no_confirm.status_code == 400
        assert r_no_confirm.json()["detail"]["code"] == "CONFIRM_REQUIRED"

        # POST /funds/withdraw/execute rejects blank idempotency_key with HTTP 400
        r_blank_key = await client.post(
            "/api/v1/miniapp/funds/withdraw/execute",
            json={"broker": "kss", "amount": 5000, "idempotency_key": "   ", "confirm": True},
        )
        assert r_blank_key.status_code == 400
        assert r_blank_key.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"

        # Trade preview & execute enforce locked routing (HTTP 400 on mismatch)
        r_bad_buy = await client.post(
            "/api/v1/miniapp/trade/preview",
            json={"side": "buy", "symbol": "PTT", "broker": "kss", "account": "cash", "volume": 100, "price": 34.0},
        )
        assert r_bad_buy.status_code == 400
        assert r_bad_buy.json()["detail"]["code"] == "E_ROUTING_LOCKED"

        r_bad_short = await client.post(
            "/api/v1/miniapp/trade/execute",
            json={
                "side": "short", "symbol": "PTT", "broker": "lib", "account": "cash",
                "volume": 100, "price": 34.0, "idempotency_key": "bad-route-001",
            },
        )
        assert r_bad_short.status_code == 400
        assert r_bad_short.json()["detail"]["code"] == "E_ROUTING_LOCKED"


# --------------------------------------------------------------------------- #
# 6. Probe CLI Redaction Guard
# --------------------------------------------------------------------------- #
def test_probe_eservice_funds_redaction_strips_secrets():
    url_out = probe_eservice_funds.redact_url(
        f"https://alternative.liberator.co.th/eservice/deposit?token={FAKE_JWT}&lang=th&theme=dark"
    )
    assert FAKE_JWT not in url_out
    assert "token=<REDACTED>" in url_out
    assert "lang=th" in url_out

    txt_out = probe_eservice_funds.sanitize_text(
        f"Bearer {FAKE_JWT} CID 1-1002-00305-28-6 qr={FAKE_QR_PNG_URI}"
    )
    assert FAKE_JWT not in txt_out
    assert "1-1002-00305-28-6" not in txt_out
    assert "AAAA" * 10 not in txt_out
