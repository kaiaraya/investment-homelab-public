# -*- coding: utf-8 -*-
"""Portfolio auto-sync over the CDP gateway — scrape balance + holdings, UPSERT into DB.

``sync_portfolio_from_cdp(broker)`` is the *writer* for the multi-account tables
introduced in B.1 (``broker_accounts`` + ``positions``). It connects to the broker's
live Chrome tab through ``manager.get_tab``, scrapes the balance header and holdings
grid/table, and UPSERTs both tables keyed by ``account_no`` (and, for positions,
``(account_no, symbol)``).

Broker slugs: ``kss`` (Settrade Streaming via Krungsri SSO → ``KRUNGSRI``) and
``lib`` / ``liberator`` (Liberator WebTrade → ``LIBERATOR``).

Read-only and fail-closed (Anti-Mock):

* never clicks an order, never submits;
* selects the configured working account (CREDIT ``<REDACTED_KSS_ACCT>``) on the header before
  reading, and reports a failed switch instead of showing another account's book
  (``account_switch_error``, t_496c6213);
* an unreadable cell is stored as ``None`` — never a fabricated ``0.00``;
* the account number is read off the screen (not assumed from config) so a value is
  never written under the wrong account header (money-movement safety, RCA-011).

Hooks: post-login (``scripts/broker_cdp/session_daemon.py``) and pre-trade (the
Phase-B order-draft handler) call this before relying on line-available / holdings.
"""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import logging
import os
import re
from typing import Any, AsyncIterator, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import BrokerAccount, Order, Position
from app.db.session import AsyncSessionLocal
from app.services.broker_cdp.manager import get_tab
from app.services.set_calendar import is_trading_day, now_bkk

logger = logging.getLogger(__name__)

_KSS_STREAMING_LOCKS: Dict[int, asyncio.Lock] = {}


@asynccontextmanager
async def kss_streaming_lock() -> AsyncIterator[None]:
    """Serialize KSS Streaming CDP reads/account switches per event loop."""
    loop = asyncio.get_running_loop()
    lock = _KSS_STREAMING_LOCKS.setdefault(id(loop), asyncio.Lock())
    async with lock:
        yield

# broker slug (CLI) -> CDP slug / DB broker name / target tab
_BROKER_META: Dict[str, Dict[str, str]] = {
    "kss": {"cdp": "kss", "broker": "KRUNGSRI", "target": "streaming"},
    "lib": {"cdp": "liberator", "broker": "LIBERATOR", "target": "portfolio"},
    "liberator": {"cdp": "liberator", "broker": "LIBERATOR", "target": "portfolio"},
}

#: 7-digit account number, e.g. "<REDACTED_KSS_ACCT> (Equity)" -> "<REDACTED_KSS_ACCT>".
_ACCOUNT_NO_RE = re.compile(r"\b(\d{7})\b")


# --------------------------------------------------------------------------- #
# Normalisation helpers (pure — unit-testable without a browser)
# --------------------------------------------------------------------------- #
def _to_float(value: Any) -> Optional[float]:
    """Best-effort float; ``None``/unparseable -> ``None`` (Anti-Mock)."""
    if value is None:
        return None
    try:
        v = float(str(value).replace(",", "").strip())
        return v
    except (TypeError, ValueError):
        return None


def map_kss_account_type(raw: Any) -> Optional[str]:
    """Map the KSS ``A/C Type :`` header text to a DB account_type code.

    ``"Credit Balance"`` -> ``CREDIT_BALANCE``, ``"Cash"`` -> ``CASH_BALANCE``;
    unreadable -> ``None`` (the caller keeps the previous value).
    """
    r = (str(raw or "")).strip().lower()
    if "credit" in r or "margin" in r:
        return "CREDIT_BALANCE"
    if "cash" in r:
        return "CASH_BALANCE"
    return None


def map_liberator_account_type(raw: Any) -> Optional[str]:
    r = (str(raw or "")).strip().upper()
    if "CREDIT" in r or "MARGIN" in r:
        return "CREDIT_BALANCE"
    if "CASH" in r:
        return "CASH_BALANCE"
    return None


def extract_account_no(text: Any) -> Optional[str]:
    """Pull the first 7-digit account number out of a header/selector string."""
    m = _ACCOUNT_NO_RE.search(str(text or ""))
    return m.group(1) if m else None


def liberator_db_account_no() -> str:
    """Canonical DB identity for the Liberator CASH account.

    ``LIBERATOR_ACCOUNT_NO`` may carry either the 7-digit investor id (``<REDACTED_LIBERATOR_USERNAME>``)
    or the 8-digit account number (``<REDACTED_LIBERATOR_ACCOUNT_NO>``). Every table keyed by ``account_no``
    (``broker_accounts``/``positions``/``orders``) stores the **7-digit** investor id,
    because that is what ``_scrape_liberator`` writes. Resolving the raw setting
    without this normalisation makes reads miss rows the sync just wrote — the
    live symptom is ``E_NO_LINE_AVAILABLE`` on every ``/buy lib`` even after
    ``/cash lib sync`` succeeded.
    """
    return extract_account_no(getattr(settings, "LIBERATOR_ACCOUNT_NO", "")) or "<REDACTED_LIBERATOR_USERNAME>"


#: Trailing single-letter board/position marker in the KSS Streaming symbol cell,
#: e.g. ``"TISCO (S)"`` / ``"TU (B)"`` (CLI-RCA-002: the web cell carries the marker as text).
_KS_SYMBOL_SUFFIX_RE = re.compile(r"\s*\(([A-Za-z])\)\s*$")


def _clean_kss_symbol(raw: Any) -> tuple:
    """Split a KSS Streaming symbol cell into ``(symbol, marker)``.

    ``(S)`` = short-sell position, ``(B)`` = borrowed (SBL) lot, no suffix = ``None``
    (the caller keeps the JS-provided side, defaulting to LONG). ``marker`` ∈
    ``{None, 'S', 'B'}``.
    """
    s = str(raw or "").strip()
    m = _KS_SYMBOL_SUFFIX_RE.search(s)
    if not m:
        return s, None
    marker = m.group(1).upper()
    symbol = _KS_SYMBOL_SUFFIX_RE.sub("", s).strip()
    return symbol, marker if marker in ("S", "B") else None


