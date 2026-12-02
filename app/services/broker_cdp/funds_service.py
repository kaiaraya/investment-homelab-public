# -*- coding: utf-8 -*-
"""Deposit QR & Withdraw eService orchestration for Liberator (Cash) and Krungsri (Credit Balance).

Strictly enforces:
- Broker isolation: KSS (`kss:margin`, CDP 9333) and Liberator (`lib:cash`, CDP 9334)
  keep completely separate selectors, URLs, locks, and validation rules.
- Non-destructive CDP usage: always opens a temporary tab (`open_temp_cdp_page`), closes
  ONLY that temporary tab in `finally:`, never closes existing tabs/browsers, never
  triggers login or SMS OTP (Invariant 9).
- Disjoint locking: acquires ``lock_for(broker, "eservice")`` only — NEVER acquires
  the ``"streaming"`` or ``"trade"`` lock.
- Anti-Mock honesty: never fabricates QR images, withdrawable balances, or withdrawal
  confirmation reference IDs.
- Zero secret leakage: never writes raw PINs, JWTs, cookies, passwords, full citizen IDs,
  or base64 QR images into logs, JSONL audit files, idempotency records, or error traces.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from app.core.config import settings
from app.services import pin_guard
from app.services.broker_cdp.manager import lock_for
from scripts.broker_cdp.client import cdp_url_for, is_cdp_available, open_temp_cdp_page

logger = logging.getLogger("broker_cdp_funds_service")

# --------------------------------------------------------------------------- #
# Configuration & Constants
# --------------------------------------------------------------------------- #
#: Flip to True only after live business-hours probe (Mon-Fri 08:30-16:45 ICT) captures
#: verified Liberator /eservice/deposit & /eservice/withdraw form selectors/endpoints.
LIBERATOR_ESERVICE_FORM_PROBED: bool = False

LIBERATOR_DEPOSIT_MAX_THB: float = 2_000_000.0
LIBERATOR_WITHDRAW_MIN_THB: float = 3_000.0

KSS_QUICK_DEPOSIT_SSO_URL = (
    "https://www.krungsrisecurities.com/th/main/Open_KSS.aspx"
    "?directpage=sso_quick_deposit&channel=web&lang=th"
)
KSS_WITHDRAW_ATS_URL = (
    "https://www.krungsrisecurities.com/th/asset-management/withdrawal-ats-system.aspx"
)

LIBERATOR_CONFIG_URL = "https://webtrade.liberator.co.th/va/config"
LIBERATOR_ESERVICE_DEPOSIT_FALLBACK = "https://alternative.liberator.co.th/eservice/deposit"
LIBERATOR_ESERVICE_WITHDRAW_FALLBACK = "https://alternative.liberator.co.th/eservice/withdraw"

CACHE_TTL_SECONDS: float = 300.0        # 5-minute in-memory cache for KSS QR & status
IDEMPOTENCY_TTL_SECONDS: float = 900.0  # 15-minute TTL for withdraw execute idempotency

IDEMPOTENCY_STORE_PATH: Path = Path("data/funds_idempotency.json")
AUDIT_LOG_PATH: Path = Path("data/funds_audit.jsonl")

# Module locks (threading locks for local file I/O + in-memory cache)
_CACHE_LOCK = threading.Lock()
_IDEMPOTENCY_LOCK = threading.Lock()
_AUDIT_LOCK = threading.Lock()

# Cache: key -> (monotonic_ts, payload)
_MEM_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}

# Redaction patterns
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_DATA_URI_RE = re.compile(r"data:([a-zA-Z0-9/+.-]+);base64,[A-Za-z0-9+/=\s]+")
_THAI_CID_DASH_RE = re.compile(r"\b\d-\d{4}-\d{5}-\d{2}-\d\b")
_THAI_CID_13_RE = re.compile(r"\b\d{13}\b")
_BEARER_RE = re.compile(r"(Bearer\s+)[^\s\"',;]+", re.I)
_QUERY_SECRET_RE = re.compile(r"([?&](?:token|pin|password|pass|cookie|sid|session)=)[^&\s\"']+", re.I)

_SENSITIVE_AUDIT_KEY_RE = re.compile(
    r"^(?:pin|kss_pin|krungsri_pin|liberator_pin|password|passwd|pwd|"
    r"token|api_token|jwt|cookie|cookies|authorization|citizen_id|cid|"
    r"ref2|qr_image_data_uri|qr_src|base64|raw_pin|secret)$",
    re.I,
)


# --------------------------------------------------------------------------- #
# Internal Exceptions
# --------------------------------------------------------------------------- #
class FundsServiceError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class KssSessionExpiredError(FundsServiceError):
    def __init__(self, message: str = "เซสชัน Krungsri หมดอายุ กรุณาเข้าสู่ระบบใหม่ที่หน้า Brokers"):
        super().__init__("SESSION_EXPIRED", message)


class KssAccountMismatchError(FundsServiceError):
    def __init__(self, message: str = "ตรวจพบบัญชีไม่ใช่ Credit Balance — ยกเลิกอัตโนมัติเพื่อความปลอดภัย"):
        super().__init__("ACCOUNT_MISMATCH", message)


# --------------------------------------------------------------------------- #
# Pure Formatting, Masking & Redaction Helpers
# --------------------------------------------------------------------------- #
def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def mask_identifier(raw: Any, keep_last: int = 4) -> str:
    """Mask account / reference / citizen ID keeping only the trailing digits."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.startswith("*"):
        return s
    # Preserve KSS hyphenated format like 900000-1 -> ****00-1
    m = re.fullmatch(r"(\d{4,10})-(\d{1,2})", s)
    if m:
        body, check = m.group(1), m.group(2)
        keep_body = max(1, min(2, len(body) - 1))
        return ("*" * (len(body) - keep_body)) + body[-keep_body:] + "-" + check
    digits = re.sub(r"\D", "", s)
    if not digits:
        return "****"
    if len(digits) <= keep_last:
        return "*" * len(digits)
    return ("*" * (len(digits) - keep_last)) + digits[-keep_last:]


def redact_sensitive_text(text: Any) -> str:
    """Strip JWTs, data URIs, citizen IDs, bearer tokens, and secret query params."""
    if text is None:
        return ""
    s = str(text)
    s = _DATA_URI_RE.sub(lambda m: f"data:{m.group(1)};base64,<REDACTED>", s)
    s = _JWT_RE.sub("<REDACTED_JWT>", s)
    s = _BEARER_RE.sub(r"\1<REDACTED>", s)
    s = _QUERY_SECRET_RE.sub(r"\1<REDACTED>", s)
    s = _THAI_CID_DASH_RE.sub(lambda m: "*-****-*****-*" + m.group(0)[-3:], s)
    s = _THAI_CID_13_RE.sub(lambda m: "*********" + m.group(0)[-4:], s)
    return s


