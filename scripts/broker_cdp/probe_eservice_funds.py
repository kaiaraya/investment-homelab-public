#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Strictly READ-ONLY eService Funds Probe CLI for Liberator (9334) & KSS (9333).

Usage:
    .venv/bin/python scripts/broker_cdp/probe_eservice_funds.py --broker lib
    .venv/bin/python scripts/broker_cdp/probe_eservice_funds.py --broker kss
    .venv/bin/python scripts/broker_cdp/probe_eservice_funds.py --broker all

STRICT SAFETY RULES:
- Read-only only: NEVER submits any deposit/withdraw transaction, NEVER fills a PIN,
  NEVER triggers login/2FA/SMS OTP (Invariant 9), NEVER closes existing Chrome tabs
  or the Chrome browser.
- Uses ``open_temp_cdp_page`` so ONLY the temporary page (and any popup it creates)
  is closed in ``finally:`` before ``await pw.stop()``.
- Zero secret leakage: masks/redacts JWT tokens, cookies, ViewState blobs, personal
  names, emails, phones, citizen IDs, account/bank numbers, and base64 QR payloads.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, parse_qsl, urlparse

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.broker_cdp.client import (  # noqa: E402
    cdp_url_for,
    is_cdp_available,
    open_temp_cdp_page,
    resolve_target_tab,
)

# --------------------------------------------------------------------------- #
# Redaction & sanitization helpers (zero secret leakage)
# --------------------------------------------------------------------------- #
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_DATA_URI_RE = re.compile(r"data:([a-zA-Z0-9/+.-]+);base64,[A-Za-z0-9+/=\s]+")
_THAI_CID_RE = re.compile(r"\b\d-\d{4}-\d{5}-\d{2}-\d\b")
_BANK_DASH_RE = re.compile(r"\b\d{3}-\d-\d{5}-\d\b|\b\d{3}-\d{3,}-\d{1,}\b")
_KSS_ACCT_RE = re.compile(r"\b(\d{5,9})-(\d{1,2})\b")
_LONG_DIGIT_RE = re.compile(r"\b\d{6,16}\b")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"\b0[689]\d[- ]?\d{3}[- ]?\d{4}\b")
_THAI_NAME_RE = re.compile(r"(นาย|นางสาว|นาง|น\.ส\.|คุณ)\s*[ก-๙]{2,}\s+[ก-๙]{2,}")
_EN_NAME_RE = re.compile(r"\b(MR\.?|MRS\.?|MS\.?|MISS)\s+[A-Z]{2,}(?:\s+[A-Z]{2,})+", re.I)

_SENSITIVE_KEY_RE = re.compile(
    r"(token|auth|secret|pass|pwd|pin|otp|cookie|session|jwt|signature|key|"
    r"citizen|idcard|id_card|cid|passport|mobile|phone|tel|email|address|"
    r"fname|lname|firstname|lastname|fullname|custname|customername|holder|"
    r"bankacc|bank_acc|accountno|account_no|accno|acc_no|accountnumber|account_number|"
    r"cardno|qr|image|base64|payload|barcode|refno|ref_no|ref1|ref2|ref3|"
    r"biller|user_id|userid|clientid|client_id|customerid|customer_id|custcode|cust_code|"
    r"viewstate|eventvalidation|verificationtoken|antiforgery|sso|ticket|^s$)",
    re.I,
)

_SAFE_ENUM_KEY_RE = re.compile(
    r"^(errorcode|error_code|code|status|statuscode|status_code|success|ok|"
    r"issuccess|is_success|currency|bankcode|bank_code|bankshortname|bank_short_name|"
    r"bankname|bank_name|banknameth|banknameen|channel|method|type|accounttype|account_type|"
    r"acctype|acc_type|product|market|side|lang|theme|iswithdrawall|is_withdraw_all|"
    r"allow|enabled|active|minamount|min_amount|maxamount|max_amount|fee|feerate|vat|"
    r"effectivedate|effective_date|settlementdate|settlement_date|businessdate|business_date|"
    r"cutoff|cutofftime|cutoff_time|message|msg|errmsg|err_msg|errormessage|error_message|"
    r"ispin|requirepin|needpin|isotp|requireotp|needotp|isats|ats)$",
    re.I,
)

_SAFE_QUERY_KEYS = {
    "lang", "language", "theme", "locale", "mode", "tab", "type",
    "page", "limit", "v", "ver", "directpage", "channel",
}