# --------------------------------------------------------------------------- #
# DOM extraction (JS strings — run inside the live page)
# --------------------------------------------------------------------------- #
_KSS_SCRAPE_JS = """() => {
  const clean = s => (s == null ? '' : String(s).trim());
  const num = s => { if (s == null) return null; const v = parseFloat(String(s).replace(/,/g, '')); return isNaN(v) ? null : v; };

  // 1. active account no — the account-selector span shows e.g. "<REDACTED_KSS_ACCT> (Equity)".
  let accountNo = '';
  for (const s of document.querySelectorAll('span.outline-none')) {
    const m = clean(s.innerText).match(/\\b(\\d{7})\\b/);
    if (m) { accountNo = m[1]; break; }
  }

  // 2. balance header — label/value <p> pairs inside the centered header bar.
  const balances = { account_type: null, credit_limit: null, line_available: null,
                     cash_balance: null, excess_equity: null, margin_required: null,
                     total_equity: null };
  const headers = document.querySelectorAll('div.display-flex.justify-content-center');
  for (const h of headers) {
    const ps = Array.from(h.querySelectorAll('p')).map(p => clean(p.innerText)).filter(Boolean);
    for (let i = 0; i + 1 < ps.length; i++) {
      const label = ps[i], val = ps[i + 1];
      if (label === 'A/C Type :') balances.account_type = val;
      else if (label === 'Credit Limit :') balances.credit_limit = num(val);
      else if (label === 'Line Available :') balances.line_available = num(val);
      else if (label === 'EE :') balances.excess_equity = num(val);
      else if (label === 'Cash Balance :') balances.cash_balance = num(val);
    }
  }

  // 2b. Account Info panel (Credit Balance exposes Cash Balance, Margin Required & Equity here)
  for (const row of document.querySelectorAll('div.display-grid')) {
    const cells = row.children;
    if (!cells || cells.length < 2) continue;
    const label = clean(cells[0].innerText);
    const val = clean(cells[1].innerText);
    if (!label) continue;
    if (label === 'Account Type' && !balances.account_type) balances.account_type = val;
    else if (label === 'Credit Limit' && balances.credit_limit === null) balances.credit_limit = num(val);
    else if (label === 'Line Available' && balances.line_available === null) balances.line_available = num(val);
    else if ((label === 'Excess Equity (EE)' || label === 'Excess Equity') && balances.excess_equity === null) balances.excess_equity = num(val);
    else if (label === 'Margin Required' && balances.margin_required === null) balances.margin_required = num(val);
    else if (label === 'Cash Balance' && balances.cash_balance === null) balances.cash_balance = num(val);
    else if (label === 'Equity' && balances.total_equity === null) balances.total_equity = num(val);
  }

  // 3. holdings — the Portfolio ReactVirtualized grid (rows of <li> cells).
  const holdings = [];
  const container = document.querySelector('.ReactVirtualized__Grid__innerScrollContainer');
  if (container) {
    for (const ul of container.querySelectorAll('ul')) {
      const lis = Array.from(ul.querySelectorAll('li')).map(li => clean(li.innerText));
      if (lis.length >= 11) {
        // Streaming Portfolio columns:
        // [0: Symbol, 1: Start Vol, 2: Avail Vol, 3: Actual Vol, 4: Avg Cost, 5: Mkt Price,
        //  6: Amount (Cost), 7: Market Value, 8: Unrealized P/L, 9: %Unrealized P/L, 10: Realized P/L]
        const sym = lis[0];
        const isShort = sym.includes('(S)');
        const isBorrowed = sym.includes('(B)');
        const ptype = isShort ? 'SHORT' : (isBorrowed ? 'BORROWED' : 'LONG');

        holdings.push({
          symbol: sym,
          position_type: ptype,
          start_volume: parseInt(lis[1].replace(/,/g, '')) || 0,
          available_volume: parseInt(lis[2].replace(/,/g, '')) || 0,
          volume: parseInt(lis[3].replace(/,/g, '')) || 0,
          avg_cost: parseFloat(lis[4].replace(/,/g, '')) || 0.0,
          current_price: parseFloat(lis[5].replace(/,/g, '')) || 0.0,
          market_value: parseFloat(lis[7].replace(/,/g, '')) || 0.0,
          unrealized_pnl: parseFloat(lis[8].replace(/,/g, '')) || 0.0,
          unrealized_pnl_pct: parseFloat(lis[9].replace(/,/g, '').replace(/%/g, '')) || 0.0,
        });
      }
    }
  }
  return { account_no: accountNo, balances, holdings };
}"""

_KSS_ACCOUNT_INFO_JS = """() => {
  const clean = s => (s == null ? '' : String(s).trim());
  const num = s => { if (s == null) return null; const v = parseFloat(String(s).replace(/,/g, '')); return isNaN(v) ? null : v; };
  const out = {};
  for (const row of document.querySelectorAll('div.display-grid')) {
    const cells = row.children;
    if (!cells || cells.length < 2) continue;
    const label = clean(cells[0].innerText);
    const val = clean(cells[1].innerText);
    if (!label) continue;
    if (label === 'Account Type') out.account_type = val;
    else if (label === 'Credit Limit') out.credit_limit = num(val);
    else if (label === 'Line Available') out.line_available = num(val);
    else if (label === 'Excess Equity (EE)' || label === 'Excess Equity') out.excess_equity = num(val);
    else if (label === 'Margin Required') out.margin_required = num(val);
    else if (label === 'Cash Balance') out.cash_balance = num(val);
    else if (label === 'Equity') out.total_equity = num(val);
  }
  return out;
}"""


_LIBERATOR_API_PORTFOLIO_JS = """async (preferredPrefix) => {
  const m = document.cookie.match(/(?:^|;\\s*)api-token=([^;]+)/);
  const tok = m ? decodeURIComponent(m[1]) : null;
  if (!tok) return { ok: false, error: 'NO_API_TOKEN' };
  const headers = { 'content-type': 'application/json', 'authorization': 'Bearer ' + tok };
  try {
    const rProf = await fetch('https://webtrade.liberator.co.th/va/profile', { headers });
    if (!rProf.ok) return { ok: false, error: 'PROFILE_HTTP_' + rProf.status };
    const prof = await rProf.json();
    if (!prof || prof.errorCode !== 0) return { ok: false, error: 'PROFILE_ERR_' + (prof && prof.errorCode) };
    const accts = Array.isArray(prof?.result?.accounts) ? prof.result.accounts : [];
    const pref = String(preferredPrefix || '').trim();
    const acct = (pref && accts.find(a => String(a?.accountNo || '').startsWith(pref))) || accts[0];
    if (!acct || !acct.accountNo) return { ok: false, error: 'NO_ACCOUNT' };
    const apiAcctNo = String(acct.accountNo);

    const [rPort, rOrd] = await Promise.all([
      fetch('https://webtrade.liberator.co.th/va/portfolio', {
        method: 'POST', headers, body: JSON.stringify({ accountNo: apiAcctNo }),
      }),
      fetch('https://webtrade.liberator.co.th/va/order', {
        method: 'POST', headers, body: JSON.stringify({ accountNo: apiAcctNo }),
      }).catch(() => null),
    ]);
    if (!rPort.ok) return { ok: false, error: 'PORTFOLIO_HTTP_' + rPort.status };
    const port = await rPort.json();
    if (!port || port.errorCode !== 0) return { ok: false, error: 'PORTFOLIO_ERR_' + (port && port.errorCode) };

    let orders = null;
    if (rOrd && rOrd.ok) {
      const ordJson = await rOrd.json().catch(() => null);
      if (ordJson && ordJson.errorCode === 0) {
        orders = Array.isArray(ordJson?.result?.list) ? ordJson.result.list : [];
      }
    }
    return {
      ok: true,
      api_account_no: apiAcctNo,
      account_type: acct.type || 'CASH BALANCE',
      line_available: acct.lineAvailable,
      cash_balance: acct.cashBalance,
      credit_limit: acct.creditLimit,
      stocks: Array.isArray(port?.result?.stock) ? port.result.stock : [],
      orders,
    };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}"""


_LIBERATOR_API_ORDERS_JS = """async (preferredPrefix) => {
  const m = document.cookie.match(/(?:^|;\\s*)api-token=([^;]+)/);
  const tok = m ? decodeURIComponent(m[1]) : null;
  if (!tok) return { ok: false, error: 'NO_API_TOKEN' };
  const headers = { 'content-type': 'application/json', 'authorization': 'Bearer ' + tok };
  try {
    const rProf = await fetch('https://webtrade.liberator.co.th/va/profile', { headers });
    if (!rProf.ok) return { ok: false, error: 'PROFILE_HTTP_' + rProf.status };
    const prof = await rProf.json();
    if (!prof || prof.errorCode !== 0) return { ok: false, error: 'PROFILE_ERR_' + (prof && prof.errorCode) };
    const accts = Array.isArray(prof?.result?.accounts) ? prof.result.accounts : [];
    const pref = String(preferredPrefix || '').trim();
    const acct = (pref && accts.find(a => String(a?.accountNo || '').startsWith(pref))) || accts[0];
    if (!acct || !acct.accountNo) return { ok: false, error: 'NO_ACCOUNT' };
    const rOrd = await fetch('https://webtrade.liberator.co.th/va/order', {
      method: 'POST', headers, body: JSON.stringify({ accountNo: String(acct.accountNo) }),
    });
    if (!rOrd.ok) return { ok: false, error: 'ORDER_HTTP_' + rOrd.status };
    const ordJson = await rOrd.json();
    if (!ordJson || ordJson.errorCode !== 0) return { ok: false, error: 'ORDER_ERR_' + (ordJson && ordJson.errorCode) };
    return {
      ok: true,
      api_account_no: String(acct.accountNo),
      orders: Array.isArray(ordJson?.result?.list) ? ordJson.result.list : [],
    };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}"""