def redact_audit_payload(obj: Any, *, key_name: str = "") -> Any:
    """Recursively sanitize any payload before writing to audit logs or idempotency files."""
    if key_name and _SENSITIVE_AUDIT_KEY_RE.match(key_name):
        if key_name.lower() == "ref2" and isinstance(obj, str) and obj.strip():
            return mask_identifier(obj, keep_last=4)
        return "<REDACTED>"
    if isinstance(obj, dict):
        return {str(k): redact_audit_payload(v, key_name=str(k)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_audit_payload(x) for x in obj]
    if isinstance(obj, str):
        return redact_sensitive_text(obj)
    return obj


def _parse_thb_number(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and math.isfinite(float(raw)):
        return round(float(raw), 2)
    m = re.search(r"(-?\d{1,3}(?:,\d{3})*(?:\.\d+)?|-?\d+(?:\.\d+)?)", str(raw))
    if not m:
        return None
    try:
        val = float(m.group(1).replace(",", ""))
        return round(val, 2) if math.isfinite(val) else None
    except ValueError:
        return None


def _parse_kss_ref_label(raw: Any) -> str:
    """Strip visible 'REF 1 :' / 'REF 2 :' prefix from KSS QuickDeposit label text."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if ":" in s:
        s = s.split(":", 1)[1].strip()
    else:
        s = re.sub(r"^REF\s*[12]\s*", "", s, flags=re.I).strip()
    return s


def _resolve_kss_pin() -> Optional[str]:
    """Read 6-digit KRUNGSRI_PIN from settings without ever logging it."""
    raw = str(getattr(settings, "KRUNGSRI_PIN", "") or "").strip()
    return raw if re.fullmatch(r"\d{6}", raw) else None


def _kss_configured_margin_masked() -> str:
    raw = str(getattr(settings, "STREAMING_ACCOUNT_NO_MARGIN", "") or "").strip()
    return mask_identifier(raw) if raw else ""


def _lib_configured_account_masked() -> str:
    raw = str(getattr(settings, "LIBERATOR_ACCOUNT_NO", "") or "").strip()
    m = re.search(r"\b(\d{7})\b", raw)
    acct = m.group(1) if m else re.sub(r"\D", "", raw)[:7]
    return mask_identifier(acct) if acct else ""


def _error_payload(
    *,
    broker: str,
    account: str,
    code: str,
    message: str,
    status: str = "ERROR",
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    safe_msg = redact_sensitive_text(message)
    payload: Dict[str, Any] = {
        "ok": False,
        "status": status,
        "broker": broker,
        "account": account,
        "code": code,
        "error_code": code,
        "message": safe_msg,
        "error": safe_msg,
        "as_of": _utc_iso(),
    }
    if extra:
        payload.update(extra)
    return payload


# --------------------------------------------------------------------------- #
# In-Memory Cache (5 min)
# --------------------------------------------------------------------------- #
def clear_funds_cache() -> None:
    """Clear in-memory status & KSS Static QR caches."""
    with _CACHE_LOCK:
        _MEM_CACHE.clear()


def _cache_get(key: str) -> Optional[Dict[str, Any]]:
    with _CACHE_LOCK:
        entry = _MEM_CACHE.get(key)
        if not entry:
            return None
        ts, data = entry
        if (time.monotonic() - ts) > CACHE_TTL_SECONDS:
            _MEM_CACHE.pop(key, None)
            return None
        return copy.deepcopy(data)


def _cache_set(key: str, data: Dict[str, Any]) -> None:
    with _CACHE_LOCK:
        _MEM_CACHE[key] = (time.monotonic(), copy.deepcopy(data))


def _cache_delete(key: str) -> None:
    with _CACHE_LOCK:
        _MEM_CACHE.pop(key, None)


# --------------------------------------------------------------------------- #
# Persistent Idempotency Store (15-min TTL, atomic write)
# --------------------------------------------------------------------------- #
def _load_idempotency_unlocked(now_ts: float) -> Dict[str, Dict[str, Any]]:
    path = Path(IDEMPOTENCY_STORE_PATH)
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        entries = raw.get("entries", raw) if isinstance(raw.get("entries"), dict) else raw
        fresh: Dict[str, Dict[str, Any]] = {}
        for k, v in entries.items():
            if not isinstance(v, dict):
                continue
            ts = float(v.get("recorded_at") or 0.0)
            if (now_ts - ts) <= IDEMPOTENCY_TTL_SECONDS:
                fresh[str(k)] = v
        return fresh
    except Exception as exc:
        logger.warning("funds_idempotency load failed (%s); starting clean", type(exc).__name__)
        return {}


def _write_idempotency_unlocked(entries: Dict[str, Dict[str, Any]]) -> None:
    path = Path(IDEMPOTENCY_STORE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    doc = {"version": 1, "ttl_seconds": IDEMPOTENCY_TTL_SECONDS, "entries": entries}
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _get_idempotent_record(key: str) -> Optional[Dict[str, Any]]:
    clean = str(key or "").strip()
    if not clean:
        return None
    with _IDEMPOTENCY_LOCK:
        entries = _load_idempotency_unlocked(time.time())
        rec = entries.get(clean)
        if not rec or not isinstance(rec.get("result"), dict):
            return None
        return copy.deepcopy(rec["result"])


def _save_idempotent_record(key: str, broker: str, result: Dict[str, Any]) -> None:
    clean = str(key or "").strip()
    if not clean:
        return
    sanitized = redact_audit_payload(result)
    with _IDEMPOTENCY_LOCK:
        now_ts = time.time()
        entries = _load_idempotency_unlocked(now_ts)
        entries[clean] = {
            "recorded_at": now_ts,
            "broker": broker,
            "result": sanitized,
        }
        _write_idempotency_unlocked(entries)


# --------------------------------------------------------------------------- #
# Redacted JSONL Audit Log (atomic append)
# --------------------------------------------------------------------------- #
def _append_audit_event(
    *,
    broker: str,
    account: str,
    action: str,
    status: str,
    amount: Optional[float] = None,
    dry_run: Optional[bool] = None,
    idempotency_key: Optional[str] = None,
    idempotent_replay: bool = False,
    error_code: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
) -> None:
    record: Dict[str, Any] = {
        "timestamp": _utc_iso(),
        "broker": broker,
        "account": account,
        "action": action,
        "amount": amount,
        "status": status,
        "error_code": error_code,
        "dry_run": dry_run,
        "idempotency_key": str(idempotency_key or "").strip() or None,
        "idempotent_replay": bool(idempotent_replay),
    }
    if detail:
        record["detail"] = detail
    safe_record = redact_audit_payload(record)
    line = json.dumps(safe_record, ensure_ascii=False, separators=(",", ":")) + "\n"
    path = Path(AUDIT_LOG_PATH)
    try:
        with _AUDIT_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
    except Exception as exc:
        logger.warning("funds_audit append failed (%s)", type(exc).__name__)


# --------------------------------------------------------------------------- #
# KSS Pure Parsers & Assertions (Broker-isolated: KSS Credit Balance ONLY)
# --------------------------------------------------------------------------- #
def parse_kss_quick_deposit_dom(dom: Dict[str, Any]) -> Dict[str, Any]:
    """Parse KSS QuickDeposit DOM handling the verified swapped-ID quirk.

    Verified KSS DOM quirk:
    - ``#lblSelectAccType`` -> account label (e.g. ``900000-1``)
    - ``#lblRef2``          -> visible **REF 1** (account no.)
    - ``#lblRef1``          -> visible **REF 2** (citizen/ref ID)
    """
    qr_src = str(dom.get("qr_src") or "").strip()
    if not qr_src.startswith("data:image/") or ";base64," not in qr_src or len(qr_src) < 80:
        raise FundsServiceError(
            "UNCONFIRMED",
            "ไม่พบรูป QR Code บนหน้า KSS QuickDeposit — กรุณาลองรีเฟรชอีกครั้ง",
        )
    account_label = str(dom.get("lblSelectAccType") or "").strip()
    # SWAPPED-ID QUIRK: visible REF 1 lives in #lblRef2; visible REF 2 lives in #lblRef1
    ref1 = _parse_kss_ref_label(dom.get("lblRef2"))
    ref2 = _parse_kss_ref_label(dom.get("lblRef1"))
    acct_source = ref1 or account_label
    return {
        "ok": True,
        "status": "READY",
        "broker": "kss",
        "account": "margin",
        "mode": "static_qr",
        "account_label": account_label or "Credit Balance",
        "account_no_masked": mask_identifier(acct_source) or _kss_configured_margin_masked(),
        "qr_image_data_uri": qr_src,
        "ref1": ref1,
        "ref2": ref2,
        "ref1_masked": mask_identifier(ref1),
        "ref2_masked": mask_identifier(ref2),
        "amount_thb": None,
        "instruction": "สแกน QR ด้วย Mobile Banking แล้วกรอกจำนวนเงินเอง",
        "cutoff_note": "โอนก่อน 17:00 น. เข้าภายในวันทำการ · หลัง 17:00 น. หรือวันหยุดเข้าวันทำการถัดไป",
        "cached": False,
        "as_of": _utc_iso(),
        "code": None,
        "error_code": None,
        "message": "ดึง Static QR บัญชี Krungsri Credit Balance สำเร็จ",
        "error": None,
    }


def assert_kss_credit_balance_step2(dom: Dict[str, Any]) -> None:
    """Strictly assert KSS Withdraw ATS Step 2 is locked to Credit_Balance (never Cash Balance)."""
    disp = str(dom.get("disp_for_account") or "").strip()
    hidden = str(dom.get("for_account_hidden") or "").strip()
    header = str(dom.get("account_header") or "").strip()

    combined_identity = f"{disp} {hidden}".strip().lower()
    if not combined_identity:
        combined_identity = header.lower()

    if "cash_balance" in combined_identity or "cash balance" in combined_identity:
        raise KssAccountMismatchError(
            "ตรวจพบบัญชี Cash Balance บนฟอร์มถอนเงิน KSS — ยกเลิกทันทีเพื่อความปลอดภัย (ระบบอนุญาตเฉพาะ Credit Balance)"
        )
    if "credit_balance" not in combined_identity and "credit balance" not in combined_identity:
        raise KssAccountMismatchError(
            "ไม่สามารถยืนยันว่าฟอร์มถอนเงิน KSS เป็นบัญชี Credit_Balance — ยกเลิกทันทีเพื่อความปลอดภัย"
        )


def parse_kss_withdraw_step2_dom(dom: Dict[str, Any]) -> Dict[str, Any]:
    """Validate Credit_Balance assertion and parse live KSS Withdraw ATS Step 2 fields."""
    assert_kss_credit_balance_step2(dom)

    bal_text = str(dom.get("balance_text") or "")
    ee_match = re.search(
        r"ยอดเงินที่สามารถถอนได้\s*\(EE\)\s*:\s*([\d,]+(?:\.\d+)?)\s*บาท",
        bal_text,
    )
    if not ee_match:
        ee_match = re.search(r"\(EE\)\s*:\s*([\d,]+(?:\.\d+)?)", bal_text, re.I)

    cb_match = re.search(
        r"เงินสดคงเหลือ\s*\(Cash Balance\)\s*:\s*([\d,]+(?:\.\d+)?)\s*บาท",
        bal_text,
    )
    if not cb_match:
        cb_match = re.search(r"Cash Balance\)\s*:\s*([\d,]+(?:\.\d+)?)", bal_text, re.I)

    as_of_match = re.search(r"ข้อมูล\s*ณ\s*ต้นวันที่\s*([0-9]{1,2}/[0-9]{1,2}/[0-9]{4})", bal_text)

    withdrawable_ee = _parse_thb_number(ee_match.group(1)) if ee_match else None
    cash_balance = _parse_thb_number(cb_match.group(1)) if cb_match else None
    balance_as_of = as_of_match.group(1) if as_of_match else None

    raw_dates = dom.get("tran_dates") or []
    tran_dates = [str(d).strip() for d in raw_dates if str(d or "").strip()]

    bank_name = ""
    bank_acct_type = ""
    bank_acct_no_masked = ""
    for row in dom.get("bank_rows") or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        k = str(row[0] or "").strip()
        v = str(row[1] or "").strip()
        if not v:
            continue
        if "ธนาคาร" in k and not bank_name:
            bank_name = v
        elif "ประเภทบัญชี" in k and not bank_acct_type:
            bank_acct_type = v
        elif "เลขที่บัญชี" in k and not bank_acct_no_masked:
            bank_acct_no_masked = mask_identifier(v, keep_last=4)

    bank_parts = [p for p in (bank_name, bank_acct_no_masked) if p]
    bank_display = " · ".join(bank_parts) if bank_parts else None
    bank_accounts = []
    if bank_display:
        bank_accounts.append({
            "id": "ats_default",
            "bank_name": bank_name,
            "account_type": bank_acct_type or None,
            "account_no_masked": bank_acct_no_masked,
            "display": bank_display,
        })

    # Extract masked account number from dispForAccount / ForAccount / header
    acct_hint = ""
    for candidate in (
        str(dom.get("account_header") or ""),
        str(dom.get("for_account_hidden") or ""),
        str(dom.get("disp_for_account") or ""),
    ):
        m_acc = re.search(r"(\*{1,6}\d{3,6}|\d{5,9}-\d|\d{6,9})", candidate)
        if m_acc:
            acct_hint = mask_identifier(m_acc.group(1))
            break

    return {
        "account_no_masked": acct_hint or _kss_configured_margin_masked(),
        "withdrawable_ee_thb": withdrawable_ee,
        "cash_balance_thb": cash_balance,
        "balance_as_of": balance_as_of,
        "tran_dates": tran_dates,
        "bank_name": bank_name or None,
        "bank_acct_type": bank_acct_type or None,
        "bank_acct_no_masked": bank_acct_no_masked or None,
        "bank_display": bank_display,
        "bank_accounts": bank_accounts,
    }


def _looks_like_kss_session_expired(url: str, body_text: str = "") -> bool:
    u = (url or "").lower()
    b = (body_text or "").lower()
    if any(k in u for k in ("login", "index.aspx", "error_timeout", "page_not_found", "session_expired")):
        return True
    if any(k in b for k in ("กรุณาเข้าสู่ระบบ", "session timeout", "session expired", "please login")):
        return True
    return False


async def _load_kss_withdraw_step2_on_page(page: Any) -> Tuple[Any, Dict[str, Any]]:
    """Navigate a temporary KSS CDP page to Withdraw ATS Step 2 for Credit Balance."""
    await page.goto(KSS_WITHDRAW_ATS_URL, wait_until="domcontentloaded", timeout=30000)
    try:
        await page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass

    main_url = getattr(page, "url", "") or ""
    if _looks_like_kss_session_expired(main_url):
        raise KssSessionExpiredError()

    wd_frame = None
    for _ in range(24):
        for fr in getattr(page, "frames", []) or []:
            f_url = (getattr(fr, "url", "") or "").lower()
            if "cstransfer_withdrawal" in f_url:
                wd_frame = fr
                break
        if wd_frame is not None:
            break
        await asyncio.sleep(0.4)

    if wd_frame is None:
        body_txt = ""
        try:
            body_txt = await page.evaluate("() => (document.body ? document.body.innerText : '').slice(0, 600)")
        except Exception:
            pass
        if _looks_like_kss_session_expired(main_url, body_txt):
            raise KssSessionExpiredError()
        raise FundsServiceError(
            "SESSION_EXPIRED",
            "ไม่พบหน้าฟอร์มถอนเงิน ATS ของ Krungsri — เซสชันอาจหมดอายุ กรุณาเข้าสู่ระบบใหม่ที่หน้า Brokers",
        )

    # Step 1: verify #for_margin is Credit_Balance before clicking Next (#Submit)
    step1_url = (getattr(wd_frame, "url", "") or "").lower()
    if _looks_like_kss_session_expired(step1_url):
        raise KssSessionExpiredError()

    if "cstransfer_withdrawal_ats_start" in step1_url or "_start" in step1_url:
        margin_val = await wd_frame.evaluate(r"""() => {
            const el = document.querySelector('#for_margin');
            return el ? String(el.value || '') : '';
        }""")
        if not margin_val or "credit_balance" not in margin_val.lower() or "cash_balance" in margin_val.lower():
            raise KssAccountMismatchError(
                "ไม่พบตัวเลือกบัญชี Credit_Balance (#for_margin) บนหน้าถอนเงิน KSS — ยกเลิกเพื่อความปลอดภัย"
            )
        await wd_frame.check("#for_margin")
        await wd_frame.click("#Submit")
        for _ in range(30):
            await asyncio.sleep(0.4)
            cur_u = (getattr(wd_frame, "url", "") or "").lower()
            if "cstransfer_withdrawal.aspx" in cur_u and "_start" not in cur_u:
                break
        try:
            await page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass

    step2_url = (getattr(wd_frame, "url", "") or "").lower()
    if _looks_like_kss_session_expired(step2_url):
        raise KssSessionExpiredError()

    step2_dom = await wd_frame.evaluate(r"""() => {
        const clean = s => (s || '').replace(/\s+/g, ' ').trim();
        const disp = document.querySelector('input[name="dispForAccount"]');
        const forAcc = document.querySelector('input[name="ForAccount"]');
        const dispTd = disp ? disp.closest('td') : null;
        const headerBold = dispTd ? dispTd.querySelector('b') : null;
        const fontRed = document.querySelector('font[color="#B22222"]');
        const selDate = document.querySelector('select#Fromdate[name="tran_date"], select#Fromdate');
        const tranDates = selDate
            ? Array.from(selDate.options).map(o => String(o.value || '').trim()).filter(Boolean)
            : [];
        const bankTbl = document.querySelector('table.topLineBrown.leftLineBrown');
        const bankRows = bankTbl
            ? Array.from(bankTbl.querySelectorAll('tr')).map(tr =>
                Array.from(tr.children).map(td => clean(td.innerText || ''))
              )
            : [];
        return {
            disp_for_account: disp ? String(disp.value || '') : '',
            for_account_hidden: forAcc ? String(forAcc.value || '') : '',
            account_header: headerBold ? clean(headerBold.innerText || '') : '',
            balance_text: fontRed ? clean(fontRed.innerText || '') : (dispTd ? clean(dispTd.innerText || '') : ''),
            tran_dates: tranDates,
            bank_rows: bankRows,
        };
    }""")

    parsed = parse_kss_withdraw_step2_dom(step2_dom or {})
    return wd_frame, parsed


def _build_kss_status_dict(
    *,
    session_status: str,
    parsed: Optional[Dict[str, Any]] = None,
    error_code: Optional[str] = None,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    p = parsed or {}
    tran_dates = list(p.get("tran_dates") or [])
    ee = p.get("withdrawable_ee_thb")
    cb = p.get("cash_balance_thb")
    return {
        "broker": "kss",
        "account": "margin",
        "side_role": "short",
        "label": "Krungsri · Credit Balance",
        "account_no_masked": p.get("account_no_masked") or _kss_configured_margin_masked(),
        "session_status": session_status,
        "form_probed": True,
        "deposit": {
            "mode": "static_qr",
            "supported": True,
            "min_thb": None,
            "max_thb": None,
            "cutoff_note": "โอนก่อน 17:00 น. เข้าภายในวันทำการ · สแกน QR แล้วกรอกจำนวนเงินเอง",
        },
        "withdraw": {
            "mode": "ats",
            "supported": True,
            "withdrawable_thb": ee,
            "withdrawable_ee_thb": ee,
            "cash_balance_thb": cb,
            "balance_as_of": p.get("balance_as_of"),
            "min_thb": 0.01,
            "allow_withdraw_all": True,
            "bank_accounts": list(p.get("bank_accounts") or []),
            "bank_display": p.get("bank_display"),
            "tran_dates": tran_dates,
            "amt_modes": ["AMT", "ALL", "EE"],
            "effective_date": tran_dates[0] if tran_dates else None,
            "pin_required": True,
            "pin_configured": _resolve_kss_pin() is not None,
            "cutoff_note": "ถอนเข้าบัญชี ATS ที่ผูกไว้ · เลือกวันที่มีผลตามรอบทำการ",
        },
        "business_hours_note": "QuickDeposit Static QR ใช้งานได้ตลอด · ถอน ATS เลือกวันที่มีผลตามรอบทำการ",
        "error_code": error_code,
        "error": redact_sensitive_text(error) if error else None,
        "as_of": _utc_iso(),
    }


async def _fetch_kss_status_unlocked(force_refresh: bool = False) -> Dict[str, Any]:
    if not force_refresh:
        cached = _cache_get("kss_status")
        if cached is not None:
            return cached

    cdp_url = cdp_url_for("kss")
    if not is_cdp_available(cdp_url):
        return _build_kss_status_dict(
            session_status="CDP_OFFLINE",
            error_code="CDP_OFFLINE",
            error="Krungsri CDP (port 9333) ออฟไลน์ — กรุณาเปิด session ที่หน้า Brokers ก่อน",
        )

    try:
        async with open_temp_cdp_page("kss") as (_ctx, page):
            _frame, parsed = await _load_kss_withdraw_step2_on_page(page)
        res = _build_kss_status_dict(session_status="READY", parsed=parsed)
        _cache_set("kss_status", res)
        return res
    except KssSessionExpiredError as exc:
        return _build_kss_status_dict(
            session_status="SESSION_EXPIRED",
            error_code="SESSION_EXPIRED",
            error=exc.message,
        )
    except KssAccountMismatchError as exc:
        return _build_kss_status_dict(
            session_status="ERROR",
            error_code="ACCOUNT_MISMATCH",
            error=exc.message,
        )
    except FundsServiceError as exc:
        st = "SESSION_EXPIRED" if exc.code == "SESSION_EXPIRED" else "ERROR"
        return _build_kss_status_dict(session_status=st, error_code=exc.code, error=exc.message)
    except ConnectionError as exc:
        return _build_kss_status_dict(
            session_status="CDP_OFFLINE",
            error_code="CDP_OFFLINE",
            error=str(exc),
        )
    except Exception as exc:
        logger.warning("get_kss_funds_status failed (%s)", type(exc).__name__)
        return _build_kss_status_dict(
            session_status="ERROR",
            error_code="KSS_PROBE_ERROR",
            error=f"อ่านสถานะ eService ของ Krungsri ไม่สำเร็จ ({type(exc).__name__})",
        )


async def get_kss_funds_status(force_refresh: bool = False) -> Dict[str, Any]:
    """Return live Krungsri Credit Balance funds status (never fabricates balances)."""
    if not force_refresh:
        cached = _cache_get("kss_status")
        if cached is not None:
            return cached
    async with lock_for("kss", "eservice"):
        return await _fetch_kss_status_unlocked(force_refresh=force_refresh)


async def get_kss_deposit_qr(force_refresh: bool = False) -> Dict[str, Any]:
    """Fetch KSS Credit Balance QuickDeposit Static QR + REF 1 / REF 2 (5-min cache)."""
    if not force_refresh:
        cached = _cache_get("kss_qr")
        if cached is not None:
            cached["cached"] = True
            return cached

    async with lock_for("kss", "eservice"):
        if not force_refresh:
            cached = _cache_get("kss_qr")
            if cached is not None:
                cached["cached"] = True
                return cached

        cdp_url = cdp_url_for("kss")
        if not is_cdp_available(cdp_url):
            res = _error_payload(
                broker="kss",
                account="margin",
                code="CDP_OFFLINE",
                message="Krungsri CDP (port 9333) ออฟไลน์ — กรุณาเปิด session ที่หน้า Brokers ก่อน",
                status="CDP_OFFLINE",
            )
            _append_audit_event(
                broker="kss", account="margin", action="deposit_qr",
                status="CDP_OFFLINE", error_code="CDP_OFFLINE",
            )
            return res

        try:
            async with open_temp_cdp_page("kss") as (_ctx, page):
                await page.goto(KSS_QUICK_DEPOSIT_SSO_URL, wait_until="domcontentloaded", timeout=30000)
                try:
                    await page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass

                cur_url = getattr(page, "url", "") or ""
                body_head = ""
                try:
                    body_head = await page.evaluate(
                        "() => (document.body ? document.body.innerText : '').slice(0, 600)"
                    )
                except Exception:
                    pass
                if _looks_like_kss_session_expired(cur_url, body_head):
                    raise KssSessionExpiredError()

                btn_info = await page.evaluate(r"""() => {
                    for (const tr of document.querySelectorAll('table tr')) {
                        const txt = (tr.innerText || '').trim();
                        if (/credit\s*balance/i.test(txt) && !/cash\s*balance/i.test(txt)) {
                            const inp = tr.querySelector('input[type="submit"], button');
                            if (inp) return { found: true, id: inp.id || '', row_text: txt };
                        }
                    }
                    const fb = document.querySelector('#rptPayment_ctl02_btnPayment');
                    if (fb) {
                        const tr = fb.closest('tr');
                        const txt = tr ? (tr.innerText || '').trim() : '';
                        if (!/cash\s*balance/i.test(txt)) {
                            return { found: true, id: 'rptPayment_ctl02_btnPayment', row_text: txt };
                        }
                    }
                    return { found: false };
                }""")
                if not btn_info or not btn_info.get("found") or not btn_info.get("id"):
                    raise KssAccountMismatchError(
                        "ไม่พบปุ่มบัญชี Credit Balance บนหน้า KSS QuickDeposit"
                    )

                await page.click(f"#{btn_info['id']}")
                await page.wait_for_selector("#imgQrCode", timeout=20000)

                qr_dom = await page.evaluate(r"""() => {
                    const img = document.querySelector('#imgQrCode');
                    const txt = sel => {
                        const el = document.querySelector(sel);
                        return el ? (el.innerText || el.textContent || '').trim() : '';
                    };
                    return {
                        qr_src: img ? (img.getAttribute('src') || '') : '',
                        lblSelectAccType: txt('#lblSelectAccType'),
                        lblRef2: txt('#lblRef2'),
                        lblRef1: txt('#lblRef1'),
                    };
                }""")

            result = parse_kss_quick_deposit_dom(qr_dom or {})
            _cache_set("kss_qr", result)
            _append_audit_event(
                broker="kss",
                account="margin",
                action="deposit_qr",
                status="READY",
                detail={
                    "mode": "static_qr",
                    "account_no_masked": result["account_no_masked"],
                    "ref1_masked": result["ref1_masked"],
                    "ref2_masked": result["ref2_masked"],
                },
            )
            return result
        except FundsServiceError as exc:
            res = _error_payload(
                broker="kss",
                account="margin",
                code=exc.code,
                message=exc.message,
                status=exc.code,
            )
            _append_audit_event(
                broker="kss", account="margin", action="deposit_qr",
                status=exc.code, error_code=exc.code,
            )
            return res
        except ConnectionError as exc:
            res = _error_payload(
                broker="kss",
                account="margin",
                code="CDP_OFFLINE",
                message=str(exc),
                status="CDP_OFFLINE",
            )
            _append_audit_event(
                broker="kss", account="margin", action="deposit_qr",
                status="CDP_OFFLINE", error_code="CDP_OFFLINE",
            )
            return res
        except Exception as exc:
            logger.warning("get_kss_deposit_qr failed (%s)", type(exc).__name__)
            res = _error_payload(
                broker="kss",
                account="margin",
                code="UNCONFIRMED",
                message=f"ดึง Static QR จาก KSS ไม่สำเร็จ ({type(exc).__name__})",
                status="UNCONFIRMED",
            )
            _append_audit_event(
                broker="kss", account="margin", action="deposit_qr",
                status="UNCONFIRMED", error_code="UNCONFIRMED",
            )
            return res


def _validate_kss_withdraw_params(
    *,
    amount: Optional[float],
    amt_mode: str,
    tran_date: Optional[str],
    parsed: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Validate KSS ATS withdrawal parameters against live Step 2 balances/dates.

    Returns ``(validated_dict, error_payload)``; exactly one is non-None.
    """
    mode = str(amt_mode or "AMT").strip().upper()
    if mode not in ("AMT", "ALL", "EE"):
        return None, _error_payload(
            broker="kss", account="margin", code="INVALID_AMT_MODE",
            message=f"รูปแบบยอดถอนไม่ถูกต้อง '{amt_mode}' (รองรับ AMT, ALL, EE)",
        )

    tran_dates = list(parsed.get("tran_dates") or [])
    if not tran_dates:
        return None, _error_payload(
            broker="kss", account="margin", code="NO_TRAN_DATES",
            message="ไม่พบวันที่มีผลการถอนเงินที่เปิดให้เลือกบนหน้า KSS ATS",
        )
    chosen_date = str(tran_date or "").strip() or tran_dates[0]
    if chosen_date not in tran_dates:
        return None, _error_payload(
            broker="kss", account="margin", code="INVALID_TRAN_DATE",
            message=f"วันที่มีผล '{chosen_date}' ไม่อยู่ในรอบที่ KSS เปิดให้เลือก ({', '.join(tran_dates)})",
        )

    ee = parsed.get("withdrawable_ee_thb")
    cb = parsed.get("cash_balance_thb")
    resolved_amount: Optional[float] = None

    if mode == "AMT":
        if amount is None or not isinstance(amount, (int, float)) or not math.isfinite(float(amount)) or float(amount) <= 0:
            return None, _error_payload(
                broker="kss", account="margin", code="INVALID_AMOUNT",
                message="กรุณาระบุจำนวนเงินที่ต้องการถอนให้มากกว่า 0 บาท",
            )
        resolved_amount = round(float(amount), 2)
        if ee is not None and resolved_amount > ee:
            return None, _error_payload(
                broker="kss", account="margin", code="EXCEEDS_WITHDRAWABLE",
                message=f"ยอดถอน {resolved_amount:,.2f} บาท เกินยอดที่สามารถถอนได้ (EE) {ee:,.2f} บาท",
            )
    elif mode == "ALL":
        resolved_amount = cb
        if cb is not None and cb <= 0:
            return None, _error_payload(
                broker="kss", account="margin", code="INSUFFICIENT_BALANCE",
                message="เงินสดคงเหลือ (Cash Balance) เป็น 0.00 บาท ไม่สามารถถอนเงินสดทั้งหมดได้",
            )
    elif mode == "EE":
        resolved_amount = ee
        if ee is not None and ee <= 0:
            return None, _error_payload(
                broker="kss", account="margin", code="INSUFFICIENT_BALANCE",
                message="ยอดที่สามารถถอนได้ (EE) เป็น 0.00 บาท ไม่สามารถถอนตาม EE ได้",
            )

    margin_warning: Optional[str] = None
    if cb is not None and resolved_amount is not None and resolved_amount > cb:
        margin_warning = (
            f"ยอดถอน {resolved_amount:,.2f} บาท สูงกว่าเงินสดคงเหลือ ({cb:,.2f} บาท) "
            "— ส่วนต่างจะถือเป็นการกู้ยืมมาร์จิ้นและมีดอกเบี้ย"
        )

    return {
        "amt_mode": mode,
        "amount_thb": resolved_amount,
        "tran_date": chosen_date,
        "tran_dates": tran_dates,
        "withdrawable_ee_thb": ee,
        "cash_balance_thb": cb,
        "balance_as_of": parsed.get("balance_as_of"),
        "bank_display": parsed.get("bank_display"),
        "account_no_masked": parsed.get("account_no_masked"),
        "margin_interest_warning": margin_warning,
    }, None


async def preview_kss_withdraw(
    *,
    amount: Optional[float] = None,
    amt_mode: str = "AMT",
    tran_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate & preview a Krungsri Credit Balance ATS withdrawal (read-only)."""
    st = await get_kss_funds_status(force_refresh=True)
    if st.get("session_status") != "READY":
        res = _error_payload(
            broker="kss",
            account="margin",
            code=st.get("error_code") or st.get("session_status") or "ERROR",
            message=st.get("error") or "ไม่สามารถอ่านข้อมูลบัญชี KSS Credit Balance ได้",
            status=st.get("session_status") or "ERROR",
        )
        _append_audit_event(
            broker="kss", account="margin", action="withdraw_preview",
            amount=amount, status=res["status"], error_code=res["error_code"],
            dry_run=bool(settings.DRY_RUN_MODE),
        )
        return res

    wd = st.get("withdraw") or {}
    parsed = {
        "account_no_masked": st.get("account_no_masked"),
        "withdrawable_ee_thb": wd.get("withdrawable_ee_thb"),
        "cash_balance_thb": wd.get("cash_balance_thb"),
        "balance_as_of": wd.get("balance_as_of"),
        "tran_dates": wd.get("tran_dates") or [],
        "bank_display": wd.get("bank_display"),
    }
    validated, err = _validate_kss_withdraw_params(
        amount=amount, amt_mode=amt_mode, tran_date=tran_date, parsed=parsed,
    )
    if err is not None:
        _append_audit_event(
            broker="kss", account="margin", action="withdraw_preview",
            amount=amount, status="VALIDATION_FAILED", error_code=err["error_code"],
            dry_run=bool(settings.DRY_RUN_MODE),
        )
        return err

    assert validated is not None
    pg = pin_guard.check("KRUNGSRI")
    pin_configured = _resolve_kss_pin() is not None
    warnings: List[str] = []
    if validated["margin_interest_warning"]:
        warnings.append(validated["margin_interest_warning"])
    if not pin_configured:
        warnings.append("ยังไม่ได้ตั้งค่า KRUNGSRI_PIN (6 หลัก) ใน .env — ส่งคำสั่งจริงจะถูกปฏิเสธ")
    if not pg.get("allowed", True):
        warnings.append(str(pg.get("reason") or "PIN guard กำลังระงับการส่งคำสั่ง KSS"))

    preview: Dict[str, Any] = {
        "ok": True,
        "status": "PREVIEW_OK",
        "dry_run_mode": bool(settings.DRY_RUN_MODE),
        "broker": "kss",
        "account": "margin",
        "account_label": "Krungsri · Credit Balance",
        "account_no_masked": validated["account_no_masked"],
        "amt_mode": validated["amt_mode"],
        "amount_thb": validated["amount_thb"],
        "tran_date": validated["tran_date"],
        "effective_date": validated["tran_date"],
        "bank_display": validated["bank_display"],
        "withdrawable_ee_thb": validated["withdrawable_ee_thb"],
        "cash_balance_thb": validated["cash_balance_thb"],
        "balance_as_of": validated["balance_as_of"],
        "margin_interest_warning": validated["margin_interest_warning"],
        "pin_required": True,
        "pin_configured": pin_configured,
        "pin_guard_allowed": bool(pg.get("allowed", True)),
        "warnings": warnings,
        "code": None,
        "error_code": None,
        "message": "ตรวจสอบเงื่อนไขถอนเงิน KSS Credit Balance (ATS) ผ่านแล้ว — กรุณายืนยันคำสั่ง",
        "error": None,
        "as_of": _utc_iso(),
    }
    _append_audit_event(
        broker="kss", account="margin", action="withdraw_preview",
        amount=validated["amount_thb"], status="PREVIEW_OK",
        dry_run=bool(settings.DRY_RUN_MODE),
        detail={"amt_mode": validated["amt_mode"], "tran_date": validated["tran_date"]},
    )
    return preview


def _classify_kss_submit_response(
    *,
    dialog_messages: List[str],
    result_url: str,
    result_text: str,
) -> Dict[str, Any]:
    """Classify post-submit KSS Withdraw ATS response honestly (Anti-Mock)."""
    combined = " | ".join([*dialog_messages, result_text]).strip()
    safe_combined = redact_sensitive_text(combined)[:400]

    for msg in [*dialog_messages, result_text]:
        if pin_guard.is_pin_error(msg):
            code = pin_guard.classify_pin_error(msg) or pin_guard.E_PIN_REJECTED
            return {"outcome": "PIN_ERROR", "code": code, "message": redact_sensitive_text(msg)[:240]}

    # Check explicit confirmation phrases (never fabricate reference IDs)
    if re.search(
        r"(บันทึกข้อมูลเรียบร้อย|ทำรายการเรียบร้อย|ส่งคำสั่งเรียบร้อย|รายการของท่านสำเร็จ|"
        r"successfully|completed|reference\s*(?:no|number)|เลขที่อ้างอิง)",
        combined,
        re.I,
    ):
        ref_m = re.search(
            r"(?:เลขที่อ้างอิง|ref(?:erence)?\s*(?:no\.?|number)?\s*[:#]?)\s*([A-Z0-9-]{4,32})",
            combined,
            re.I,
        )
        return {
            "outcome": "SUBMITTED",
            "reference_no": ref_m.group(1) if ref_m else None,
            "message": safe_combined or "ส่งคำสั่งถอนเงิน ATS เรียบร้อยแล้ว",
        }

    # Check explicit broker error/rejection text or JS validation alerts
    if dialog_messages or re.search(
        r"(ไม่สำเร็จ|ผิดพลาด|ไม่สามารถ|ไม่เพียงพอ|เกินวงเงิน|please\s+(?:select|enter|choose)|invalid|error|fail|reject)",
        combined,
        re.I,
    ):
        return {
            "outcome": "REJECTED",
            "code": "BROKER_REJECTED",
            "message": safe_combined or "Krungsri ปฏิเสธคำสั่งถอนเงิน",
        }

    return {
        "outcome": "UNCONFIRMED",
        "code": "UNCONFIRMED",
        "message": (
            "ส่งคำสั่งถอนเงินแล้วแต่ไม่สามารถยืนยันผลตอบกลับจาก Krungsri ได้ "
            "— กรุณาตรวจสอบรายการในพอร์ต KSS ก่อนส่งซ้ำ"
        ),
        "result_path": urlparse(result_url).path if result_url else "",
    }


async def execute_kss_withdraw(
    *,
    amount: Optional[float] = None,
    amt_mode: str = "AMT",
    tran_date: Optional[str] = None,
    idempotency_key: str = "",
    confirm: bool = False,
    dry_run: Optional[bool] = None,
) -> Dict[str, Any]:
    """Execute (or DRY_RUN) a Krungsri Credit Balance ATS withdrawal."""
    clean_key = str(idempotency_key or "").strip()
    if confirm is not True:
        return _error_payload(
            broker="kss", account="margin", code="CONFIRM_REQUIRED",
            message="ต้องยืนยันคำสั่ง (confirm=true) ก่อนส่งคำสั่งถอนเงิน",
        )
    if not clean_key:
        return _error_payload(
            broker="kss", account="margin", code="IDEMPOTENCY_KEY_REQUIRED",
            message="ต้องระบุ idempotency_key เพื่อป้องกันการถอนเงินซ้ำ",
        )

    prev = _get_idempotent_record(clean_key)
    if prev is not None:
        replay = {**prev, "idempotent_replay": True}
        _append_audit_event(
            broker="kss", account="margin", action="withdraw_execute",
            amount=replay.get("amount_thb"), status=str(replay.get("status") or "REPLAY"),
            dry_run=replay.get("dry_run"), idempotency_key=clean_key, idempotent_replay=True,
        )
        return replay

    dry = bool(settings.DRY_RUN_MODE) if dry_run is None else bool(dry_run)

    async with lock_for("kss", "eservice"):
        prev = _get_idempotent_record(clean_key)
        if prev is not None:
            replay = {**prev, "idempotent_replay": True}
            _append_audit_event(
                broker="kss", account="margin", action="withdraw_execute",
                amount=replay.get("amount_thb"), status=str(replay.get("status") or "REPLAY"),
                dry_run=replay.get("dry_run"), idempotency_key=clean_key, idempotent_replay=True,
            )
            return replay

        # PIN guard check BEFORE opening browser or touching form
        pg = pin_guard.check("KRUNGSRI")
        if not pg.get("allowed", True):
            res = _error_payload(
                broker="kss",
                account="margin",
                code=pin_guard.E_PIN_GUARD,
                message=str(pg.get("reason") or "PIN guard ระงับการส่งคำสั่ง KSS"),
                status="REJECTED",
                extra={"submitted": False, "dry_run": dry, "idempotent_replay": False, "pin_guard": pg},
            )
            _append_audit_event(
                broker="kss", account="margin", action="withdraw_execute",
                amount=amount, status="REJECTED", error_code=pin_guard.E_PIN_GUARD,
                dry_run=dry, idempotency_key=clean_key,
            )
            return res

        pin_val = _resolve_kss_pin()
        if not dry and pin_val is None:
            res = _error_payload(
                broker="kss",
                account="margin",
                code="PIN_NOT_CONFIGURED",
                message="ไม่พบ KRUNGSRI_PIN (6 หลัก) ใน .env — ไม่สามารถส่งคำสั่งถอนเงินจริงได้",
                status="REJECTED",
                extra={"submitted": False, "dry_run": False, "idempotent_replay": False},
            )
            _append_audit_event(
                broker="kss", account="margin", action="withdraw_execute",
                amount=amount, status="REJECTED", error_code="PIN_NOT_CONFIGURED",
                dry_run=False, idempotency_key=clean_key,
            )
            return res

        cdp_url = cdp_url_for("kss")
        if not is_cdp_available(cdp_url):
            res = _error_payload(
                broker="kss", account="margin", code="CDP_OFFLINE",
                message="Krungsri CDP (port 9333) ออฟไลน์ — กรุณาเปิด session ก่อน",
                status="CDP_OFFLINE",
                extra={"submitted": False, "dry_run": dry, "idempotent_replay": False},
            )
            _append_audit_event(
                broker="kss", account="margin", action="withdraw_execute",
                amount=amount, status="CDP_OFFLINE", error_code="CDP_OFFLINE",
                dry_run=dry, idempotency_key=clean_key,
            )
            return res

        try:
            async with open_temp_cdp_page("kss") as (_ctx, page):
                wd_frame, parsed = await _load_kss_withdraw_step2_on_page(page)
                validated, err = _validate_kss_withdraw_params(
                    amount=amount, amt_mode=amt_mode, tran_date=tran_date, parsed=parsed,
                )
                if err is not None:
                    err["submitted"] = False
                    err["dry_run"] = dry
                    err["idempotent_replay"] = False
                    _append_audit_event(
                        broker="kss", account="margin", action="withdraw_execute",
                        amount=amount, status="VALIDATION_FAILED", error_code=err["error_code"],
                        dry_run=dry, idempotency_key=clean_key,
                    )
                    return err

                assert validated is not None
                if dry:
                    result: Dict[str, Any] = {
                        "ok": True,
                        "status": "DRY_RUN",
                        "submitted": False,
                        "dry_run": True,
                        "idempotency_key": clean_key,
                        "idempotent_replay": False,
                        "broker": "kss",
                        "account": "margin",
                        "account_label": "Krungsri · Credit Balance",
                        "account_no_masked": validated["account_no_masked"],
                        "amt_mode": validated["amt_mode"],
                        "amount_thb": validated["amount_thb"],
                        "tran_date": validated["tran_date"],
                        "bank_display": validated["bank_display"],
                        "withdrawable_ee_thb": validated["withdrawable_ee_thb"],
                        "cash_balance_thb": validated["cash_balance_thb"],
                        "reference_no": None,
                        "pin_configured": pin_val is not None,
                        "code": None,
                        "error_code": None,
                        "message": "DRY_RUN_MODE เปิดอยู่ — ยืนยันบัญชี Credit Balance และข้อมูลถอนเงินผ่านแล้ว (ไม่ได้กรอก PIN หรือกดส่งคำสั่ง)",
                        "error": None,
                        "as_of": _utc_iso(),
                    }
                    _save_idempotent_record(clean_key, "kss", result)
                    _append_audit_event(
                        broker="kss", account="margin", action="withdraw_execute",
                        amount=validated["amount_thb"], status="DRY_RUN",
                        dry_run=True, idempotency_key=clean_key,
                        detail={"amt_mode": validated["amt_mode"], "tran_date": validated["tran_date"]},
                    )
                    return result

                # ---- LIVE SUBMISSION (confirm=True, DRY_RUN_MODE=False) ----
                assert pin_val is not None
                dialog_messages: List[str] = []

                async def _on_dialog(dialog: Any) -> None:
                    try:
                        dialog_messages.append(str(getattr(dialog, "message", "") or ""))
                    except Exception:
                        pass
                    try:
                        await dialog.accept()
                    except Exception:
                        pass

                dialog_attached = False
                try:
                    page.on("dialog", _on_dialog)
                    dialog_attached = True
                except Exception:
                    dialog_attached = False

                try:
                    await wd_frame.select_option("#Fromdate", validated["tran_date"])
                    await wd_frame.check(f"#{validated['amt_mode']}")
                    if validated["amt_mode"] == "AMT":
                        await wd_frame.fill("#withdraw_amount", f"{validated['amount_thb']:.2f}")
                    await wd_frame.fill("#pin", pin_val)
                    await wd_frame.click("#Submit")
                    try:
                        await page.wait_for_load_state("networkidle", timeout=15000)
                    except Exception:
                        pass
                    await asyncio.sleep(1.5)
                    res_url = getattr(wd_frame, "url", "") or getattr(page, "url", "") or ""
                    try:
                        res_text = await wd_frame.evaluate(
                            "() => (document.body ? document.body.innerText : '').trim().slice(0, 1500)"
                        )
                    except Exception:
                        res_text = ""
                finally:
                    if dialog_attached:
                        try:
                            page.remove_listener("dialog", _on_dialog)
                        except Exception:
                            pass

            classified = _classify_kss_submit_response(
                dialog_messages=dialog_messages,
                result_url=res_url,
                result_text=res_text or "",
            )
            _cache_delete("kss_status")

            if classified["outcome"] == "PIN_ERROR":
                guard_state = pin_guard.record_failure(
                    "KRUNGSRI", classified["message"], code=classified["code"],
                )
                res = _error_payload(
                    broker="kss",
                    account="margin",
                    code=classified["code"],
                    message=f"Krungsri ปฏิเสธ PIN — {classified['message']} (PIN guard ปิดการส่งอัตโนมัติแล้ว)",
                    status="REJECTED",
                    extra={
                        "submitted": True,
                        "dry_run": False,
                        "idempotency_key": clean_key,
                        "idempotent_replay": False,
                        "pin_guard": guard_state,
                    },
                )
                _append_audit_event(
                    broker="kss", account="margin", action="withdraw_execute",
                    amount=validated["amount_thb"], status="REJECTED",
                    error_code=classified["code"], dry_run=False, idempotency_key=clean_key,
                )
                return res

            if classified["outcome"] == "SUBMITTED":
                pin_guard.record_success("KRUNGSRI")
                result = {
                    "ok": True,
                    "status": "SUBMITTED",
                    "submitted": True,
                    "dry_run": False,
                    "idempotency_key": clean_key,
                    "idempotent_replay": False,
                    "broker": "kss",
                    "account": "margin",
                    "account_label": "Krungsri · Credit Balance",
                    "account_no_masked": validated["account_no_masked"],
                    "amt_mode": validated["amt_mode"],
                    "amount_thb": validated["amount_thb"],
                    "tran_date": validated["tran_date"],
                    "bank_display": validated["bank_display"],
                    "reference_no": classified.get("reference_no"),
                    "code": None,
                    "error_code": None,
                    "message": classified["message"],
                    "error": None,
                    "as_of": _utc_iso(),
                }
                _save_idempotent_record(clean_key, "kss", result)
                _append_audit_event(
                    broker="kss", account="margin", action="withdraw_execute",
                    amount=validated["amount_thb"], status="SUBMITTED",
                    dry_run=False, idempotency_key=clean_key,
                    detail={
                        "amt_mode": validated["amt_mode"],
                        "tran_date": validated["tran_date"],
                        "reference_no": classified.get("reference_no"),
                    },
                )
                return result

            if classified["outcome"] == "REJECTED":
                res = _error_payload(
                    broker="kss",
                    account="margin",
                    code="BROKER_REJECTED",
                    message=classified["message"],
                    status="REJECTED",
                    extra={
                        "submitted": True,
                        "dry_run": False,
                        "idempotency_key": clean_key,
                        "idempotent_replay": False,
                        "amt_mode": validated["amt_mode"],
                        "amount_thb": validated["amount_thb"],
                        "tran_date": validated["tran_date"],
                    },
                )
                _append_audit_event(
                    broker="kss", account="margin", action="withdraw_execute",
                    amount=validated["amount_thb"], status="REJECTED",
                    error_code="BROKER_REJECTED", dry_run=False, idempotency_key=clean_key,
                )
                return res

            # UNCONFIRMED — record in idempotency store so a retry does NOT double-submit!
            unconfirmed = _error_payload(
                broker="kss",
                account="margin",
                code="UNCONFIRMED",
                message=classified["message"],
                status="UNCONFIRMED",
                extra={
                    "submitted": True,
                    "dry_run": False,
                    "idempotency_key": clean_key,
                    "idempotent_replay": False,
                    "amt_mode": validated["amt_mode"],
                    "amount_thb": validated["amount_thb"],
                    "tran_date": validated["tran_date"],
                    "bank_display": validated["bank_display"],
                    "reference_no": None,
                },
            )
            _save_idempotent_record(clean_key, "kss", unconfirmed)
            _append_audit_event(
                broker="kss", account="margin", action="withdraw_execute",
                amount=validated["amount_thb"], status="UNCONFIRMED",
                error_code="UNCONFIRMED", dry_run=False, idempotency_key=clean_key,
            )
            return unconfirmed

        except FundsServiceError as exc:
            res = _error_payload(
                broker="kss", account="margin", code=exc.code, message=exc.message, status=exc.code,
                extra={"submitted": False, "dry_run": dry, "idempotency_key": clean_key, "idempotent_replay": False},
            )
            _append_audit_event(
                broker="kss", account="margin", action="withdraw_execute",
                amount=amount, status=exc.code, error_code=exc.code,
                dry_run=dry, idempotency_key=clean_key,
            )
            return res
        except ConnectionError as exc:
            res = _error_payload(
                broker="kss", account="margin", code="CDP_OFFLINE", message=str(exc), status="CDP_OFFLINE",
                extra={"submitted": False, "dry_run": dry, "idempotency_key": clean_key, "idempotent_replay": False},
            )
            _append_audit_event(
                broker="kss", account="margin", action="withdraw_execute",
                amount=amount, status="CDP_OFFLINE", error_code="CDP_OFFLINE",
                dry_run=dry, idempotency_key=clean_key,
            )
            return res
        except Exception as exc:
            logger.warning("execute_kss_withdraw failed (%s)", type(exc).__name__)
            res = _error_payload(
                broker="kss", account="margin", code="UNCONFIRMED",
                message=f"เกิดข้อผิดพลาดระหว่างดำเนินการถอนเงิน KSS ({type(exc).__name__})",
                status="UNCONFIRMED",
                extra={"submitted": False, "dry_run": dry, "idempotency_key": clean_key, "idempotent_replay": False},
            )
            _append_audit_event(
                broker="kss", account="margin", action="withdraw_execute",
                amount=amount, status="UNCONFIRMED", error_code="UNCONFIRMED",
                dry_run=dry, idempotency_key=clean_key,
            )
            return res


# --------------------------------------------------------------------------- #
# Liberator Operations (Broker-isolated: Liberator Cash Balance ONLY)
# --------------------------------------------------------------------------- #
def classify_liberator_eservice_page(final_url: str, body_text: str) -> Tuple[str, Optional[str], Optional[str]]:
    """Classify Liberator eService page state from final URL and rendered body text."""
    path = urlparse(final_url or "").path.lower()
    body_low = (body_text or "").lower()
    if "/outoftime" in path or "นอกเวลาทำการ" in (body_text or "") or "out of time" in body_low:
        return (
            "OUT_OF_HOURS",
            "OUT_OF_HOURS",
            "Liberator eService อยู่นอกเวลาทำการ (เปิดบริการ จ.-ศ. 08:30–16:45 น. ไม่รวมวันหยุด)",
        )
    if (
        "/unauthorized" in path
        or "กรุณา login" in body_low
        or "unauthorized" in body_low
        or "/login" in path
    ):
        return (
            "SESSION_EXPIRED",
            "SESSION_EXPIRED",
            "เซสชัน Liberator หมดอายุ กรุณาเข้าสู่ระบบใหม่ที่หน้า Brokers",
        )
    return "READY", None, None


async def _extract_liberator_api_token(ctx: Any) -> Optional[str]:
    """Read cookie:api-token from Liberator browser context (never logs token)."""
    try:
        cookies = await ctx.cookies()
    except Exception:
        return None
    for c in cookies or []:
        domain = str(c.get("domain") or "").lower()
        name = str(c.get("name") or "").lower()
        val = str(c.get("value") or "").strip()
        if "liberator" in domain and name == "api-token" and val:
            return val
    return None


async def _resolve_liberator_eservice_urls(ctx: Any, token: str) -> Dict[str, str]:
    """Fetch /va/config -> result.eService.{deposit, withdraw} with clean fallbacks."""
    urls = {
        "deposit": LIBERATOR_ESERVICE_DEPOSIT_FALLBACK,
        "withdraw": LIBERATOR_ESERVICE_WITHDRAW_FALLBACK,
    }
    for p in getattr(ctx, "pages", []) or []:
        if "webtrade.liberator.co.th" in (getattr(p, "url", "") or "").lower():
            try:
                cfg = await p.evaluate(
                    """async (args) => {
                        const r = await fetch(args.url, {
                            headers: { 'content-type': 'application/json', 'authorization': 'Bearer ' + args.tok },
                        });
                        if (!r.ok) return null;
                        const j = await r.json();
                        return j?.result?.eService || null;
                    }""",
                    {"url": LIBERATOR_CONFIG_URL, "tok": token},
                )
                if isinstance(cfg, dict):
                    if cfg.get("deposit"):
                        urls["deposit"] = str(cfg["deposit"])
                    if cfg.get("withdraw"):
                        urls["withdraw"] = str(cfg["withdraw"])
                    return urls
            except Exception:
                break
    return urls


async def _read_liberator_passive_cash_note(ctx: Any, temp_page: Any) -> Dict[str, Optional[float]]:
    """Best-effort passive DOM read of WebTrade Cash/Line Available for reference note ONLY.

    NEVER used to populate ``withdrawable_thb`` (settled withdrawable cash != line available).
    """
    out: Dict[str, Optional[float]] = {"cash_balance_ref_thb": None, "line_available_ref_thb": None}
    for p in getattr(ctx, "pages", []) or []:
        if p is temp_page:
            continue
        if "webtrade.liberator.co.th" not in (getattr(p, "url", "") or "").lower():
            continue
        try:
            txt = await p.evaluate("() => (document.body ? document.body.innerText : '').slice(0, 4000)")
            if not txt:
                continue
            m_cb = re.search(r"Cash\s*Balance\s*:?\s*([\d,]+(?:\.\d+)?)", txt, re.I)
            m_la = re.search(r"Line\s*Available\s*:?\s*([\d,]+(?:\.\d+)?)", txt, re.I)
            if m_cb:
                out["cash_balance_ref_thb"] = _parse_thb_number(m_cb.group(1))
            if m_la:
                out["line_available_ref_thb"] = _parse_thb_number(m_la.group(1))
            if out["cash_balance_ref_thb"] is not None or out["line_available_ref_thb"] is not None:
                return out
        except Exception:
            continue
    return out


async def _probe_liberator_eservice_on_page(
    ctx: Any,
    temp_page: Any,
    route_name: str,
) -> Dict[str, Any]:
    token = await _extract_liberator_api_token(ctx)
    if not token:
        return {
            "session_status": "SESSION_EXPIRED",
            "error_code": "SESSION_EXPIRED",
            "error": "ไม่พบ session token ของ Liberator กรุณาเข้าสู่ระบบใหม่ที่หน้า Brokers",
        }

    urls = await _resolve_liberator_eservice_urls(ctx, token)
    base_url = urls.get(route_name) or (
        LIBERATOR_ESERVICE_DEPOSIT_FALLBACK if route_name == "deposit" else LIBERATOR_ESERVICE_WITHDRAW_FALLBACK
    )
    sep = "&" if "?" in base_url else "?"
    target_url = f"{base_url}{sep}token={token}&lang=th&theme=dark"

    await temp_page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
    try:
        await temp_page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass

    final_url = getattr(temp_page, "url", "") or ""
    body_text = ""
    try:
        body_text = await temp_page.evaluate(
            "() => (document.body ? document.body.innerText : '').trim().slice(0, 1200)"
        )
    except Exception:
        pass

    sess_status, err_code, err_msg = classify_liberator_eservice_page(final_url, body_text)
    return {
        "session_status": sess_status,
        "error_code": err_code,
        "error": err_msg,
        "final_path": urlparse(final_url).path if final_url else "",
    }


def _build_liberator_status_dict(
    *,
    session_status: str,
    error_code: Optional[str] = None,
    error: Optional[str] = None,
    withdrawable_thb: Optional[float] = None,
    bank_accounts: Optional[List[Dict[str, Any]]] = None,
    effective_date: Optional[str] = None,
    cash_ref: Optional[Dict[str, Optional[float]]] = None,
) -> Dict[str, Any]:
    ref = cash_ref or {}
    return {
        "broker": "lib",
        "account": "cash",
        "side_role": "long",
        "label": "Liberator · Cash Balance",
        "account_no_masked": _lib_configured_account_masked(),
        "session_status": session_status,
        "form_probed": bool(LIBERATOR_ESERVICE_FORM_PROBED),
        "deposit": {
            "mode": "dynamic_qr",
            "supported": True,
            "min_thb": 1.0,
            "max_thb": LIBERATOR_DEPOSIT_MAX_THB,
            "cutoff_note": "เงินเข้า ~15 นาที · 08:30–12:30 / 13:30–16:45 · สูงสุด 2,000,000 บาท/วัน",
        },
        "withdraw": {
            "mode": "e_service",
            "supported": True,
            "withdrawable_thb": withdrawable_thb,  # NEVER fabricated from line_available!
            "cash_balance_ref_thb": ref.get("cash_balance_ref_thb"),
            "line_available_ref_thb": ref.get("line_available_ref_thb"),
            "min_thb": LIBERATOR_WITHDRAW_MIN_THB,
            "allow_withdraw_all": True,
            "bank_accounts": list(bank_accounts or []),
            "bank_display": (bank_accounts[0].get("display") if bank_accounts else None),
            "effective_date": effective_date,
            "pin_required": None,
            "cutoff_note": "ขั้นต่ำ 3,000 บาท (หรือถอนทั้งหมด) · รับเงิน T+1 / T+2",
        },
        "business_hours_note": "เปิดบริการ จ.-ศ. 08:30–16:45 น. (ไม่รวมวันหยุดตลาด)",
        "error_code": error_code,
        "error": redact_sensitive_text(error) if error else None,
        "as_of": _utc_iso(),
    }


async def _fetch_liberator_status_unlocked(force_refresh: bool = False) -> Dict[str, Any]:
    if not force_refresh:
        cached = _cache_get("lib_status")
        if cached is not None:
            return cached

    cdp_url = cdp_url_for("liberator")
    if not is_cdp_available(cdp_url):
        return _build_liberator_status_dict(
            session_status="CDP_OFFLINE",
            error_code="CDP_OFFLINE",
            error="Liberator CDP (port 9334) ออฟไลน์ — กรุณาเปิด session ที่หน้า Brokers ก่อน",
        )

    try:
        async with open_temp_cdp_page("liberator") as (ctx, temp_page):
            cash_ref = await _read_liberator_passive_cash_note(ctx, temp_page)
            probe = await _probe_liberator_eservice_on_page(ctx, temp_page, "withdraw")
        res = _build_liberator_status_dict(
            session_status=probe["session_status"],
            error_code=probe.get("error_code"),
            error=probe.get("error"),
            withdrawable_thb=None,  # Honest Anti-Mock: never fabricate from cash_ref
            cash_ref=cash_ref,
        )
        _cache_set("lib_status", res)
        return res
    except ConnectionError as exc:
        return _build_liberator_status_dict(
            session_status="CDP_OFFLINE",
            error_code="CDP_OFFLINE",
            error=str(exc),
        )
    except Exception as exc:
        logger.warning("get_liberator_funds_status failed (%s)", type(exc).__name__)
        return _build_liberator_status_dict(
            session_status="ERROR",
            error_code="LIB_PROBE_ERROR",
            error=f"อ่านสถานะ eService ของ Liberator ไม่สำเร็จ ({type(exc).__name__})",
        )


async def get_liberator_funds_status(force_refresh: bool = False) -> Dict[str, Any]:
    """Return live Liberator Cash Balance eService status (never fabricates withdrawable cash)."""
    if not force_refresh:
        cached = _cache_get("lib_status")
        if cached is not None:
            return cached
    async with lock_for("liberator", "eservice"):
        return await _fetch_liberator_status_unlocked(force_refresh=force_refresh)


async def generate_liberator_deposit_qr(
    amount_thb: Optional[float],
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Validate amount and check live Liberator /eservice/deposit to generate Dynamic QR."""
    if (
        amount_thb is None
        or not isinstance(amount_thb, (int, float))
        or not math.isfinite(float(amount_thb))
        or float(amount_thb) <= 0
        or float(amount_thb) > LIBERATOR_DEPOSIT_MAX_THB
    ):
        res = _error_payload(
            broker="lib",
            account="cash",
            code="INVALID_AMOUNT",
            message=f"จำนวนเงินฝาก Liberator ต้องมากกว่า 0 และไม่เกิน {LIBERATOR_DEPOSIT_MAX_THB:,.0f} บาท",
            status="VALIDATION_FAILED",
        )
        _append_audit_event(
            broker="lib", account="cash", action="deposit_qr",
            amount=amount_thb if isinstance(amount_thb, (int, float)) else None,
            status="VALIDATION_FAILED", error_code="INVALID_AMOUNT",
        )
        return res

    amt = round(float(amount_thb), 2)
    async with lock_for("liberator", "eservice"):
        cdp_url = cdp_url_for("liberator")
        if not is_cdp_available(cdp_url):
            res = _error_payload(
                broker="lib", account="cash", code="CDP_OFFLINE",
                message="Liberator CDP (port 9334) ออฟไลน์ — กรุณาเปิด session ที่หน้า Brokers ก่อน",
                status="CDP_OFFLINE",
            )
            _append_audit_event(
                broker="lib", account="cash", action="deposit_qr",
                amount=amt, status="CDP_OFFLINE", error_code="CDP_OFFLINE",
            )
            return res

        try:
            async with open_temp_cdp_page("liberator") as (ctx, temp_page):
                probe = await _probe_liberator_eservice_on_page(ctx, temp_page, "deposit")
        except ConnectionError as exc:
            res = _error_payload(
                broker="lib", account="cash", code="CDP_OFFLINE",
                message=str(exc), status="CDP_OFFLINE",
            )
            _append_audit_event(
                broker="lib", account="cash", action="deposit_qr",
                amount=amt, status="CDP_OFFLINE", error_code="CDP_OFFLINE",
            )
            return res
        except Exception as exc:
            res = _error_payload(
                broker="lib", account="cash", code="UNCONFIRMED",
                message=f"เชื่อมต่อหน้าฝากเงิน Liberator ไม่สำเร็จ ({type(exc).__name__})",
                status="UNCONFIRMED",
            )
            _append_audit_event(
                broker="lib", account="cash", action="deposit_qr",
                amount=amt, status="UNCONFIRMED", error_code="UNCONFIRMED",
            )
            return res

        if probe["session_status"] == "OUT_OF_HOURS":
            res = _error_payload(
                broker="lib", account="cash", code="OUT_OF_HOURS",
                message=probe["error"] or "Liberator eService อยู่นอกเวลาทำการ (จ.-ศ. 08:30–16:45 น.)",
                status="OUT_OF_HOURS",
                extra={"amount_thb": amt},
            )
            _append_audit_event(
                broker="lib", account="cash", action="deposit_qr",
                amount=amt, status="OUT_OF_HOURS", error_code="OUT_OF_HOURS",
            )
            return res

        if probe["session_status"] == "SESSION_EXPIRED":
            res = _error_payload(
                broker="lib", account="cash", code="SESSION_EXPIRED",
                message=probe["error"] or "เซสชัน Liberator หมดอายุ กรุณาเข้าสู่ระบบใหม่ที่หน้า Brokers",
                status="SESSION_EXPIRED",
                extra={"amount_thb": amt},
            )
            _append_audit_event(
                broker="lib", account="cash", action="deposit_qr",
                amount=amt, status="SESSION_EXPIRED", error_code="SESSION_EXPIRED",
            )
            return res

        if not LIBERATOR_ESERVICE_FORM_PROBED:
            res = _error_payload(
                broker="lib",
                account="cash",
                code="PENDING_BUSINESS_HOURS_PROBE",
                message="รอเก็บ selector ฟอร์ม Liberator ในเวลาทำการ จ.-ศ. 08:30–16:45 น.",
                status="PENDING_BUSINESS_HOURS_PROBE",
                extra={"amount_thb": amt, "form_probed": False},
            )
            _append_audit_event(
                broker="lib", account="cash", action="deposit_qr",
                amount=amt, status="PENDING_BUSINESS_HOURS_PROBE",
                error_code="PENDING_BUSINESS_HOURS_PROBE",
            )
            return res

        # Anti-Mock: until real selectors are implemented after business-hours probe, never fake QR
        res = _error_payload(
            broker="lib",
            account="cash",
            code="UNCONFIRMED",
            message="ยังไม่พบ selector สร้าง QR ของ Liberator ที่ยืนยันแล้ว — กรุณารัน probe_eservice_funds.py",
            status="UNCONFIRMED",
            extra={"amount_thb": amt},
        )
        _append_audit_event(
            broker="lib", account="cash", action="deposit_qr",
            amount=amt, status="UNCONFIRMED", error_code="UNCONFIRMED",
        )
        return res


def _validate_liberator_withdraw_rules(
    *,
    amount: Optional[float],
    withdraw_all: bool,
    withdrawable_thb: Optional[float],
) -> Tuple[Optional[float], Optional[Dict[str, Any]]]:
    """Enforce Liberator withdraw rules: min 3,000 THB unless withdraw_all=True."""
    if withdraw_all:
        if withdrawable_thb is not None and withdrawable_thb <= 0:
            return None, _error_payload(
                broker="lib", account="cash", code="INSUFFICIENT_BALANCE",
                message="ยอดเงินที่สามารถถอนได้เป็น 0.00 บาท",
                status="VALIDATION_FAILED",
            )
        return withdrawable_thb, None

    if amount is None or not isinstance(amount, (int, float)) or not math.isfinite(float(amount)) or float(amount) <= 0:
        return None, _error_payload(
            broker="lib", account="cash", code="INVALID_AMOUNT",
            message="กรุณาระบุจำนวนเงินถอนให้มากกว่า 0 บาท หรือเลือก 'ถอนทั้งหมด'",
            status="VALIDATION_FAILED",
        )
    amt = round(float(amount), 2)
    if amt < LIBERATOR_WITHDRAW_MIN_THB:
        return None, _error_payload(
            broker="lib", account="cash", code="MIN_WITHDRAW_NOT_MET",
            message=f"ยอดถอนขั้นต่ำของ Liberator คือ {LIBERATOR_WITHDRAW_MIN_THB:,.0f} บาท (หรือเลือก 'ถอนทั้งหมด')",
            status="VALIDATION_FAILED",
        )
    if withdrawable_thb is not None and amt > withdrawable_thb:
        return None, _error_payload(
            broker="lib", account="cash", code="EXCEEDS_WITHDRAWABLE",
            message=f"ยอดถอน {amt:,.2f} บาท เกินยอดที่สามารถถอนได้ {withdrawable_thb:,.2f} บาท",
            status="VALIDATION_FAILED",
        )
    return amt, None


async def preview_liberator_withdraw(
    *,
    amount: Optional[float] = None,
    bank_account_id: Optional[str] = None,
    withdraw_all: bool = False,
) -> Dict[str, Any]:
    """Validate rules & preview a Liberator Cash Balance withdrawal."""
    # Pre-check amount rules first so clear user-input errors return immediately
    _, pre_err = _validate_liberator_withdraw_rules(
        amount=amount, withdraw_all=withdraw_all, withdrawable_thb=None,
    )
    if pre_err is not None:
        _append_audit_event(
            broker="lib", account="cash", action="withdraw_preview",
            amount=amount, status="VALIDATION_FAILED", error_code=pre_err["error_code"],
            dry_run=bool(settings.DRY_RUN_MODE),
        )
        return pre_err

    st = await get_liberator_funds_status(force_refresh=True)
    if st.get("session_status") != "READY":
        res = _error_payload(
            broker="lib",
            account="cash",
            code=st.get("error_code") or st.get("session_status") or "ERROR",
            message=st.get("error") or "ไม่สามารถเข้าหน้าถอนเงิน Liberator eService ได้",
            status=st.get("session_status") or "ERROR",
        )
        _append_audit_event(
            broker="lib", account="cash", action="withdraw_preview",
            amount=amount, status=res["status"], error_code=res["error_code"],
            dry_run=bool(settings.DRY_RUN_MODE),
        )
        return res

    wd = st.get("withdraw") or {}
    withdrawable_thb = wd.get("withdrawable_thb")
    resolved_amt, err = _validate_liberator_withdraw_rules(
        amount=amount, withdraw_all=withdraw_all, withdrawable_thb=withdrawable_thb,
    )
    if err is not None:
        _append_audit_event(
            broker="lib", account="cash", action="withdraw_preview",
            amount=amount, status="VALIDATION_FAILED", error_code=err["error_code"],
            dry_run=bool(settings.DRY_RUN_MODE),
        )
        return err

    warnings: List[str] = []
    if not LIBERATOR_ESERVICE_FORM_PROBED:
        warnings.append("รอเก็บ selector ฟอร์ม Liberator ในเวลาทำการ จ.-ศ. 08:30–16:45 น. (ส่งจริงยังไม่เปิด)")

    preview: Dict[str, Any] = {
        "ok": True,
        "status": "PREVIEW_OK",
        "dry_run_mode": bool(settings.DRY_RUN_MODE),
        "broker": "lib",
        "account": "cash",
        "account_label": "Liberator · Cash Balance",
        "account_no_masked": st.get("account_no_masked"),
        "amount_thb": resolved_amt,
        "withdraw_all": bool(withdraw_all),
        "bank_account_id": bank_account_id,
        "bank_display": wd.get("bank_display"),
        "withdrawable_thb": withdrawable_thb,
        "min_thb": LIBERATOR_WITHDRAW_MIN_THB,
        "effective_date": wd.get("effective_date"),
        "form_probed": bool(LIBERATOR_ESERVICE_FORM_PROBED),
        "warnings": warnings,
        "code": None,
        "error_code": None,
        "message": "ตรวจสอบเงื่อนไขถอนเงิน Liberator ผ่านแล้ว — กรุณายืนยันคำสั่ง",
        "error": None,
        "as_of": _utc_iso(),
    }
    _append_audit_event(
        broker="lib", account="cash", action="withdraw_preview",
        amount=resolved_amt, status="PREVIEW_OK", dry_run=bool(settings.DRY_RUN_MODE),
        detail={"withdraw_all": bool(withdraw_all)},
    )
    return preview


async def execute_liberator_withdraw(
    *,
    amount: Optional[float] = None,
    bank_account_id: Optional[str] = None,
    withdraw_all: bool = False,
    idempotency_key: str = "",
    confirm: bool = False,
    dry_run: Optional[bool] = None,
) -> Dict[str, Any]:
    """Execute (or DRY_RUN) a Liberator Cash Balance withdrawal."""
    clean_key = str(idempotency_key or "").strip()
    if confirm is not True:
        return _error_payload(
            broker="lib", account="cash", code="CONFIRM_REQUIRED",
            message="ต้องยืนยันคำสั่ง (confirm=true) ก่อนส่งคำสั่งถอนเงิน",
        )
    if not clean_key:
        return _error_payload(
            broker="lib", account="cash", code="IDEMPOTENCY_KEY_REQUIRED",
            message="ต้องระบุ idempotency_key เพื่อป้องกันการถอนเงินซ้ำ",
        )

    prev = _get_idempotent_record(clean_key)
    if prev is not None:
        replay = {**prev, "idempotent_replay": True}
        _append_audit_event(
            broker="lib", account="cash", action="withdraw_execute",
            amount=replay.get("amount_thb"), status=str(replay.get("status") or "REPLAY"),
            dry_run=replay.get("dry_run"), idempotency_key=clean_key, idempotent_replay=True,
        )
        return replay

    dry = bool(settings.DRY_RUN_MODE) if dry_run is None else bool(dry_run)

    # Rule validation before touching CDP
    _, pre_err = _validate_liberator_withdraw_rules(
        amount=amount, withdraw_all=withdraw_all, withdrawable_thb=None,
    )
    if pre_err is not None:
        pre_err["submitted"] = False
        pre_err["dry_run"] = dry
        pre_err["idempotent_replay"] = False
        _append_audit_event(
            broker="lib", account="cash", action="withdraw_execute",
            amount=amount, status="VALIDATION_FAILED", error_code=pre_err["error_code"],
            dry_run=dry, idempotency_key=clean_key,
        )
        return pre_err

    async with lock_for("liberator", "eservice"):
        prev = _get_idempotent_record(clean_key)
        if prev is not None:
            replay = {**prev, "idempotent_replay": True}
            _append_audit_event(
                broker="lib", account="cash", action="withdraw_execute",
                amount=replay.get("amount_thb"), status=str(replay.get("status") or "REPLAY"),
                dry_run=replay.get("dry_run"), idempotency_key=clean_key, idempotent_replay=True,
            )
            return replay

        st = await _fetch_liberator_status_unlocked(force_refresh=True)
        if st.get("session_status") != "READY":
            res = _error_payload(
                broker="lib",
                account="cash",
                code=st.get("error_code") or st.get("session_status") or "ERROR",
                message=st.get("error") or "ไม่สามารถเข้าหน้าถอนเงิน Liberator eService ได้",
                status=st.get("session_status") or "ERROR",
                extra={
                    "submitted": False,
                    "dry_run": dry,
                    "idempotency_key": clean_key,
                    "idempotent_replay": False,
                },
            )
            _append_audit_event(
                broker="lib", account="cash", action="withdraw_execute",
                amount=amount, status=res["status"], error_code=res["error_code"],
                dry_run=dry, idempotency_key=clean_key,
            )
            return res

        wd = st.get("withdraw") or {}
        withdrawable_thb = wd.get("withdrawable_thb")
        resolved_amt, err = _validate_liberator_withdraw_rules(
            amount=amount, withdraw_all=withdraw_all, withdrawable_thb=withdrawable_thb,
        )
        if err is not None:
            err["submitted"] = False
            err["dry_run"] = dry
            err["idempotent_replay"] = False
            _append_audit_event(
                broker="lib", account="cash", action="withdraw_execute",
                amount=amount, status="VALIDATION_FAILED", error_code=err["error_code"],
                dry_run=dry, idempotency_key=clean_key,
            )
            return err

        if dry:
            result: Dict[str, Any] = {
                "ok": True,
                "status": "DRY_RUN",
                "submitted": False,
                "dry_run": True,
                "idempotency_key": clean_key,
                "idempotent_replay": False,
                "broker": "lib",
                "account": "cash",
                "account_label": "Liberator · Cash Balance",
                "account_no_masked": st.get("account_no_masked"),
                "amount_thb": resolved_amt,
                "withdraw_all": bool(withdraw_all),
                "bank_account_id": bank_account_id,
                "bank_display": wd.get("bank_display"),
                "reference_no": None,
                "form_probed": bool(LIBERATOR_ESERVICE_FORM_PROBED),
                "code": None,
                "error_code": None,
                "message": "DRY_RUN_MODE เปิดอยู่ — ตรวจสอบเงื่อนไขการถอน Liberator ผ่านแล้ว (ไม่มีการส่งคำสั่งจริง)",
                "error": None,
                "as_of": _utc_iso(),
            }
            _save_idempotent_record(clean_key, "lib", result)
            _append_audit_event(
                broker="lib", account="cash", action="withdraw_execute",
                amount=resolved_amt, status="DRY_RUN", dry_run=True,
                idempotency_key=clean_key, detail={"withdraw_all": bool(withdraw_all)},
            )
            return result

        if not LIBERATOR_ESERVICE_FORM_PROBED:
            res = _error_payload(
                broker="lib",
                account="cash",
                code="PENDING_BUSINESS_HOURS_PROBE",
                message="รอเก็บ selector ฟอร์ม Liberator ในเวลาทำการ จ.-ศ. 08:30–16:45 น.",
                status="PENDING_BUSINESS_HOURS_PROBE",
                extra={
                    "submitted": False,
                    "dry_run": False,
                    "idempotency_key": clean_key,
                    "idempotent_replay": False,
                    "amount_thb": resolved_amt,
                    "withdraw_all": bool(withdraw_all),
                    "form_probed": False,
                },
            )
            _append_audit_event(
                broker="lib", account="cash", action="withdraw_execute",
                amount=resolved_amt, status="PENDING_BUSINESS_HOURS_PROBE",
                error_code="PENDING_BUSINESS_HOURS_PROBE", dry_run=False,
                idempotency_key=clean_key,
            )
            return res

        res = _error_payload(
            broker="lib",
            account="cash",
            code="UNCONFIRMED",
            message="ยังไม่พบ selector ส่งคำสั่งถอนเงินของ Liberator ที่ยืนยันแล้ว",
            status="UNCONFIRMED",
            extra={
                "submitted": False,
                "dry_run": False,
                "idempotency_key": clean_key,
                "idempotent_replay": False,
            },
        )
        _append_audit_event(
            broker="lib", account="cash", action="withdraw_execute",
            amount=resolved_amt, status="UNCONFIRMED", error_code="UNCONFIRMED",
            dry_run=False, idempotency_key=clean_key,
        )
        return res


# --------------------------------------------------------------------------- #
# Unified Public Dispatchers (used by MiniApp REST endpoints)
# --------------------------------------------------------------------------- #
async def get_funds_status(refresh: bool = False) -> Dict[str, Any]:
    """Fetch live funds status for both locked accounts (`lib:cash` & `kss:margin`)."""
    lib_status, kss_status = await asyncio.gather(
        get_liberator_funds_status(force_refresh=refresh),
        get_kss_funds_status(force_refresh=refresh),
    )
    return {
        "ok": True,
        "dry_run_mode": bool(settings.DRY_RUN_MODE),
        "routing_locked": True,
        "accounts": {
            "lib": lib_status,
            "kss": kss_status,
        },
    }


async def generate_deposit_qr(
    broker: str,
    *,
    amount: Optional[float] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    b = (broker or "").strip().lower()
    if b in ("kss", "krungsri", "trademan"):
        return await get_kss_deposit_qr(force_refresh=force_refresh)
    if b in ("lib", "liberator"):
        return await generate_liberator_deposit_qr(amount_thb=amount, force_refresh=force_refresh)
    return _error_payload(
        broker=b or "unknown",
        account="unknown",
        code="UNSUPPORTED_BROKER",
        message=f"ไม่รองรับโบรกเกอร์ '{broker}' (รองรับเฉพาะ lib และ kss)",
    )


async def preview_withdraw(
    broker: str,
    *,
    amount: Optional[float] = None,
    bank_account_id: Optional[str] = None,
    withdraw_all: bool = False,
    amt_mode: str = "AMT",
    tran_date: Optional[str] = None,
) -> Dict[str, Any]:
    b = (broker or "").strip().lower()
    if b in ("kss", "krungsri", "trademan"):
        return await preview_kss_withdraw(
            amount=amount, amt_mode=amt_mode, tran_date=tran_date,
        )
    if b in ("lib", "liberator"):
        return await preview_liberator_withdraw(
            amount=amount, bank_account_id=bank_account_id, withdraw_all=withdraw_all,
        )
    return _error_payload(
        broker=b or "unknown",
        account="unknown",
        code="UNSUPPORTED_BROKER",
        message=f"ไม่รองรับโบรกเกอร์ '{broker}' (รองรับเฉพาะ lib และ kss)",
    )


async def execute_withdraw(
    broker: str,
    *,
    amount: Optional[float] = None,
    bank_account_id: Optional[str] = None,
    withdraw_all: bool = False,
    amt_mode: str = "AMT",
    tran_date: Optional[str] = None,
    idempotency_key: str = "",
    confirm: bool = False,
    dry_run: Optional[bool] = None,
) -> Dict[str, Any]:
    b = (broker or "").strip().lower()
    if b in ("kss", "krungsri", "trademan"):
        return await execute_kss_withdraw(
            amount=amount,
            amt_mode=amt_mode,
            tran_date=tran_date,
            idempotency_key=idempotency_key,
            confirm=confirm,
            dry_run=dry_run,
        )
    if b in ("lib", "liberator"):
        return await execute_liberator_withdraw(
            amount=amount,
            bank_account_id=bank_account_id,
            withdraw_all=withdraw_all,
            idempotency_key=idempotency_key,
            confirm=confirm,
            dry_run=dry_run,
        )
    return _error_payload(
        broker=b or "unknown",
        account="unknown",
        code="UNSUPPORTED_BROKER",
        message=f"ไม่รองรับโบรกเกอร์ '{broker}' (รองรับเฉพาะ lib และ kss)",
    )