def mask_last4(raw: str) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) <= 4:
        return "****"
    return f"****{digits[-4:]}"


def sanitize_text(text: Any, max_len: int = 300) -> str:
    if not text:
        return ""
    s = str(text)
    s = _DATA_URI_RE.sub(lambda m: f"data:{m.group(1)};base64,<REDACTED len={len(m.group(0))}>", s)
    s = _JWT_RE.sub("<REDACTED_JWT>", s)
    s = _EMAIL_RE.sub("<REDACTED_EMAIL>", s)
    s = _PHONE_RE.sub("<REDACTED_PHONE>", s)
    s = _THAI_CID_RE.sub(lambda m: "*-****-*****-*" + m.group(0)[-3:], s)
    s = _BANK_DASH_RE.sub(lambda m: mask_last4(m.group(0)), s)
    s = _KSS_ACCT_RE.sub(
        lambda m: "*" * max(1, len(m.group(1)) - 2) + m.group(1)[-2:] + "-" + m.group(2),
        s,
    )
    s = _LONG_DIGIT_RE.sub(lambda m: mask_last4(m.group(0)), s)
    s = _THAI_NAME_RE.sub(r"\1 <REDACTED_NAME>", s)
    s = _EN_NAME_RE.sub(r"\1 <REDACTED_NAME>", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_len:
        s = s[:max_len] + "..."
    return s


def redact_url(raw_url: str) -> str:
    if not raw_url:
        return ""
    try:
        p = urlparse(raw_url)
        pairs = parse_qsl(p.query, keep_blank_values=True)
        q_out = []
        for k, v in pairs:
            if k.lower() in _SAFE_QUERY_KEYS and not _JWT_RE.search(v):
                q_out.append(f"{k}={sanitize_text(v, 40)}")
            else:
                q_out.append(f"{k}=<REDACTED>")
        q_str = ("?" + "&".join(q_out)) if q_out else ""
        return f"{p.scheme}://{p.netloc}{sanitize_text(p.path, 160)}{q_str}"
    except Exception:
        return sanitize_text(raw_url, 200)


def inspect_jwt_meta(raw_val: str) -> Optional[Dict[str, Any]]:
    s = str(raw_val or "").strip()
    if s.count(".") != 2 or not _JWT_RE.fullmatch(s):
        return None
    parts = s.split(".")
    try:
        def _dec(seg: str) -> Dict[str, Any]:
            padded = seg + "=" * (-len(seg) % 4)
            obj = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
            return obj if isinstance(obj, dict) else {}

        hdr = _dec(parts[0])
        claims = _dec(parts[1])
        now = int(time.time())
        exp = claims.get("exp") if isinstance(claims.get("exp"), (int, float)) else None
        return {
            "alg": hdr.get("alg"),
            "claim_keys": sorted(claims.keys()),
            "exp": int(exp) if exp is not None else None,
            "ttl_seconds": int(exp - now) if exp is not None else None,
            "expired": (exp <= now) if exp is not None else None,
            "token_len": len(s),
            "sha256_prefix16": hashlib.sha256(s.encode("utf-8")).hexdigest()[:16],
        }
    except Exception:
        return {"decode_error": True, "token_len": len(s)}


def redact_json_schema(val: Any, key_name: str = "", depth: int = 0) -> Any:
    if depth > 7:
        return "<MAX_DEPTH>"
    if val is None:
        return "null"
    if isinstance(val, bool):
        return f"bool({val})" if _SAFE_ENUM_KEY_RE.match(key_name) else "bool"
    if isinstance(val, (int, float)):
        kind = type(val).__name__
        return f"{kind}({val})" if _SAFE_ENUM_KEY_RE.match(key_name) else kind
    if isinstance(val, str):
        jm = inspect_jwt_meta(val)
        if jm:
            return {"_type": "jwt_redacted", **jm}
        if _SENSITIVE_KEY_RE.search(key_name):
            return f"string(redacted,len={len(val)})"
        if _SAFE_ENUM_KEY_RE.match(key_name) and len(val) <= 80:
            return f"string(val={sanitize_text(val, 60)!r})"
        if val.startswith("data:image/"):
            return f"string(data_uri:{val.split(',', 1)[0]},len={len(val)})"
        return f"string(len={len(val)})"
    if isinstance(val, list):
        if not val:
            return {"_type": "array", "length": 0, "item_schema": None}
        if all(isinstance(x, dict) for x in val[:10]):
            merged: Dict[str, Any] = {}
            for item in val[:10]:
                for k, v in item.items():
                    if k not in merged or merged[k] == "null":
                        merged[str(k)] = redact_json_schema(v, str(k), depth + 1)
            return {"_type": "array", "length": len(val), "item_schema": merged}
        return {
            "_type": "array",
            "length": len(val),
            "item_schema": redact_json_schema(val[0], key_name, depth + 1),
        }
    if isinstance(val, dict):
        return {str(k): redact_json_schema(v, str(k), depth + 1) for k, v in val.items()}
    return type(val).__name__


# --------------------------------------------------------------------------- #
# Liberator Read-Only eService Probe (port 9334)
# --------------------------------------------------------------------------- #
async def probe_liberator() -> Dict[str, Any]:
    cdp_url = cdp_url_for("liberator")
    report: Dict[str, Any] = {
        "broker": "lib",
        "probe_timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cdp_url": cdp_url,
        "cdp_available": is_cdp_available(cdp_url),
        "verdict": "CDP_OFFLINE",
        "pages": {},
    }
    if not report["cdp_available"]:
        report["error"] = f"Liberator CDP not running at {cdp_url}"
        return report

    async with open_temp_cdp_page("liberator") as (ctx, temp_page):
        tabs = []
        for idx, p in enumerate(ctx.pages):
            if p is temp_page:
                continue
            try:
                title = await p.title()
            except Exception:
                title = ""
            tabs.append({"index": idx, "url": redact_url(p.url or ""), "title": sanitize_text(title, 80)})
        report["open_tabs"] = tabs

        raw_cookies = await ctx.cookies()
        api_token: Optional[str] = None
        cookies_meta = []
        for c in raw_cookies:
            domain = str(c.get("domain") or "")
            if "liberator" not in domain.lower():
                continue
            name = str(c.get("name") or "")
            val = str(c.get("value") or "")
            meta: Dict[str, Any] = {
                "name": name,
                "domain": domain,
                "httpOnly": bool(c.get("httpOnly")),
                "secure": bool(c.get("secure")),
                "value_len": len(val),
            }
            jm = inspect_jwt_meta(val)
            if jm:
                meta["jwt"] = jm
            if name.lower() == "api-token" and val:
                api_token = val
            cookies_meta.append(meta)
        report["liberator_cookies"] = cookies_meta

        # Resolve /va/config eService map from existing WebTrade tab (read-only)
        eservice_urls = {
            "deposit": "https://alternative.liberator.co.th/eservice/deposit",
            "withdraw": "https://alternative.liberator.co.th/eservice/withdraw",
        }
        wt_page = await resolve_target_tab(ctx, "portfolio", "liberator")
        if wt_page is not None and wt_page is not temp_page:
            try:
                cfg_res = await wt_page.evaluate(r"""async () => {
                  const m = (document.cookie || '').match(/(?:^|;\s*)api-token=([^;]+)/);
                  const tok = m ? decodeURIComponent(m[1]) : null;
                  if (!tok) return { ok: false, reason: 'NO_API_TOKEN' };
                  const out = { ok: true, profile: null, config_eservice: null };
                  try {
                    const rp = await fetch('https://webtrade.liberator.co.th/va/profile', {
                      headers: { 'content-type': 'application/json', 'authorization': 'Bearer ' + tok },
                    });
                    let jp = null;
                    try { jp = await rp.json(); } catch (_) {}
                    out.profile = { status: rp.status, errorCode: jp?.errorCode ?? null };
                  } catch (e) { out.profile = { error: String(e) }; }
                  try {
                    const rc = await fetch('https://webtrade.liberator.co.th/va/config', {
                      headers: { 'content-type': 'application/json', 'authorization': 'Bearer ' + tok },
                    });
                    const jc = await rc.json();
                    out.config_eservice = jc?.result?.eService || null;
                  } catch (e) { out.config_eservice = null; }
                  return out;
                }""")
                report["webtrade_checks"] = cfg_res
                es = (cfg_res or {}).get("config_eservice")
                if isinstance(es, dict):
                    if es.get("deposit"):
                        eservice_urls["deposit"] = str(es["deposit"])
                    if es.get("withdraw"):
                        eservice_urls["withdraw"] = str(es["withdraw"])
            except Exception as exc:
                report["webtrade_checks"] = {"error": sanitize_text(str(exc), 160)}

        if not api_token:
            report["verdict"] = "SESSION_EXPIRED"
            report["error"] = "cookie:api-token not present on liberator.co.th"
            return report

        raw_js_urls: List[str] = []
        verdicts: List[str] = []

        for route_name in ("deposit", "withdraw"):
            captured_api: List[Dict[str, Any]] = []
            req_idx: Dict[int, Dict[str, Any]] = {}
            pending: List[asyncio.Task] = []

            def _interesting(rtype: str, url: str) -> bool:
                host = urlparse(url).netloc.lower()
                if any(skip in host for skip in ("google", "doubleclick", "facebook", "hotjar")):
                    return False
                if rtype in ("xhr", "fetch", "document"):
                    return True
                u = url.lower()
                return any(k in u for k in ("/api", "/eservice", "/deposit", "/withdraw", "/bank", "/qr"))

            def _on_req(req, _list=captured_api, _idx=req_idx):
                if not _interesting(req.resource_type, req.url):
                    return
                hdrs = req.headers or {}
                entry: Dict[str, Any] = {
                    "method": req.method,
                    "resource_type": req.resource_type,
                    "url": redact_url(req.url),
                    "has_auth": bool(hdrs.get("authorization") or hdrs.get("Authorization")),
                    "has_csrf": any(
                        "verification" in k.lower() or "xsrf" in k.lower() or "csrf" in k.lower()
                        for k in hdrs.keys()
                    ),
                    "request_body_schema": None,
                    "response_status": None,
                    "response_location": None,
                    "response_body_schema": None,
                }
                if req.post_data:
                    try:
                        entry["request_body_schema"] = redact_json_schema(json.loads(req.post_data))
                    except Exception:
                        qs = parse_qs(req.post_data, keep_blank_values=True)
                        entry["request_body_schema"] = {"_type": "form", "keys": sorted(qs.keys())}
                _list.append(entry)
                _idx[id(req)] = entry

            async def _handle_resp(resp, _idx=req_idx):
                entry = _idx.get(id(resp.request))
                if entry is None:
                    return
                entry["response_status"] = resp.status
                if resp.headers.get("location"):
                    entry["response_location"] = redact_url(resp.headers.get("location", ""))
                ctype = (resp.headers.get("content-type") or "").lower()
                if "json" in ctype:
                    try:
                        entry["response_body_schema"] = redact_json_schema(json.loads(await resp.text()))
                    except Exception as exc:
                        entry["response_body_error"] = sanitize_text(str(exc), 120)

            def _on_resp(resp, _tasks=pending):
                _tasks.append(asyncio.create_task(_handle_resp(resp)))

            temp_page.on("request", _on_req)
            temp_page.on("response", _on_resp)
            target_url = f"{eservice_urls[route_name]}?token={api_token}&lang=th&theme=dark"
            nav_err = None
            try:
                await temp_page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
                try:
                    await temp_page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass
            except Exception as exc:
                nav_err = sanitize_text(str(exc), 200)
            await asyncio.sleep(2.0)
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            temp_page.remove_listener("request", _on_req)
            temp_page.remove_listener("response", _on_resp)

            dom = await temp_page.evaluate(r"""() => {
              const clean = s => (s || '').replace(/\s+/g, ' ').trim();
              const isVis = el => {
                const r = el.getBoundingClientRect();
                return !!(r.width && r.height);
              };
              const forms = Array.from(document.querySelectorAll('form')).map((f, i) => ({
                index: i, id: f.id || '', name: f.getAttribute('name') || '',
                action: f.getAttribute('action') || '', method: (f.getAttribute('method') || 'GET').toUpperCase(),
              }));
              const inputs = Array.from(document.querySelectorAll('input, select, textarea')).map(el => {
                const type = (el.getAttribute('type') || '').toLowerCase();
                const isSecret = ['hidden', 'password'].includes(type) || /token|pin|otp|pass|secret/i.test((el.name || '') + ' ' + (el.id || ''));
                const opts = el.tagName.toLowerCase() === 'select'
                  ? Array.from(el.options).slice(0, 25).map(o => ({ value: o.value, text: clean(o.text), selected: o.selected }))
                  : undefined;
                const lbl = el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : el.closest('label');
                return {
                  tag: el.tagName.toLowerCase(), type, id: el.id || '', name: el.getAttribute('name') || '',
                  placeholder: el.getAttribute('placeholder') || '', required: !!el.required,
                  disabled: !!el.disabled, readonly: !!el.readOnly, visible: isVis(el),
                  label: lbl ? clean(lbl.innerText).slice(0, 120) : '',
                  value_sample: isSecret ? '<REDACTED>' : String(el.value || '').slice(0, 60),
                  options: opts,
                };
              });
              const buttons = Array.from(document.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"]')).map(el => ({
                tag: el.tagName.toLowerCase(), type: el.getAttribute('type') || '',
                id: el.id || '', name: el.getAttribute('name') || '',
                text: clean(el.innerText || el.value || '').slice(0, 100),
                onclick: (el.getAttribute('onclick') || '').slice(0, 160),
                visible: isVis(el), disabled: !!el.disabled,
              }));
              const inlineScripts = Array.from(document.querySelectorAll('script:not([src])'))
                .map((s, idx) => ({ index: idx, content: s.textContent || '' }))
                .filter(s => s.content.trim().length > 0);
              const jsUrls = Array.from(new Set([
                ...Array.from(document.querySelectorAll('script[src]')).map(s => s.src),
                ...performance.getEntriesByType('resource').filter(r => r.name.includes('.js')).map(r => r.name),
              ]));
              return {
                final_url: location.href,
                title: document.title,
                body_lines: (document.body ? document.body.innerText : '').split('\n').map(l => clean(l)).filter(Boolean).slice(0, 120),
                forms, inputs, buttons, inlineScripts, jsUrls,
              };
            }""")

            final_url = dom.get("final_url") or ""
            final_path = urlparse(final_url).path.lower()
            body_joined = " ".join(dom.get("body_lines") or [])
            if "/outoftime" in final_path or "นอกเวลาทำการ" in body_joined:
                page_status = "OUT_OF_HOURS"
            elif "/unauthorized" in final_path or "กรุณา login" in body_joined.lower():
                page_status = "SESSION_EXPIRED"
            else:
                page_status = "LIVE_FORM_CAPTURED"
            verdicts.append(page_status)

            inline_findings = []
            pat = re.compile(
                r"(\$\.ajax|\$\.post|fetch\s*\(|/eservice/|/api/|deposit|withdraw|promptpay|qrcode|pin|otp|bankAccount|withdrawAll)",
                re.I,
            )
            for sc in dom.get("inlineScripts") or []:
                txt = sc.get("content") or ""
                for m in list(pat.finditer(txt))[:25]:
                    s0 = max(0, m.start() - 180)
                    s1 = min(len(txt), m.end() + 320)
                    inline_findings.append({
                        "script_index": sc["index"],
                        "match": sanitize_text(m.group(0), 80),
                        "snippet": sanitize_text(txt[s0:s1], 480),
                    })

            sanitized_inputs = []
            for inp in dom.get("inputs") or []:
                item = {k: (sanitize_text(v, 140) if isinstance(v, str) else v) for k, v in inp.items() if k != "options"}
                if inp.get("options") is not None:
                    item["options"] = [
                        {
                            "value": sanitize_text(o.get("value", ""), 60),
                            "text": sanitize_text(o.get("text", ""), 80),
                            "selected": bool(o.get("selected")),
                        }
                        for o in inp["options"]
                    ]
                sanitized_inputs.append(item)

            report["pages"][route_name] = {
                "status": page_status,
                "nav_error": nav_err,
                "final_url": redact_url(final_url),
                "title": sanitize_text(dom.get("title") or "", 80),
                "body_lines": [sanitize_text(line, 180) for line in (dom.get("body_lines") or [])],
                "forms": dom.get("forms") or [],
                "inputs": sanitized_inputs,
                "buttons": [
                    {k: (sanitize_text(v, 140) if isinstance(v, str) else v) for k, v in b.items()}
                    for b in (dom.get("buttons") or [])
                ],
                "inline_script_findings": inline_findings[:60],
                "captured_api_calls": captured_api,
                "js_urls": [redact_url(u) for u in (dom.get("jsUrls") or [])],
            }
            raw_js_urls.extend(dom.get("jsUrls") or [])

        # External app JS bundle scan (skipping common vendored libraries)
        vendor_skip = ("gtag", "analytics", "facebook", "hotjar", "jquery", "bootstrap", "popper", "/content/jq.js", "/content/sw.js", "_incapsula_resource")
        app_js = sorted({
            u for u in raw_js_urls
            if "liberator.co.th" in u and not any(sk in u.lower() for sk in vendor_skip)
        })
        if app_js:
            bundle_scan = await temp_page.evaluate(r"""async (urls) => {
              const out = [];
              const re = /(?:deposit|withdraw|promptpay|qrcode|bankAccount|withdrawAll|\bpin\b|\botp\b|\$\.ajax|\$\.post|fetch\s*\()/gi;
              for (const u of urls.slice(0, 20)) {
                try {
                  const r = await fetch(u);
                  if (!r.ok) { out.push({ url: u, status: r.status }); continue; }
                  const txt = await r.text();
                  const hits = [];
                  let m;
                  while ((m = re.exec(txt)) !== null && hits.length < 25) {
                    hits.push({
                      match: m[0].slice(0, 80),
                      snippet: txt.slice(Math.max(0, m.index - 160), Math.min(txt.length, m.index + 300)),
                    });
                  }
                  out.push({ url: u, len: txt.length, hits });
                } catch (e) { out.push({ url: u, error: String(e) }); }
              }
              return out;
            }""", app_js)
            report["external_js_findings"] = [
                {
                    "url": redact_url(item.get("url", "")),
                    "len": item.get("len"),
                    "status": item.get("status"),
                    "error": sanitize_text(item.get("error", ""), 120) if item.get("error") else None,
                    "hits": [
                        {"match": sanitize_text(h["match"], 80), "snippet": sanitize_text(h["snippet"], 420)}
                        for h in (item.get("hits") or [])
                    ],
                }
                for item in (bundle_scan or [])
            ]

        if "LIVE_FORM_CAPTURED" in verdicts:
            report["verdict"] = "LIVE_FORM_CAPTURED"
        elif "OUT_OF_HOURS" in verdicts:
            report["verdict"] = "OUT_OF_HOURS"
        elif "SESSION_EXPIRED" in verdicts:
            report["verdict"] = "SESSION_EXPIRED"
        else:
            report["verdict"] = "UNKNOWN"

    return report


# --------------------------------------------------------------------------- #
# KSS Read-Only eService Probe (port 9333)
# --------------------------------------------------------------------------- #
async def probe_kss() -> Dict[str, Any]:
    cdp_url = cdp_url_for("kss")
    report: Dict[str, Any] = {
        "broker": "kss",
        "probe_timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cdp_url": cdp_url,
        "cdp_available": is_cdp_available(cdp_url),
        "verdict": "CDP_OFFLINE",
    }
    if not report["cdp_available"]:
        report["error"] = f"KSS CDP not running at {cdp_url}"
        return report

    async with open_temp_cdp_page("kss") as (ctx, temp_page):
        tabs = []
        for idx, p in enumerate(ctx.pages):
            if p is temp_page:
                continue
            try:
                title = await p.title()
            except Exception:
                title = ""
            tabs.append({"index": idx, "url": redact_url(p.url or ""), "title": sanitize_text(title, 80)})
        report["open_tabs"] = tabs

        # Part A: QuickDeposit Static QR (Credit Balance)
        sso_url = "https://www.krungsrisecurities.com/th/main/Open_KSS.aspx?directpage=sso_quick_deposit&channel=web&lang=th"
        await temp_page.goto(sso_url, wait_until="domcontentloaded", timeout=30000)
        try:
            await temp_page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        await asyncio.sleep(1.5)

        u_low = (temp_page.url or "").lower()
        if any(k in u_low for k in ("login", "index.aspx", "error_timeout", "page_not_found")):
            report["verdict"] = "SESSION_EXPIRED"
            report["quickdeposit"] = {"url": redact_url(temp_page.url or ""), "status": "SESSION_EXPIRED"}
            return report

        cb_btn = await temp_page.evaluate(r"""() => {
          for (const tr of document.querySelectorAll('table tr')) {
            const txt = (tr.innerText || '').trim();
            if (/credit\s*balance/i.test(txt)) {
              const inp = tr.querySelector('input[type="submit"], button');
              if (inp) return { found: true, id: inp.id || '', row_text: txt };
            }
          }
          return { found: false };
        }""")
        qd_summary: Dict[str, Any] = {
            "url_before_click": redact_url(temp_page.url or ""),
            "credit_balance_button": {
                "found": bool(cb_btn.get("found")),
                "id": cb_btn.get("id", ""),
                "row_text": sanitize_text(cb_btn.get("row_text", ""), 120),
            },
        }
        if cb_btn.get("found") and cb_btn.get("id"):
            await temp_page.click(f"#{cb_btn['id']}")
            try:
                await temp_page.wait_for_selector("#imgQrCode", timeout=20000)
            except Exception:
                pass
            qr_info = await temp_page.evaluate(r"""() => {
              const img = document.querySelector('#imgQrCode');
              const src = img ? (img.getAttribute('src') || '') : '';
              const txt = sel => {
                const el = document.querySelector(sel);
                return el ? (el.innerText || '').trim() : '';
              };
              return {
                has_qr_img: !!img,
                is_data_png: src.startsWith('data:image/png;base64,'),
                qr_src_len: src.length,
                naturalWidth: img ? img.naturalWidth : 0,
                naturalHeight: img ? img.naturalHeight : 0,
                lblSelectAccType: txt('#lblSelectAccType'),
                lblRef2_visible_ref1: txt('#lblRef2'),
                lblRef1_visible_ref2: txt('#lblRef1'),
              };
            }""")
            qd_summary["after_click"] = {
                "url": redact_url(temp_page.url or ""),
                "has_qr_img": bool(qr_info.get("has_qr_img")),
                "is_data_png": bool(qr_info.get("is_data_png")),
                "qr_src_len": int(qr_info.get("qr_src_len") or 0),
                "naturalWidth": int(qr_info.get("naturalWidth") or 0),
                "naturalHeight": int(qr_info.get("naturalHeight") or 0),
                "lblSelectAccType": sanitize_text(qr_info.get("lblSelectAccType", ""), 80),
                "lblRef2_visible_ref1": sanitize_text(qr_info.get("lblRef2_visible_ref1", ""), 80),
                "lblRef1_visible_ref2": sanitize_text(qr_info.get("lblRef1_visible_ref2", ""), 80),
            }
        report["quickdeposit"] = qd_summary

        # Part B: Withdraw ATS Step 1 -> Step 2 (Credit Balance, strictly read-only on Step 2)
        wd_url = "https://www.krungsrisecurities.com/th/asset-management/withdrawal-ats-system.aspx"
        await temp_page.goto(wd_url, wait_until="domcontentloaded", timeout=30000)
        try:
            await temp_page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass

        wd_frame = None
        for _ in range(20):
            for fr in temp_page.frames:
                if "cstransfer_withdrawal" in (fr.url or "").lower():
                    wd_frame = fr
                    break
            if wd_frame is not None:
                break
            await asyncio.sleep(0.5)

        if wd_frame is None:
            report["withdraw_ats"] = {"status": "IFRAME_NOT_FOUND"}
        else:
            await wd_frame.check("#for_margin")
            await wd_frame.click("#Submit")
            for _ in range(25):
                await asyncio.sleep(0.5)
                if "cstransfer_withdrawal.aspx" in (wd_frame.url or "").lower():
                    break
            step2 = await wd_frame.evaluate(r"""() => {
              const clean = s => (s || '').replace(/\s+/g, ' ').trim();
              const disp = document.querySelector('input[name="dispForAccount"]');
              const forAcc = document.querySelector('input[name="ForAccount"]');
              const fontRed = document.querySelector('font[color="#B22222"]');
              const selDate = document.querySelector('select#Fromdate');
              const dates = selDate ? Array.from(selDate.options).map(o => o.value).filter(Boolean) : [];
              const bankTbl = document.querySelector('table.topLineBrown.leftLineBrown');
              const bankRows = bankTbl
                ? Array.from(bankTbl.querySelectorAll('tr')).map(tr =>
                    Array.from(tr.children).map(td => clean(td.innerText || ''))
                  )
                : [];
              return {
                url: location.href,
                dispForAccount: disp ? (disp.value || '') : '',
                forAccountHidden: forAcc ? (forAcc.value || '') : '',
                balanceText: fontRed ? clean(fontRed.innerText || '') : '',
                tran_dates: dates,
                has_AMT: !!document.querySelector('#AMT'),
                has_ALL: !!document.querySelector('#ALL'),
                has_EE: !!document.querySelector('#EE'),
                has_withdraw_amount: !!document.querySelector('#withdraw_amount'),
                has_pin: !!document.querySelector('#pin'),
                has_submit: !!document.querySelector('#Submit'),
                bank_rows: bankRows,
              };
            }""")
            safe_bank_rows = []
            for row in step2.get("bank_rows") or []:
                if row and any(k in row[0] for k in ("ชื่อบัญชี", "ชื่อลูกค้า")):
                    safe_bank_rows.append([row[0], "<REDACTED_NAME>"])
                else:
                    safe_bank_rows.append([sanitize_text(c, 120) for c in row])
            report["withdraw_ats"] = {
                "step2_url": redact_url(step2.get("url", "")),
                "is_credit_balance": "credit_balance" in (step2.get("dispForAccount") or "").lower(),
                "dispForAccount": sanitize_text(step2.get("dispForAccount", ""), 100),
                "forAccountHidden": sanitize_text(step2.get("forAccountHidden", ""), 100),
                "balanceText": sanitize_text(step2.get("balanceText", ""), 240),
                "tran_dates": step2.get("tran_dates") or [],
                "selectors_verified": {
                    "#AMT": bool(step2.get("has_AMT")),
                    "#ALL": bool(step2.get("has_ALL")),
                    "#EE": bool(step2.get("has_EE")),
                    "#withdraw_amount": bool(step2.get("has_withdraw_amount")),
                    "#pin": bool(step2.get("has_pin")),
                    "#Submit": bool(step2.get("has_submit")),
                },
                "bank_rows": safe_bank_rows,
            }
        report["verdict"] = "LIVE_FORM_CAPTURED"

    return report


# --------------------------------------------------------------------------- #
# CLI entry point
# --------------------------------------------------------------------------- #
def _default_output_path(broker: str, out_dir: Path) -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return out_dir / f"probe_{broker}_{ts}.json"


async def _run_cli(args: argparse.Namespace) -> int:
    brokers = ["lib", "kss"] if args.broker == "all" else [args.broker]
    out_dir = Path(args.out_dir)
    exit_code = 0

    for b in brokers:
        res = await (probe_liberator() if b == "lib" else probe_kss())
        out_path = Path(args.out) if (args.out and len(brokers) == 1) else _default_output_path(b, out_dir)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        verdict = res.get("verdict", "UNKNOWN")
        print(f"[{b.upper()}] verdict={verdict} | report={out_path}")
        if b == "lib":
            for rname, pdata in (res.get("pages") or {}).items():
                print(
                    f"  - /eservice/{rname}: status={pdata.get('status')} "
                    f"forms={len(pdata.get('forms') or [])} "
                    f"inputs={len(pdata.get('inputs') or [])} "
                    f"buttons={len(pdata.get('buttons') or [])} "
                    f"api_calls={len(pdata.get('captured_api_calls') or [])}"
                )
        elif b == "kss":
            qd_after = (res.get("quickdeposit") or {}).get("after_click") or {}
            wd = res.get("withdraw_ats") or {}
            print(
                f"  - QuickDeposit: has_qr={qd_after.get('has_qr_img')} "
                f"dims={qd_after.get('naturalWidth')}x{qd_after.get('naturalHeight')}"
            )
            print(
                f"  - Withdraw ATS: credit_balance={wd.get('is_credit_balance')} "
                f"tran_dates={wd.get('tran_dates')}"
            )
        if verdict != "LIVE_FORM_CAPTURED":
            exit_code = 1

    return exit_code


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only eService funds probe for Liberator (9334) and KSS (9333).",
    )
    parser.add_argument(
        "--broker",
        choices=("lib", "kss", "all"),
        default="lib",
        help="Target broker to probe (default: lib).",
    )
    parser.add_argument(
        "--out",
        default="",
        help="Explicit output JSON path (valid when --broker is lib or kss).",
    )
    parser.add_argument(
        "--out-dir",
        default=str(REPO_ROOT / "data" / "eservice_probes"),
        help="Directory for timestamped JSON reports when --out is not provided.",
    )
    args = parser.parse_args(argv)
    return asyncio.run(_run_cli(args))


if __name__ == "__main__":
    raise SystemExit(main())