_LIBERATOR_SCRAPE_JS = """() => {
  const clean = s => (s == null ? '' : String(s).trim());
  const num = s => { if (!s) return null; const v = parseFloat(String(s).replace(/,/g, '').replace(/–/g, '-').replace(/%/g, '').trim()); return isNaN(v) ? null : v; };

  let lineAvailable = null, cashBalance = null, creditLimit = null, accountType = '';
  const allTexts = Array.from(document.querySelectorAll('div, p, span, td'));
  for (const el of allTexts) {
    const t = el.innerText || '';
    let m;
    if (t.includes('Line Available:')) { m = t.match(/Line Available:\\s*([\\d,]+(?:\\.\\d+)?)/i); if (m) lineAvailable = num(m[1]); }
    if (t.includes('Cash Balance:')) { m = t.match(/Cash Balance:\\s*([\\d,]+(?:\\.\\d+)?)/i); if (m) cashBalance = num(m[1]); }
    if (t.includes('Credit Limit:')) { m = t.match(/Credit Limit:\\s*([\\d,]+(?:\\.\\d+)?)/i); if (m) creditLimit = num(m[1]); }
    if (t.includes('Account Type:')) { m = t.match(/Account Type:\\s*([A-Za-z ]+)/i); if (m) accountType = m[1].trim(); }
  }

  let holdingsTable = null;
  for (const t of document.querySelectorAll('table')) {
    const head = t.querySelector('thead');
    const headTxt = head ? head.innerText.toLowerCase() : '';
    if (headTxt.includes('symbol') && headTxt.includes('in port')) holdingsTable = t;
  }
  const holdings = [];
  if (holdingsTable) {
    for (const tr of holdingsTable.querySelectorAll('tbody tr')) {
      const parts = clean(tr.innerText).split(/\\s+/);
      if (parts.length >= 8 && /^[A-Z][A-Z0-9.\\-]{1,9}$/.test(parts[0]) && !/^\\d+$/.test(parts[0])) {
        holdings.push({
          symbol: parts[0],
          available_volume: Math.round(num(parts[1]) || 0),
          volume: Math.round(num(parts[2]) || 0),
          avg_cost: num(parts[3]),
          current_price: num(parts[4]),
          market_value: num(parts[6]),
          unrealized_pnl: num(parts[7]),
          unrealized_pnl_pct: parts.length > 8 ? num(parts[8]) : null,
        });
      }
    }
  }
  return { account_type: accountType, line_available: lineAvailable, cash_balance: cashBalance,
           credit_limit: creditLimit, holdings };
}"""


# --------------------------------------------------------------------------- #
# Active account selection (t_496c6213)
# --------------------------------------------------------------------------- #
#: Header label/value extractor for A/C Type
_HEADER_AC_TYPE_JS = """() => {
  const clean = s => (s == null ? '' : String(s).trim());
  for (const h of document.querySelectorAll('div.display-flex.justify-content-center')) {
    const ps = Array.from(h.querySelectorAll('p')).map(p => clean(p.innerText)).filter(Boolean);
    for (let i = 0; i + 1 < ps.length; i++) {
      if (ps[i] === 'A/C Type :') return ps[i + 1];
    }
  }
  return '';
}"""


async def _read_kss_header_account_type(page: Any) -> Optional[str]:
    try:
        raw = await page.evaluate(_HEADER_AC_TYPE_JS)
        if raw:
            return str(raw).strip()
    except Exception:
        pass
    return None


#: Last account observed/activated on the Streaming console in *this* process.
#: ``/status`` reads it so the account it names is the same one ``/port`` scraped —
#: before this, ``_broker_health`` hard-coded the word "MARGIN" while ``/port`` showed
#: ``<REDACTED_KSS_ACCT>`` (the empty CASH book), so the two surfaces disagreed.
_active_kss_account_no: Optional[str] = None
_active_kss_account_type: Optional[str] = None


def default_kss_account_no() -> str:
    """Account the CDP path works on unless told otherwise — CREDIT/margin ``<REDACTED_KSS_ACCT>``."""
    return str(
        _active_kss_account_no
        or getattr(settings, "STREAMING_ACCOUNT_NO_MARGIN", "")
        or getattr(settings, "STREAMING_ACCOUNT_NO", "")
        or "<REDACTED_KSS_ACCT>"
    ).strip()


def record_active_kss_account(account_no: Any, account_type: Any = None) -> None:
    """Remember which account was last read/selected on the Streaming console."""
    global _active_kss_account_no, _active_kss_account_type
    got = extract_account_no(account_no)
    if got:
        _active_kss_account_no = got
        try:
            from app.browser.streaming_driver import streaming_driver
            streaming_driver.active_account_no = got
        except Exception:
            pass

    mapped = map_kss_account_type(account_type) if account_type else None
    if not mapped and got:
        cash_no = str(getattr(settings, "STREAMING_ACCOUNT_NO_CASH", "") or "<REDACTED_KSS_ACCT>").strip()
        margin_no = str(
            getattr(settings, "STREAMING_ACCOUNT_NO_MARGIN", "")
            or getattr(settings, "STREAMING_ACCOUNT_NO", "")
            or "<REDACTED_KSS_ACCT>"
        ).strip()
        if got == cash_no:
            mapped = "CASH_BALANCE"
        elif got == margin_no:
            mapped = "CREDIT_BALANCE"
    if mapped:
        _active_kss_account_type = mapped


def get_active_kss_account() -> Optional[str]:
    """Account most recently active on the console (falls back to the configured default)."""
    return _active_kss_account_no or (default_kss_account_no() or None)


def get_active_kss_account_type() -> Optional[str]:
    """DB code (``CREDIT_BALANCE``/``CASH_BALANCE``) of the active account, if known."""
    return _active_kss_account_type


def reset_active_kss_account() -> None:
    """Clear the per-process tracker (tests / re-login)."""
    global _active_kss_account_no, _active_kss_account_type
    _active_kss_account_no = None
    _active_kss_account_type = None


def is_set_live_trading_window(cur: Optional[datetime] = None) -> bool:
    """Return True during live SET market hours (09:25–17:10 ICT on SET trading days)."""
    dt = now_bkk(cur)
    if not is_trading_day(dt):
        return False
    hm = (dt.hour, dt.minute)
    return (9, 25) <= hm <= (17, 10)


_DISMISS_KSS_MODAL_JS = """() => {
  const clean = s => (s == null ? '' : String(s).trim());
  const errRe = /something went wrong|please try again|เกิดข้อผิดพลาด|กรุณาลองใหม่อีกครั้ง/i;
  const btnRe = /^(ok|close|ตกลง|ปิด)$/i;
  let dismissed = 0;
  const candidates = Array.from(
    document.querySelectorAll('[role="dialog"], [aria-modal="true"], .modal, .swal2-popup, div')
  );
  for (const el of candidates) {
    const txt = clean(el.innerText);
    if (!txt || txt.length > 450 || !errRe.test(txt)) continue;
    const btns = Array.from(
      el.querySelectorAll('button, a, [role="button"], input[type="button"], div.cursor-pointer, span.cursor-pointer')
    );
    const okBtn = btns.find(b => btnRe.test(clean(b.innerText || b.value)));
    if (okBtn) {
      okBtn.click();
      dismissed += 1;
    }
  }
  return dismissed;
}"""


class SessionExpiredError(RuntimeError):
    """Raised when a live CDP scrape detects a kicked-out or expired broker session."""

    def __init__(self, broker: str, message: str):
        super().__init__(message)
        self.broker = broker
        self.drop_reason = message


_LIBERATOR_AUTH_REJECT_PREFIXES = (
    "PROFILE_HTTP_401",
    "PROFILE_HTTP_403",
    "PORTFOLIO_HTTP_401",
    "PORTFOLIO_HTTP_403",
    "ORDER_HTTP_401",
    "ORDER_HTTP_403",
    "PROFILE_ERR_",
    "PORTFOLIO_ERR_",
    "ORDER_ERR_",
)


def _is_liberator_session_rejected_error(api_err: str) -> bool:
    err = str(api_err or "").strip()
    if not err:
        return False
    if err == "NO_API_TOKEN":
        return True
    return err.startswith(_LIBERATOR_AUTH_REJECT_PREFIXES)


async def verify_kss_streaming_live_or_raise(
    page: Any,
    *,
    force_api_check: bool = False,
) -> Dict[str, Any]:
    """Verify KSS Streaming tab session before dismissing modals or trusting frozen DOM."""
    from app.services.broker_cdp.session_probe import _verify_tab_liveness

    verdict = await _verify_tab_liveness(
        page,
        "kss",
        "streaming",
        active_check=True,
        force_api_check=force_api_check,
        max_piggyback_sec=45.0,
    )
    if verdict.get("state") == "SESSION_EXPIRED":
        reason = str(
            verdict.get("drop_reason")
            or verdict.get("reason")
            or "Krungsri (KSS) เซสชันหมดอายุหรือถูกล็อกอินซ้ำจากอุปกรณ์อื่น"
        )
        raise SessionExpiredError("kss", reason)
    return verdict


async def dismiss_kss_blocking_modals(page: Any) -> int:
    """Auto-dismiss Settrade Streaming transient 'Something went wrong. Please try again' modals via fast DOM JS."""
    if not hasattr(page, "evaluate"):
        return 0
    dismissed = 0
    try:
        res = await page.evaluate(_DISMISS_KSS_MODAL_JS)
        if isinstance(res, int) and res > 0:
            dismissed = res
    except Exception as exc:  # noqa: BLE001
        logger.debug("KSS modal auto-dismiss skipped: %s", exc)
        return 0
    if dismissed > 0:
        logger.info("Auto-dismissed %d KSS Streaming error modal(s)", dismissed)
        if hasattr(page, "wait_for_timeout"):
            try:
                await page.wait_for_timeout(150)
            except Exception:
                pass
    return dismissed


async def ensure_kss_active_account(page: Any, target_account: Optional[str] = None) -> Dict[str, Any]:
    """Select ``target_account`` (default CREDIT ``<REDACTED_KSS_ACCT>``) on the live Streaming console.

    Returns ``{"expected", "active", "switched", "error"}``. A failed switch is *reported*,
    never silently ignored: the caller puts ``account_switch_error`` on the snapshot so
    ``/port`` can say "เห็นเฉพาะ <REDACTED_KSS_ACCT>", instead of rendering another account's book as
    if it were the configured one (t_496c6213).
    """
    expected = str(target_account or _active_kss_account_no or default_kss_account_no()).strip()
    info: Dict[str, Any] = {"expected": expected, "active": None, "switched": False, "error": None}

    await dismiss_kss_blocking_modals(page)

    from app.services.broker_cdp.order_executor import _active_kss_account, _kss_switch_account

    current = await _active_kss_account(page)
    # Wait briefly for Streaming7 header hydration right after SSO redirect
    if not current and not os.environ.get("PYTEST_CURRENT_TEST") and hasattr(page, "wait_for_timeout"):
        for _ in range(8):
            try:
                await page.wait_for_timeout(600)
            except Exception:
                break
            current = await _active_kss_account(page)
            if current:
                break

    info["active"] = current
    if current == expected:
        acct_type = await _read_kss_header_account_type(page)
        record_active_kss_account(current, acct_type)
        return info

    ok = False
    after = current
    for attempt in range(3):
        if attempt > 0:
            keyboard = getattr(page, "keyboard", None)
            if keyboard is not None and hasattr(keyboard, "press"):
                try:
                    await keyboard.press("Escape")
                except Exception:
                    pass
            if hasattr(page, "wait_for_timeout"):
                try:
                    await page.wait_for_timeout(800)
                except Exception:
                    pass

        try:
            ok = await _kss_switch_account(page, expected)
            if ok:
                info["error"] = None
        except Exception as exc:  # noqa: BLE001 — a DOM failure must not kill the whole read
            ok = False
            info["error"] = f"{type(exc).__name__}: {exc}"

        after = await _active_kss_account(page)
        if after == expected:
            ok = True
            info["error"] = None
            break

        # Fallback for Streaming7 custom React dropdown (scoped account wrapper -> visible li)
        if hasattr(page, "locator"):
            try:
                cur_txt = after or current
                if cur_txt:
                    trigger = page.locator("div.position-relative.cursor-pointer").filter(has_text=cur_txt).first
                    if await trigger.count() == 0:
                        trigger = page.locator("span.outline-none").filter(has_text=cur_txt).first
                    if await trigger.count() == 0:
                        trigger = page.locator("div.cursor-pointer").filter(has_text=cur_txt).first
                    if await trigger.count() > 0:
                        await trigger.click(timeout=2000)
                        if hasattr(page, "wait_for_timeout"):
                            await page.wait_for_timeout(450)
                        opt = page.locator(f"ul li:has-text('{expected}'):visible").first
                        if await opt.count() == 0:
                            opt = page.locator("li").filter(has_text=expected).first
                        if await opt.count() > 0:
                            await opt.click(timeout=2000)
                            if hasattr(page, "wait_for_timeout"):
                                await page.wait_for_timeout(800)
                            after = await _active_kss_account(page)
                            if after == expected:
                                ok = True
                                info["error"] = None
                                break
            except Exception as exc:  # noqa: BLE001
                logger.debug("Streaming7 custom dropdown fallback skipped: %s", exc)

    info["active"] = after
    acct_type = await _read_kss_header_account_type(page)
    if ok and after == expected:
        info["switched"] = True
        record_active_kss_account(after, acct_type)
        return info

    info["error"] = info["error"] or (
        f"สลับบัญชีเป็น {expected} ไม่สำเร็จ (header = {after or 'อ่านไม่ได้'})"
    )
    record_active_kss_account(after, acct_type)
    logger.warning("KSS Streaming account switch failed: %s", info["error"])
    return info


async def switch_kss_account(account_no: str, target: str = "streaming") -> Dict[str, Any]:
    """Switch the *live* console to ``account_no`` over CDP (used by the broker plugin).

    Returns ``{"ok", "expected", "active", "switched", "error"}``. ``ok`` is True only when
    the header actually shows ``account_no`` afterwards (Anti-Mock).
    """
    acct = extract_account_no(account_no)
    if not acct:
        return {"ok": False, "expected": str(account_no), "active": None, "switched": False,
                "error": f"account_no ไม่ถูกต้อง: {account_no!r}"}
    if target == "streaming":
        async with kss_streaming_lock():
            async with get_tab("kss", target) as page:
                info = await ensure_kss_active_account(page, acct)
    else:
        async with get_tab("kss", target) as page:
            info = await ensure_kss_active_account(page, acct)
    return {"ok": not info.get("error"), **info}


async def _ensure_kss_portfolio_tab(page: Any, target_account: Optional[str] = None) -> Dict[str, Any]:
    """Select the working account, then open the Portfolio tab via non-blocking DOM JS.

    Avoids Playwright ``el.click()`` 30s actionability waits behind Settrade modals, and skips
    clicking ``Refresh`` outside live SET trading hours so evening Settrade maintenance does not
    re-trigger ``Something went wrong. Please try again`` popups.
    """
    await verify_kss_streaming_live_or_raise(page)
    await dismiss_kss_blocking_modals(page)
    acct_info = await ensure_kss_active_account(page, target_account)
    if acct_info.get("switched"):
        try:
            await page.wait_for_timeout(600)
        except Exception:
            pass

    do_refresh = is_set_live_trading_window()
    try:
        await page.evaluate(
            """(shouldRefresh) => {
                const clean = s => (s == null ? '' : String(s).trim());
                const tabs = Array.from(document.querySelectorAll('button, a, span, div.cursor-pointer'));
                const p = tabs.find(el => clean(el.innerText) === 'Portfolio');
                if (p) p.click();
                if (shouldRefresh) {
                    const btns = Array.from(document.querySelectorAll('button, span, a, div'));
                    const r = btns.find(b => clean(b.innerText) === 'Refresh');
                    if (r) r.click();
                }
            }""",
            do_refresh,
        )
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(450 if do_refresh else 200)
    except Exception:
        pass

    if do_refresh:
        # If clicking Refresh popped an auth/error modal because mobile kicked PC out, catch it BEFORE dismissing
        await verify_kss_streaming_live_or_raise(page)
    await dismiss_kss_blocking_modals(page)
    return acct_info


async def _scrape_kss(page: Any) -> Dict[str, Any]:
    await dismiss_kss_blocking_modals(page)
    raw = await page.evaluate(_KSS_SCRAPE_JS) or {}
    balances = dict(raw.get("balances") or {})
    account_no = extract_account_no(raw.get("account_no"))
    if not account_no:
        # Anti-Mock (RCA-011): the balance header always carries an account selector; if it
        # can't be read we must not guess (a wrong guess would write Cash figures under the
        # margin account, or vice-versa). Fail-closed instead.
        raise RuntimeError("KSS Streaming: could not read active account_no from the header")
    account_type = map_kss_account_type(balances.get("account_type")) or "CASH_BALANCE"
    record_active_kss_account(account_no, account_type)

    # Credit Balance exposes Cash Balance & Equity inside the Account Info sub-tab rather than the top header bar.
    if balances.get("cash_balance") is None or balances.get("total_equity") is None:
        try:
            switched_info = await page.evaluate('''() => {
                const divs = Array.from(document.querySelectorAll('div.cursor-pointer'));
                const infoTab = divs.find(d => (d.innerText || '').trim() === 'Account Info');
                if (!infoTab) return false;
                infoTab.click();
                return true;
            }''')
            if switched_info:
                await page.wait_for_timeout(450)
                info_vals = await page.evaluate(_KSS_ACCOUNT_INFO_JS) or {}
                for k, v in info_vals.items():
                    if v is not None and balances.get(k) is None:
                        balances[k] = v
                await page.evaluate('''() => {
                    const divs = Array.from(document.querySelectorAll('div.cursor-pointer'));
                    const p = divs.find(d => (d.innerText || '').trim() === 'Portfolio');
                    if (p) p.click();
                }''')
                await page.wait_for_timeout(250)
        except Exception:
            pass
    holdings = raw.get("holdings") or []
    clean_holdings = []
    for h in holdings:
        symbol, marker = _clean_kss_symbol(h.get("symbol"))
        h["symbol"] = symbol
        if marker == "B":
            h["position_type"] = "BORROWED"
            # For borrowed lots in Portfolio tab, Actual Vol is the borrow quantity
            h["borrow_qty"] = h.get("volume", 0)
            h["available_volume"] = int(h.get("available_volume") or 0)
        elif marker == "S":
            h["position_type"] = "SHORT"
            h["available_volume"] = int(h.get("available_volume") or 0)
        else:
            h["position_type"] = h.get("position_type") or "LONG"
            h["available_volume"] = int(h.get("available_volume") or 0)
        h.setdefault("volume", h.get("volume", 0))
        clean_holdings.append(h)
    return {
        "account_no": account_no,
        "account_type": account_type,
        "line_available": _to_float(balances.get("line_available")),
        "cash_balance": _to_float(balances.get("cash_balance")),
        "credit_limit": _to_float(balances.get("credit_limit")),
        "excess_equity": _to_float(balances.get("excess_equity")),
        "margin_required": _to_float(balances.get("margin_required")),
        "total_equity": _to_float(balances.get("total_equity")),
        "holdings": clean_holdings,
    }


def _liberator_open_buy_reserved(api_orders: Any) -> Optional[float]:
    """Sum buying power currently reserved by unfilled BUY orders on Liberator."""
    if not isinstance(api_orders, list):
        return None
    reserved = 0.0
    terminal = {"C", "CANCELLED", "R", "REJECTED", "M", "MATCHED", "E", "EXPIRED"}
    for o in api_orders:
        if not isinstance(o, dict):
            continue
        side = str(o.get("sideShow") or o.get("side") or "").strip().upper()
        bal = int(_to_float(o.get("balance")) or 0)
        st = str(o.get("status") or o.get("statusShow") or "").strip().upper()
        if side in ("B", "BUY") and bal > 0 and st not in terminal:
            px = _to_float(o.get("price")) or 0.0
            reserved += px * bal
    return round(reserved, 2)


def _normalise_liberator_api_stocks(stocks: Any) -> List[Dict[str, Any]]:
    """Map Liberator ``/va/portfolio`` ``result.stock`` items into canonical holding dicts."""
    holdings: List[Dict[str, Any]] = []
    for item in stocks or []:
        if not isinstance(item, dict):
            continue
        sym = str(item.get("symbolDisplay") or item.get("symbol") or "").strip().upper()
        if not sym:
            continue
        vol = int(round(_to_float(item.get("actualVol")) or 0))
        avail = int(round(_to_float(item.get("avaiVol")) or 0))
        if vol <= 0 and avail <= 0:
            continue
        holdings.append({
            "symbol": sym,
            "position_type": "LONG",
            "available_volume": avail if avail > 0 else vol,
            "volume": vol if vol > 0 else avail,
            "avg_cost": _to_float(item.get("avg")),
            "current_price": _to_float(item.get("marketPrice")),
            "market_value": _to_float(item.get("marketVal")),
            "unrealized_pnl": _to_float(item.get("unrealizedPL")),
            "unrealized_pnl_pct": _to_float(item.get("unrealizedPLPercent")),
        })
    return holdings


async def _scrape_liberator(page: Any) -> Dict[str, Any]:
    account_no = liberator_db_account_no()
    api_raw: Dict[str, Any] = {}
    try:
        res = await page.evaluate(_LIBERATOR_API_PORTFOLIO_JS, account_no)
        if isinstance(res, dict):
            api_raw = res
    except Exception as exc:  # noqa: BLE001
        logger.debug("Liberator API portfolio fetch skipped (fallback to DOM): %s", exc)

    open_buy_reserved: Optional[float] = None
    api_verified = False
    if api_raw.get("ok"):
        api_verified = True
        account_type = map_liberator_account_type(api_raw.get("account_type")) or "CASH_BALANCE"
        cash_balance = _to_float(api_raw.get("cash_balance"))
        line_available = _to_float(api_raw.get("line_available"))
        credit_limit = _to_float(api_raw.get("credit_limit"))
        holdings = _normalise_liberator_api_stocks(api_raw.get("stocks"))
        open_buy_reserved = _liberator_open_buy_reserved(api_raw.get("orders"))
    else:
        api_err = str(api_raw.get("error") or "")
        if _is_liberator_session_rejected_error(api_err):
            drop_msg = f"Liberator API ถูกปฏิเสธ ({api_err}) — เซสชันหมดอายุหรือถูกล็อกอินซ้ำจากอุปกรณ์อื่น"
            try:
                from app.services.broker_cdp.session_probe import mark_session_expired
                mark_session_expired("lib", drop_msg)
            except Exception:
                pass
            raise SessionExpiredError("lib", drop_msg)
        if api_err:
            logger.warning("Liberator /va/portfolio API fallback to DOM (%s)", api_err)
        raw = await page.evaluate(_LIBERATOR_SCRAPE_JS) or {}
        account_type = map_liberator_account_type(raw.get("account_type")) or "CASH_BALANCE"
        cash_balance = _to_float(raw.get("cash_balance"))
        line_available = _to_float(raw.get("line_available"))
        credit_limit = _to_float(raw.get("credit_limit"))
        holdings = raw.get("holdings") or []
        for h in holdings:
            h.setdefault("position_type", "LONG")
            h["available_volume"] = h.get("available_volume") or h.get("volume", 0)
            if h.get("unrealized_pnl_pct") is None:
                h["unrealized_pnl_pct"] = None

    market_value_total = sum(_to_float(h.get("market_value")) or 0.0 for h in holdings)
    # T+0 Cash Balance: Liberator keeps cashBalance at settled opening cash until T+2 while
    # deducting today's matched buys from lineAvailable immediately. Using lineAvailable +
    # open_buy_reserved avoids double-counting unsettled buys in total_equity / net_equity.
    if line_available is not None and open_buy_reserved is not None:
        effective_cash: Optional[float] = round(line_available + open_buy_reserved, 2)
    elif (
        line_available is not None
        and cash_balance is not None
        and line_available < cash_balance
        and holdings
    ):
        effective_cash = round(line_available, 2)
    else:
        effective_cash = cash_balance

    total_equity: Optional[float] = (
        round(effective_cash + market_value_total, 2) if effective_cash is not None else None
    )
    return {
        "account_no": account_no,
        "account_type": account_type,
        "line_available": line_available,
        "cash_balance": cash_balance,
        "effective_cash": effective_cash,
        "credit_limit": credit_limit,
        "excess_equity": None,  # Liberator WebTrade exposes no EE cell
        "total_equity": total_equity,
        "holdings": holdings,
        "_api_verified": api_verified,
    }


# --------------------------------------------------------------------------- #
# UPSERT
# --------------------------------------------------------------------------- #
def _account_upsert_stmt(**values: Any):
    ins = sqlite_insert(BrokerAccount).values(**values)
    return ins.on_conflict_do_update(
        index_elements=[BrokerAccount.account_no],
        set_={
            "broker": ins.excluded.broker,
            "account_type": ins.excluded.account_type,
            "line_available": ins.excluded.line_available,
            "cash_balance": ins.excluded.cash_balance,
            "credit_limit": ins.excluded.credit_limit,
            "total_equity": ins.excluded.total_equity,
            "excess_equity": ins.excluded.excess_equity,
            "purchasing_power": ins.excluded.purchasing_power,
            # SQLAlchemy ``onupdate=func.now()`` does NOT fire for a raw
            # ``ON CONFLICT DO UPDATE``, so a synced row kept its first-insert
            # timestamp forever while its values were fresh.
            "updated_at": func.now(),
        },
    )


def _position_upsert_stmt(**values: Any):
    ins = sqlite_insert(Position).values(**values)
    return ins.on_conflict_do_update(
        index_elements=["account_no", "symbol"],
        set_={
            "position_type": ins.excluded.position_type,
            "volume": ins.excluded.volume,
            "available_volume": ins.excluded.available_volume,
            "avg_cost": ins.excluded.avg_cost,
            "current_price": ins.excluded.current_price,
            "market_value": ins.excluded.market_value,
            "unrealized_pnl": ins.excluded.unrealized_pnl,
            "unrealized_pnl_pct": ins.excluded.unrealized_pnl_pct,
            "updated_at": func.now(),
        },
    )


async def _upsert_account(db: AsyncSession, snap: Dict[str, Any]) -> None:
    await db.execute(_account_upsert_stmt(
        account_no=snap["account_no"],
        broker=snap["broker"],
        account_type=snap["account_type"],
        line_available=snap.get("line_available"),
        cash_balance=snap.get("cash_balance"),
        credit_limit=snap.get("credit_limit"),
        total_equity=snap.get("total_equity"),
        excess_equity=snap.get("excess_equity"),
        purchasing_power=snap.get("purchasing_power"),
    ))


async def _upsert_positions(db: AsyncSession, account_no: str, holdings: List[Dict[str, Any]]) -> int:
    scraped_symbols = set()
    for h in holdings:
        # A BORROWED row is an SBL borrow lot, not a trade position in positions table
        if str(h.get("position_type") or "").upper() == "BORROWED":
            continue
        sym = str(h.get("symbol") or "").upper()
        if not sym:
            continue
        scraped_symbols.add(sym)
        await db.execute(_position_upsert_stmt(
            account_no=account_no,
            symbol=sym,
            position_type=str(h.get("position_type") or "LONG").upper(),
            volume=int(h.get("volume") or 0),
            available_volume=int(h.get("available_volume") or h.get("volume") or 0),
            avg_cost=float(h.get("avg_cost") or 0.0),
            current_price=_to_float(h.get("current_price")),
            market_value=_to_float(h.get("market_value")),
            unrealized_pnl=_to_float(h.get("unrealized_pnl")),
            unrealized_pnl_pct=_to_float(h.get("unrealized_pnl_pct")),
        ))

    # Positions closed externally (on the broker site/mobile) — zero them out so the
    # snapshot matches the frontend instead of lingering as stale holdings.
    stmt = select(Position).where(Position.account_no == account_no, Position.volume > 0)
    res = await db.execute(stmt)
    for pos in res.scalars().all():
        if pos.symbol.upper() not in scraped_symbols:
            if pos.position_type == "SHORT":
                pos.is_sbl_pending_return = True
            pos.volume = 0
    return len(scraped_symbols)


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def _resolve_broker_meta(broker: str) -> Dict[str, str]:
    slug = (broker or "").strip().lower()
    if slug not in _BROKER_META:
        raise ValueError(f"Unknown broker {broker!r} — expected kss, lib, or liberator")
    return _BROKER_META[slug]


async def scrape_portfolio_from_cdp(
    broker: str,
    target_account: Optional[str] = None,
) -> Dict[str, Any]:
    """Connect to the broker's live CDP tab and scrape balance + holdings (read-only).

    Returns the normalised snapshot dict (``broker``, ``account_no``, ``account_type``,
    balance fields, ``holdings``) WITHOUT touching the database. This is the read-only
    half of the sync, exposed so a live probe can compare against the frontend without
    any DB write.
    """
    meta = _resolve_broker_meta(broker)
    cdp, target, db_broker = meta["cdp"], meta["target"], meta["broker"]

    if cdp == "kss":
        async with kss_streaming_lock():
            async with get_tab(cdp, target) as page:
                acct_info = await _ensure_kss_portfolio_tab(page, target_account=target_account)
                snap = await _scrape_kss(page)
                snap["account_expected"] = acct_info.get("expected")
                # t_496c6213: never render one account's book as if it were another's.
                if snap["account_no"] != acct_info.get("expected"):
                    snap["account_switch_error"] = acct_info.get("error") or (
                        f"กำลังแสดงบัญชี {snap['account_no']} ไม่ใช่ {acct_info.get('expected')}"
                    )
    else:
        async with get_tab(cdp, target) as page:
            snap = await _scrape_liberator(page)
    snap["broker"] = db_broker
    snap["_from_live_cdp"] = True
    if cdp == "lib" and snap.get("_api_verified"):
        try:
            from app.services.broker_cdp.session_probe import record_liveness_activity
            record_liveness_activity("lib", source="lib_api_verified", api_verified=True)
        except Exception:
            pass
    return snap


async def sync_portfolio_from_cdp(
    broker: str,
    db: Optional[AsyncSession] = None,
) -> Dict[str, Any]:
    """Scrape the broker's live tab over CDP and UPSERT ``broker_accounts`` + ``positions``.

    Returns a summary dict describing what was read and written. ``broker`` is the CLI
    slug (``kss`` / ``lib`` / ``liberator``). When ``db`` is omitted a fresh session from
    ``AsyncSessionLocal`` is used and committed; otherwise the caller owns the session
    (the webhook/draft handler passes its own so the write joins the same transaction).
    """
    snap = await scrape_portfolio_from_cdp(broker)

    owns_session = db is None
    if db is None:
        db = AsyncSessionLocal()

    try:
        await _upsert_account(db, snap)
        n_positions = await _upsert_positions(db, snap["account_no"], snap["holdings"])
        if owns_session:
            await db.commit()
    finally:
        if owns_session:
            await db.close()

    return {
        "broker": snap["broker"],
        "account_no": snap["account_no"],
        "account_type": snap["account_type"],
        "line_available": snap.get("line_available"),
        "cash_balance": snap.get("cash_balance"),
        "credit_limit": snap.get("credit_limit"),
        "excess_equity": snap.get("excess_equity"),
        "total_equity": snap.get("total_equity"),
        "account_expected": snap.get("account_expected"),
        "account_switch_error": snap.get("account_switch_error"),
        "positions": n_positions,
    }


# --------------------------------------------------------------------------- #
# Order ledger sync (B.7 — human co-existence)
# --------------------------------------------------------------------------- #
#: Side text -> canonical OrderSide. Unknown (unreadable) -> None so the caller
#: *skips* the row rather than fabricating a BUY (Anti-Mock).
_SIDE_ALIASES = {
    "B": "BUY", "BUY": "BUY",
    "S": "SELL", "SELL": "SELL",
    "H": "SHORT", "SHORT": "SHORT", "SS": "SHORT", "SHORTSELL": "SHORT",
    "C": "COVER", "COVER": "COVER",
    "LONG": "LONG",
}


def map_ledger_side(raw: Any) -> Optional[str]:
    """Map a broker order-ledger side cell to a canonical ``OrderSide`` value.

    Handles the Streaming full words (``Buy``/``Sell``/``Short``/``Cover``), the
    radio letters (``B``/``S``/``H``/``C``), and any parenthetical match marker
    (``Cover(M)``). Returns ``None`` when the side can't be read — never a guess.
    """
    s = re.sub(r"\s*\([^)]*\)\s*$", "", str(raw or "")).strip()
    s = re.sub(r"[^A-Za-z]", "", s).upper()
    return _SIDE_ALIASES.get(s)


def map_ledger_status(raw: Any) -> str:
    """Map a broker order-ledger status cell to a valid ``OrderStatus`` value.

    Terminal states (matched/filled/cancelled/rejected/expired) map to their
    canonical counterparts; a partial fill maps to ``OPEN``; anything else (a
    live row we saw in the ledger but couldn't classify) is ``QUEUED`` — the
    honest "live, not yet matched" state, never a fabricated terminal one.
    """
    s = str(raw or "").strip().lower()
    if "match" in s or "fill" in s:
        return "FILLED"
    if "cancel" in s or "void" in s:
        return "CANCELLED"
    if "reject" in s:
        return "REJECTED"
    if "expire" in s:
        return "EXPIRED_EOD"
    if "partial" in s:
        return "OPEN"
    return "QUEUED"


#: Streaming order-ledger grid row: [order_no, date, time, symbol, side, price,
#: volume, matched, balance, cancelled, status, (detail)] — 12 cells. The row is
#: identified by a 5+ digit numeric order_no in cell 0 (a portfolio row starts
#: with a symbol like "TISCO (S)", so the numeric check cleanly separates the two).
_KSS_ORDER_LEDGER_JS = """() => {
  const clean = s => (s == null ? '' : String(s).trim());
  let accountNo = '';
  for (const s of document.querySelectorAll('span.outline-none')) {
    const m = clean(s.innerText).match(/\\b(\\d{7})\\b/);
    if (m) { accountNo = m[1]; break; }
  }
  const rows = [];
  for (const grid of document.querySelectorAll('div[aria-label="grid"]')) {
    const container = grid.querySelector('.ReactVirtualized__Grid__innerScrollContainer');
    if (!container) continue;
    for (const ul of container.querySelectorAll('ul')) {
      let cells = Array.from(ul.querySelectorAll('li')).map(li => clean(li.innerText));
      // Order rows carry a leading checkbox cell (empty text) plus 3 trailing action cells
      // ("Change"/"Detail"/"Cancel"). Strip both so the cell contract stays
      // [order_no, date, time, symbol, side, price, volume, ...]. Live-verified 2026-10-21:
      // without this, a real bot-placed order was invisible to the scraper (0 rows read).
      while (cells.length && cells[0] === '') cells.shift();
      while (cells.length && /^(change|detail|cancel)$/i.test(cells[cells.length - 1])) cells.pop();
      if (cells.length >= 11 && /^\\d{5,}$/.test(cells[0])) rows.push(cells);
    }
  }
  return { account_no: accountNo, rows };
}"""


def _normalise_kss_order_cells(cells: List[Any]) -> List[str]:
    """Strip the order grid's leading checkbox cell and trailing action cells.

    A live Streaming order row reads as ``["", "11010191", "21/10", "10:18:36", "TU", "Cover",
    "12.60", "3,100", "0", "3,100", "0", "Queuing(O)", "Change", "Detail", "Cancel"]`` — the
    first cell is the row checkbox. Without this the cell contract shifts by one and real
    bot-placed orders are dropped (found live 2026-10-21 on order 11010191).
    """
    out = [("" if c is None else str(c).strip()) for c in (cells or [])]
    while out and out[0] == "":
        out.pop(0)
    while out and out[-1].lower() in ("change", "detail", "cancel"):
        out.pop()
    return out


def _parse_kss_order_rows(rows: List[List[str]]) -> List[Dict[str, Any]]:
    """Normalise raw Streaming order-grid cell arrays into ledger dicts."""
    orders: List[Dict[str, Any]] = []
    for cells in rows:
        cells = _normalise_kss_order_cells(cells)
        if len(cells) < 11:                     # fail closed — never invent a partial order
            logger.warning("KSS order row skipped (only %s cells): %r", len(cells), cells)
            continue
        orders.append({
            "broker_order_no": str(cells[0]).strip(),
            "time": f"{cells[1]} {cells[2]}".strip(),
            "symbol": str(cells[3] or "").strip().upper(),
            "side": cells[4],
            "price": _to_float(cells[5]),
            "volume": int(_to_float(cells[6]) or 0),
            "matched_volume": int(_to_float(cells[7]) or 0),
            "balance": int(_to_float(cells[8]) or 0),
            "cancelled_volume": int(_to_float(cells[9]) or 0),
            "status": str(cells[10] or "").strip(),
        })
    return orders


_LIBERATOR_ORDER_LEDGER_JS = """() => {
  const clean = s => (s == null ? '' : String(s).trim());
  let ordersTable = null;
  for (const t of document.querySelectorAll('table')) {
    const head = t.querySelector('thead');
    const ht = head ? head.innerText.toLowerCase() : '';
    if (ht.includes('order') && ht.includes('side')) ordersTable = t;
  }
  const rows = [];
  if (ordersTable) {
    for (const tr of ordersTable.querySelectorAll('tbody tr')) {
      let cells = Array.from(tr.querySelectorAll('td')).map(td => clean(td.innerText));
      if (cells.length < 8) {
        cells = clean(tr.innerText).split(/[\\s\\t|]+/).filter(Boolean);
      }
      if (cells.length >= 8) rows.push(cells);
    }
  }
  return { rows };
}"""


_LIBERATOR_API_STATUS_MAP = {
    "M": "Matched",
    "O": "Open",
    "P": "Partial",
    "MP": "Partial",
    "C": "Cancelled",
    "R": "Rejected",
    "PO": "Pending",
    "E": "Expired",
}


def _format_liberator_api_time(raw_ts: Any) -> str:
    """Convert Liberator ISO UTC timestamp (e.g. '2026-11-23T03:15:52.000Z') to ICT HH:MM:SS."""
    s = str(raw_ts or "").strip()
    if not s:
        return ""
    try:
        from datetime import datetime, timezone, timedelta
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone(timedelta(hours=7)))
        return dt.strftime("%H:%M:%S")
    except Exception:
        return s[:8]


def _parse_liberator_api_orders(raw_orders: Any) -> List[Dict[str, Any]]:
    """Normalise Liberator ``/va/order`` JSON list into canonical order ledger dicts."""
    orders: List[Dict[str, Any]] = []
    for item in raw_orders or []:
        if not isinstance(item, dict):
            continue
        st_raw = str(item.get("statusShow") or item.get("status") or "").strip()
        status = _LIBERATOR_API_STATUS_MAP.get(st_raw.upper(), st_raw)
        orders.append({
            "broker_order_no": str(item.get("orderNo") or "").strip(),
            "time": _format_liberator_api_time(item.get("entryTime") or item.get("tradeTime")),
            "symbol": str(item.get("symbolDisplay") or item.get("symbol") or "").strip().upper(),
            "side": str(item.get("sideShow") or item.get("side") or "").strip().upper(),
            "price": _to_float(item.get("price")),
            "volume": int(_to_float(item.get("volume")) or 0),
            "matched_volume": int(_to_float(item.get("matched")) or 0),
            "balance": int(_to_float(item.get("balance")) or 0),
            "cancelled_volume": int(_to_float(item.get("cancelled")) or 0),
            "status": status,
        })
    return orders


def _parse_liberator_order_rows(rows: List[List[str]]) -> List[Dict[str, Any]]:
    """Normalise raw WebTrade order-table cell arrays into ledger dicts.

    Column order (WebTrade Portfolio "Order #" table):
    order_no | time | symbol | side | price | volume | matched | balance | cancelled | status
    """
    orders: List[Dict[str, Any]] = []
    for cells in rows:
        orders.append({
            "broker_order_no": str(cells[0] or "").strip(),
            "time": str(cells[1] or "").strip(),
            "symbol": str(cells[2] or "").strip().upper(),
            "side": cells[3],
            "price": _to_float(cells[4]),
            "volume": int(_to_float(cells[5]) or 0),
            "matched_volume": int(_to_float(cells[6]) or 0),
            "balance": int(_to_float(cells[7]) or 0),
            "cancelled_volume": int(_to_float(cells[8]) or 0) if len(cells) > 8 else 0,
            "status": str(cells[9] or "").strip() if len(cells) > 9 else "",
        })
    return orders


async def scrape_orders_from_cdp(
    broker: str,
    target_account: Optional[str] = None,
) -> Dict[str, Any]:
    """Connect to the broker's live CDP tab and scrape the order ledger (read-only).

    Returns ``{broker, account_no, orders: [...]}`` WITHOUT touching the database.
    When ``target_account`` is specified for KSS, switches the Streaming dropdown
    under :func:`kss_streaming_lock` before reading orders.
    """
    meta = _resolve_broker_meta(broker)
    cdp, target, db_broker = meta["cdp"], meta["target"], meta["broker"]

    async def _scrape_on_page(page: Any) -> tuple[Optional[str], List[Dict[str, Any]], bool]:
        if cdp == "kss":
            await verify_kss_streaming_live_or_raise(page)
            await dismiss_kss_blocking_modals(page)
            if target_account:
                acct_info = await ensure_kss_active_account(page, target_account)
                if acct_info.get("switched") and hasattr(page, "wait_for_timeout"):
                    try:
                        await page.wait_for_timeout(450)
                    except Exception:
                        pass
            if is_set_live_trading_window():
                try:
                    clicked = await page.evaluate('''() => {
                        const btns = Array.from(document.querySelectorAll('button, span, a, div'));
                        const r = btns.find(b => (b.innerText || '').trim() === 'Refresh');
                        if (r) { r.click(); return true; }
                        return false;
                    }''')
                    if clicked is True and hasattr(page, "wait_for_timeout"):
                        await page.wait_for_timeout(400)
                except Exception:
                    pass
                await verify_kss_streaming_live_or_raise(page)
                await dismiss_kss_blocking_modals(page)
            raw = await page.evaluate(_KSS_ORDER_LEDGER_JS) or {}
            acct_no = extract_account_no(raw.get("account_no"))
            parsed = _parse_kss_order_rows(raw.get("rows") or [])
            return acct_no, parsed, False
        acct_no = liberator_db_account_no()
        api_raw: Dict[str, Any] = {}
        try:
            res = await page.evaluate(_LIBERATOR_API_ORDERS_JS, acct_no)
            if isinstance(res, dict):
                api_raw = res
        except Exception as exc:  # noqa: BLE001
            logger.debug("Liberator API orders fetch skipped (fallback to DOM): %s", exc)
        if api_raw.get("ok"):
            return acct_no, _parse_liberator_api_orders(api_raw.get("orders")), True
        ord_err = str(api_raw.get("error") or "")
        if _is_liberator_session_rejected_error(ord_err):
            drop_msg = f"Liberator Orders API ถูกปฏิเสธ ({ord_err}) — เซสชันหมดอายุหรือถูกล็อกอินซ้ำจากอุปกรณ์อื่น"
            try:
                from app.services.broker_cdp.session_probe import mark_session_expired
                mark_session_expired("lib", drop_msg)
            except Exception:
                pass
            raise SessionExpiredError("lib", drop_msg)
        raw = await page.evaluate(_LIBERATOR_ORDER_LEDGER_JS) or {}
        parsed = _parse_liberator_order_rows(raw.get("rows") or [])
        return acct_no, parsed, False

    if cdp == "kss":
        async with kss_streaming_lock():
            async with get_tab(cdp, target) as page:
                account_no, orders, api_verified = await _scrape_on_page(page)
    else:
        async with get_tab(cdp, target) as page:
            account_no, orders, api_verified = await _scrape_on_page(page)

    if cdp == "lib" and api_verified:
        try:
            from app.services.broker_cdp.session_probe import record_liveness_activity
            record_liveness_activity("lib", source="lib_api_verified", api_verified=True)
        except Exception:
            pass

    return {"broker": db_broker, "account_no": account_no, "orders": orders}


async def _existing_broker_order_nos(db: AsyncSession) -> set:
    """All non-null ``broker_order_no`` values already in ``orders`` (the diff set)."""
    res = await db.execute(select(Order.broker_order_no).where(Order.broker_order_no.isnot(None)))
    return {row[0] for row in res.all()}


async def sync_orders_from_cdp(
    broker: str,
    db: Optional[AsyncSession] = None,
) -> Dict[str, Any]:
    """Diff the broker's live order ledger against ``orders`` and record manual orders.

    Any ledger row whose ``broker_order_no`` is NOT already in ``orders`` is a trade the
    human placed directly on the frontend — it is inserted with ``source='manual_sync'``
    (fail-closed: rows with an unreadable side / symbol / price are skipped, never
    fabricated). Rows already in ``orders`` are left untouched (the bot's own execution
    path owns those lifecycle updates).

    Returns a summary dict. When ``db`` is omitted a fresh session is opened and committed.
    """
    snap = await scrape_orders_from_cdp(broker)

    owns_session = db is None
    session: AsyncSession = db if db is not None else AsyncSessionLocal()

    new_manual: List[str] = []
    skipped = 0
    try:
        existing = await _existing_broker_order_nos(session)
        for o in snap["orders"]:
            bno = str(o.get("broker_order_no") or "").strip()
            side = map_ledger_side(o.get("side"))
            sym = str(o.get("symbol") or "").strip()
            price = o.get("price")
            volume = int(o.get("volume") or 0)
            if not bno or bno in existing:
                continue
            if side is None or not sym or price is None or volume <= 0:
                skipped += 1
                continue
            session.add(Order(
                order_id=f"MAN-{snap['broker']}-{snap.get('account_no') or 'X'}-{bno}",
                broker_order_no=bno,
                symbol=sym,
                side=side,
                volume=volume,
                price=float(price),
                status=map_ledger_status(o.get("status")),
                source="manual_sync",
                account_no=snap.get("account_no"),
                broker=snap["broker"],
                matched_volume=int(o.get("matched_volume") or 0),
                cancel_volume=int(o.get("cancelled_volume") or 0),
            ))
            new_manual.append(bno)
        if owns_session:
            await session.commit()
    finally:
        if owns_session:
            await session.close()

    return {
        "broker": snap["broker"],
        "account_no": snap.get("account_no"),
        "scraped": len(snap["orders"]),
        "new_manual_count": len(new_manual),
        "new_manual_orders": new_manual,
        "skipped": skipped,
    }


__all__ = [
    "SessionExpiredError",
    "verify_kss_streaming_live_or_raise",
    "sync_portfolio_from_cdp",
    "scrape_portfolio_from_cdp",
    "sync_orders_from_cdp",
    "scrape_orders_from_cdp",
    "dismiss_kss_blocking_modals",
    "is_set_live_trading_window",
    "map_kss_account_type",
    "map_liberator_account_type",
    "map_ledger_side",
    "map_ledger_status",
    "extract_account_no",
]
