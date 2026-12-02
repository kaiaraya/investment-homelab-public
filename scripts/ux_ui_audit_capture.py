#!/usr/bin/env python3
"""
scripts/ux_ui_audit_capture.py — Multi-viewport Playwright visual capture & DOM/WCAG audit.

Captures rendered PNG screenshots and computes automated WCAG AA contrast,
horizontal overflow, touch-target, and theme-token audits across:
  1. LINE OA Rich Menu (2500x843)
  2. LINE MiniApp (390x844 mobile) — all 5 tabs + Inbox + TH/EN + Schedule day types
  3. Homelab Web Console /console (1440x900)
  4. Trading Runbook Site pages (daily.html, index.html, sbl.html, weekly/index.html, latest_dashboard.html)

Usage:
  .venv/bin/python scripts/ux_ui_audit_capture.py --out /tmp/ux_audit --runbook-dir /path/to/runbook_preview
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import socket
import struct
import sys
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
import uvicorn

from app.console import CONSOLE_HTML
from app.miniapp.router import NoCacheStaticFiles, STATIC_DIR, router as miniapp_router
from app.services.line_cli.rich_menu import (
    RICH_MENU_HEIGHT,
    RICH_MENU_WIDTH,
    get_rich_menu_html,
)

# JS injected into every page to compute overflow, WCAG contrast issues, touch targets & visible text
AUDIT_JS = r"""
() => {
  const parseRgb = (str) => {
    if (!str) return null;
    const m = str.match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)/i);
    if (!m) return null;
    return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])];
  };
  const blend = (fg, bg) => {
    const a = fg[3];
    return [
      fg[0] * a + bg[0] * (1 - a),
      fg[1] * a + bg[1] * (1 - a),
      fg[2] * a + bg[2] * (1 - a),
      1,
    ];
  };
  const relLum = ([r, g, b]) => {
    const f = (c) => {
      const s = c / 255;
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  const contrast = (c1, c2) => {
    const l1 = relLum(c1);
    const l2 = relLum(c2);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };
  const effectiveBg = (el) => {
    const stack = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const bg = parseRgb(getComputedStyle(cur).backgroundColor);
      if (bg && bg[3] > 0) stack.push(bg);
      cur = cur.parentElement;
    }
    let acc = [247, 245, 240, 1]; // ivory fallback
    for (let i = stack.length - 1; i >= 0; i--) {
      acc = blend(stack[i], acc);
    }
    return acc;
  };

  const docEl = document.documentElement;
  const body = document.body;
  const overflowPx = Math.max(0, Math.round(docEl.scrollWidth - docEl.clientWidth));
  const bodyBg = getComputedStyle(body).backgroundColor;

  const contrastIssues = [];
  const smallButtons = [];
  const isMobile = window.innerWidth <= 480;

  const els = Array.from(document.querySelectorAll("body *"));
  for (const el of els) {
    const style = getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || Number(style.opacity) < 0.15) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;

    // Check touch targets on mobile for primary buttons & nav tabs
    if (isMobile && (el.classList.contains("btn") || el.classList.contains("tab-btn"))) {
      if (rect.height < 42) {
        smallButtons.push({
          tag: el.tagName.toLowerCase(),
          cls: el.className,
          text: (el.innerText || "").trim().slice(0, 30),
          h: Math.round(rect.height),
          w: Math.round(rect.width),
        });
      }
    }

    // Check contrast on leaf text elements
    const directText = Array.from(el.childNodes)
      .filter((n) => n.nodeType === 3)
      .map((n) => n.textContent.trim())
      .join(" ")
      .trim();
    if (!directText || directText.length < 2) continue;
    const fg = parseRgb(style.color);
    if (!fg) continue;
    const bg = effectiveBg(el);
    const effFg = fg[3] < 1 ? blend(fg, bg) : fg;
    const ratio = contrast(effFg, bg);
    const fs = parseFloat(style.fontSize) || 14;
    const fw = parseInt(style.fontWeight, 10) || 400;
    const isLarge = fs >= 24 || (fs >= 18.66 && fw >= 700);
    const minReq = isLarge ? 3.0 : 4.5;
    if (ratio < minReq) {
      contrastIssues.push({
        text: directText.slice(0, 40),
        cls: String(el.className || "").slice(0, 40),
        ratio: Number(ratio.toFixed(2)),
        min: minReq,
        fg: style.color,
        bg: `rgb(${Math.round(bg[0])},${Math.round(bg[1])},${Math.round(bg[2])})`,
        fs: Math.round(fs),
      });
    }
  }

  const inboxDrawer = document.getElementById("inbox-drawer");
  const inboxVisible = inboxDrawer && !inboxDrawer.classList.contains("hidden");
  const sampleSource = inboxVisible ? inboxDrawer : body;

  return {
    viewport: { w: window.innerWidth, h: window.innerHeight },
    overflow_px: overflowPx,
    body_bg: bodyBg,
    contrast_issue_count: contrastIssues.length,
    contrast_issues: contrastIssues.slice(0, 12),
    small_touch_targets: smallButtons.slice(0, 10),
    visible_text_sample: (sampleSource.innerText || "").replace(/\s+/g, " ").trim().slice(0, 600),
  };
}
"""


def _build_mock_schedule(day_type: str) -> Dict[str, Any]:
    if day_type == "MARKET_HOLIDAY":
        nw_days = [
            {"date": "2026-12-07", "weekday_th": "จ.", "weekday_en": "Mon", "short_th": "จ. 7 ธ.ค.", "short_en": "Mon 7 Dec", "is_open": False, "holiday_name": "ชดเชยวันพ่อแห่งชาติ", "token_th": "จ.7🔴", "token_en": "Mon 7"},
            {"date": "2026-12-08", "weekday_th": "อ.", "weekday_en": "Tue", "short_th": "อ. 8 ธ.ค.", "short_en": "Tue 8 Dec", "is_open": True, "holiday_name": None, "token_th": "อ.8🟢", "token_en": "Tue 8"},
            {"date": "2026-12-09", "weekday_th": "พ.", "weekday_en": "Wed", "short_th": "พ. 9 ธ.ค.", "short_en": "Wed 9 Dec", "is_open": True, "holiday_name": None, "token_th": "พ.9🟢", "token_en": "Wed 9"},
            {"date": "2026-12-10", "weekday_th": "พฤ.", "weekday_en": "Thu", "short_th": "พฤ. 10 ธ.ค.", "short_en": "Thu 10 Dec", "is_open": False, "holiday_name": "วันรัฐธรรมนูญ", "token_th": "พฤ.10🔴", "token_en": "Thu 10"},
            {"date": "2026-12-11", "weekday_th": "ศ.", "weekday_en": "Fri", "short_th": "ศ. 11 ธ.ค.", "short_en": "Fri 11 Dec", "is_open": True, "holiday_name": None, "token_th": "ศ.11🟢", "token_en": "Fri 11"},
        ]
        next_week = {
            "ref_date": "2026-12-07",
            "week_start": "2026-12-07",
            "week_end": "2026-12-11",
            "range_label_th": "7–11 ธ.ค.",
            "range_label_en": "7–11 Dec",
            "open_count": 3,
            "total_weekdays": 5,
            "days": nw_days,
            "holidays": [
                {"date": "2026-12-07", "short_th": "จ. 7 ธ.ค.", "short_en": "Mon 7 Dec", "holiday_name": "ชดเชยวันพ่อแห่งชาติ"},
                {"date": "2026-12-10", "short_th": "พฤ. 10 ธ.ค.", "short_en": "Thu 10 Dec", "holiday_name": "วันรัฐธรรมนูญ"},
            ],
        }
    else:
        nw_days = [
            {"date": "2026-11-23", "weekday_th": "จ.", "weekday_en": "Mon", "short_th": "จ. 23 พ.ย.", "short_en": "Mon 23 Nov", "is_open": True, "holiday_name": None, "token_th": "จ.23🟢", "token_en": "Mon 23"},
            {"date": "2026-11-24", "weekday_th": "อ.", "weekday_en": "Tue", "short_th": "อ. 24 พ.ย.", "short_en": "Tue 24 Nov", "is_open": True, "holiday_name": None, "token_th": "อ.24🟢", "token_en": "Tue 24"},
            {"date": "2026-11-25", "weekday_th": "พ.", "weekday_en": "Wed", "short_th": "พ. 25 พ.ย.", "short_en": "Wed 25 Nov", "is_open": True, "holiday_name": None, "token_th": "พ.25🟢", "token_en": "Wed 25"},
            {"date": "2026-11-26", "weekday_th": "พฤ.", "weekday_en": "Thu", "short_th": "พฤ. 26 พ.ย.", "short_en": "Thu 26 Nov", "is_open": True, "holiday_name": None, "token_th": "พฤ.26🟢", "token_en": "Thu 26"},
            {"date": "2026-11-27", "weekday_th": "ศ.", "weekday_en": "Fri", "short_th": "ศ. 27 พ.ย.", "short_en": "Fri 27 Nov", "is_open": True, "holiday_name": None, "token_th": "ศ.27🟢", "token_en": "Fri 27"},
        ]
        next_week = {
            "ref_date": "2026-11-21",
            "week_start": "2026-11-23",
            "week_end": "2026-11-27",
            "range_label_th": "23–27 พ.ย.",
            "range_label_en": "23–27 Nov",
            "open_count": 5,
            "total_weekdays": 5,
            "days": nw_days,
            "holidays": [],
        }
    meta = {
        "TRADING_DAY": {
            "daily_date": "2026-11-23",
            "weekday": 0,
            "is_weekday": True,
            "is_trading_day": True,
            "is_holiday": False,
            "holiday_name": None,
            "today_schedule_scope": "daily",
            "day_label_th": "วันทำการตลาด SET",
            "day_label_en": "SET Trading Day",
            "next_trading_day_label": "อ. 24 พ.ย.",
            "next_trading_day_label_en": "Tue 24 Nov",
        },
        "SATURDAY": {
            "daily_date": "2026-11-21",
            "weekday": 5,
            "is_weekday": False,
            "is_trading_day": False,
            "is_holiday": False,
            "holiday_name": None,
            "today_schedule_scope": "weekly",
            "day_label_th": "วันเสาร์ (รอบรายสัปดาห์)",
            "day_label_en": "Saturday (Weekly Cycle)",
            "next_trading_day_label": "จ. 23 พ.ย.",
            "next_trading_day_label_en": "Mon 23 Nov",
        },
        "SUNDAY": {
            "daily_date": "2026-11-22",
            "weekday": 6,
            "is_weekday": False,
            "is_trading_day": False,
            "is_holiday": False,
            "holiday_name": None,
            "today_schedule_scope": "closed",
            "day_label_th": "วันอาทิตย์ (ตลาดปิด)",
            "day_label_en": "Sunday (Market Closed)",
            "next_trading_day_label": "จ. 23 พ.ย.",
            "next_trading_day_label_en": "Mon 23 Nov",
        },
        "MARKET_HOLIDAY": {
            "daily_date": "2026-12-07",
            "weekday": 0,
            "is_weekday": True,
            "is_trading_day": False,
            "is_holiday": True,
            "holiday_name": "ชดเชยวันพ่อแห่งชาติ",
            "today_schedule_scope": "closed",
            "day_label_th": "วันหยุดตลาด SET (ชดเชยวันพ่อแห่งชาติ)",
            "day_label_en": "SET Market Holiday (ชดเชยวันพ่อแห่งชาติ)",
            "next_trading_day_label": "อ. 8 ธ.ค.",
            "next_trading_day_label_en": "Tue 8 Dec",
        },
    }[day_type]
    is_tr = meta["is_trading_day"]
    from app.services.set_calendar import week_market_calendar

    ref_d = meta["daily_date"]
    return {
        **meta,
        "day_type": day_type,
        "now_bkk": "10:15:00",
        "master_enabled": True,
        "dry_run": True,
        "kill_switch": {"is_active": False},
        "next_run": {"scheduled_time": "11:12", "eta_minutes": 57} if is_tr else None,
        "week_calendar": week_market_calendar(ref_d, week_offset=0),
        "next_week_calendar": week_market_calendar(ref_d, week_offset=1),
        "windows": [
            {"id": "w2_morning", "start": "10:30", "end": "12:30", "period": "10:30–12:30", "mode": "lure", "tradable": True, "enabled": True, "label": "รอบเช้า", "in_window_now": False, "run": {"status": "PENDING" if is_tr else "MARKET_CLOSED", "scheduled_time": "11:12" if is_tr else None}},
            {"id": "w4_afternoon", "start": "14:00", "end": "16:00", "period": "14:00–16:00", "mode": "lure", "tradable": True, "enabled": True, "label": "รอบบ่าย", "in_window_now": False, "run": {"status": "PENDING" if is_tr else "MARKET_CLOSED", "scheduled_time": "14:40" if is_tr else None}},
            {"id": "w5_close", "start": "16:00", "end": "16:30", "period": "16:00–16:30", "mode": "match", "tradable": True, "enabled": True, "label": "ก่อนปิดตลาด", "in_window_now": False, "run": {"status": "PENDING" if is_tr else "MARKET_CLOSED", "scheduled_time": "16:15" if is_tr else None}},
            {"id": "w6_post_close", "start": "16:40", "end": "16:55", "period": "16:30–17:00", "mode": "post_close", "tradable": True, "enabled": True, "label": "หลังปิดตลาด", "in_window_now": False, "run": {"status": "PENDING" if is_tr else "MARKET_CLOSED", "scheduled_time": "16:46" if is_tr else None}},
        ],
        "runbook_exit": {
            "auto_enabled": True,
            "is_holiday": meta["is_holiday"],
            "holiday_name": meta["holiday_name"],
            "market_phase": "MARKET_OPEN_AM" if is_tr else ("HOLIDAY" if meta["is_holiday"] else "WEEKEND"),
            "queue": {"status": "DONE", "scheduled_time": "10:12", "finished_at": "10:12:30", "counts": {"executed": 1, "skipped": 0}} if is_tr else None,
        },
        "premarket_reminder": {"enabled": True, "event_enabled": True, "reminder_time": "09:30", "window_end": "09:55", "today_status": "ALL_READY" if is_tr else "MARKET_CLOSED"},
        "daily_morning": {"scheduled_time": "07:00", "status": "OK" if is_tr else "PENDING", "ran_today": is_tr, "started": "2026-11-23T07:00:12" if is_tr else None, "stages": [{"id": "fetch", "status": "ok"}, {"id": "dashboard", "status": "ok"}], "dashboard_url": "/latest_dashboard.html", "daily_url": "/daily.html"},
        "daily_sentiment_check": {"scheduled_times": ["09:40", "12:45", "13:30"], "status": "OK" if is_tr else "PENDING", "latest_score": 44, "latest_report_date": "2026-11-20", "runs_today": [{"slot": "09:40", "changed": False, "failed": False}] if is_tr else []},
        "eod": {"enabled": True, "push_time": "17:05", "line_push_enabled": False, "last_result": None, "today_net_equity": None},
        "daily_eod_sync": {"scheduled_time": "17:30", "status": "PENDING", "ran_post_close_today": False, "started": None, "stages": []},
        "weekly_pipeline": {
            "scheduled_time": "เสาร์ 09:00",
            "available": True,
            "ran_today": day_type == "SATURDAY",
            "status": "OK",
            "today_status": "OK" if day_type == "SATURDAY" else "PENDING",
            "week_start": "2026-11-16",
            "week_end": "2026-11-21",
            "started": "2026-11-21T09:00:08",
            "seconds": 42.3,
            "failed": False,
            "enrichment": {"universe": {"label_th": "SET100+sSET (198 หุ้น)"}, "closed_breakouts": {"total": 14, "long": 9, "short": 5}},
            "next_week_market": next_week,
        },
        "next_week_market": next_week,
    }


def _build_mock_eod_entries(mode: str = "long") -> list[Dict[str, Any]]:
    if mode == "short":
        return [
            {"date": "2026-11-18", "total_net_equity": 635402.67, "kss_margin_net_equity": 410741.58, "lib_cash_net_equity": 224661.09},
            {"date": "2026-11-19", "total_net_equity": 634951.92, "kss_margin_net_equity": 410290.83, "lib_cash_net_equity": 224661.09},
            {"date": "2026-11-20", "total_net_equity": 641218.11, "kss_margin_net_equity": 416557.02, "lib_cash_net_equity": 224661.09},
        ]
    from datetime import date, timedelta

    base_d = date(2026, 10, 6)
    vals = [
        600000.0, 604500.0, 608200.0, 612000.0, 609500.0, 605800.0, 601200.0,
        598400.0, 602900.0, 607100.0, 611800.0, 615400.0, 619000.0, 616500.0,
        614200.0, 618800.0, 623500.0, 628100.0, 626000.0, 631400.0, 635900.0,
        639200.0, 635402.67, 634951.92, 641218.11, 645800.0, 649300.0, 653100.0,
        650400.0, 656200.0, 661800.0, 664500.0,
    ]
    entries = []
    cur_d = base_d
    idx = 0
    while idx < len(vals):
        if cur_d.weekday() < 5:
            eq = vals[idx]
            entries.append(
                {
                    "date": cur_d.isoformat(),
                    "total_net_equity": round(eq, 2),
                    "kss_margin_net_equity": round(eq * 0.64, 2),
                    "lib_cash_net_equity": round(eq * 0.36, 2),
                }
            )
            idx += 1
        cur_d += timedelta(days=1)
    return entries


def _build_mock_qr_png_data_uri(
    accent_rgb: tuple[int, int, int] = (27, 67, 50),
    seed: int = 1,
) -> str:
    """Build a crisp valid 150x150 inline PNG QR mockup using Python stdlib only."""
    grid_n = 25
    scale = 6
    size = grid_n * scale
    white = (255, 255, 255)
    dark = (28, 25, 23)

    def _finder_color(x: int, y: int, ox: int, oy: int) -> Optional[tuple[int, int, int]]:
        lx, ly = x - ox, y - oy
        if 0 <= lx < 7 and 0 <= ly < 7:
            if lx in (0, 6) or ly in (0, 6):
                return dark
            if 2 <= lx <= 4 and 2 <= ly <= 4:
                return accent_rgb
            return white
        return None

    modules: List[List[tuple[int, int, int]]] = [[white] * grid_n for _ in range(grid_n)]
    for y in range(2, grid_n - 2):
        for x in range(2, grid_n - 2):
            fc = (
                _finder_color(x, y, 2, 2)
                or _finder_color(x, y, grid_n - 9, 2)
                or _finder_color(x, y, 2, grid_n - 9)
            )
            if fc is not None:
                modules[y][x] = fc
            elif (x == 9 and y <= 9) or (y == 9 and x <= 9) or (x == grid_n - 10 and y <= 9) or (y == grid_n - 10 and x <= 9):
                modules[y][x] = white
            else:
                h = (x * 37 + y * 17 + seed * 53 + (x ^ y) * 11) % 19
                if h in (0, 2, 5, 7, 11, 13, 16):
                    modules[y][x] = accent_rgb if (x + y) % 5 == 0 else dark

    raw_rows = bytearray()
    for my in range(grid_n):
        row_bytes = bytearray(b"\x00")
        for mx in range(grid_n):
            r, g, b = modules[my][mx]
            row_bytes.extend(bytes((r, g, b)) * scale)
        for _ in range(scale):
            raw_rows.extend(row_bytes)

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    png_bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")


def _create_audit_app(
    schedule_mode_ref: Dict[str, str],
    runbook_dir: Optional[Path],
    audit_state: Optional[Dict[str, Any]] = None,
) -> FastAPI:
    state_cfg = audit_state if audit_state is not None else {}
    app = FastAPI()
    app.mount("/miniapp/static", NoCacheStaticFiles(directory=str(STATIC_DIR)), name="miniapp_static")
    app.include_router(miniapp_router)

    @app.get("/console", response_class=HTMLResponse)
    async def console_page():
        return HTMLResponse(CONSOLE_HTML)

    @app.get("/api/v1/miniapp/me")
    async def me():
        return {"user_id": "U_AUDIT", "display_name": "Audit", "mode": {"is_live": False, "label": "DRY-RUN"}, "kill_switch": {"is_active": False}}

    @app.get("/api/v1/miniapp/brokers/status")
    async def brokers_status():
        brk_mode = str(state_cfg.get("brokers_mode") or "online")
        login_prog_payload: Dict[str, Any] = {"kss": None, "lib": None}
        if brk_mode == "expired":
            brokers_payload = {
                "kss": {
                    "slug": "kss",
                    "label": "Krungsri (KSS)",
                    "authenticated": False,
                    "account": "9000001 (Margin)",
                    "port": 9333,
                    "cdp": {
                        "daemon_up": True,
                        "state": "SESSION_EXPIRED",
                        "pid": 4120,
                        "drop_reason": "Krungsri (KSS) เซสชันหมดอายุหรือถูกล็อกอินซ้ำจากอุปกรณ์อื่น",
                        "sbl": {"state": "SESSION_EXPIRED"},
                    },
                },
                "lib": {
                    "slug": "lib",
                    "label": "Liberator",
                    "authenticated": True,
                    "account": "8000001 (Cash)",
                    "port": 9334,
                    "cdp": {"daemon_up": True, "state": "AUTHENTICATED", "pid": 4185, "token_exp": int(time.time()) + 82000, "token_expires_hhmm": "09:40", "expires_before_market_close": False},
                },
            }
        elif brk_mode == "lib_expiring":
            brokers_payload = {
                "kss": {"slug": "kss", "label": "Krungsri (KSS)", "authenticated": True, "account": "9000001 (Margin)", "port": 9333, "cdp": {"daemon_up": True, "state": "AUTHENTICATED", "pid": 4120, "sbl": {"state": "AUTHENTICATED"}}},
                "lib": {
                    "slug": "lib",
                    "label": "Liberator",
                    "authenticated": True,
                    "account": "8000001 (Cash)",
                    "port": 9334,
                    "cdp": {
                        "daemon_up": True,
                        "state": "AUTHENTICATED",
                        "pid": 4185,
                        "token_exp": int(time.time()) + 1200,
                        "token_expires_hhmm": "11:00",
                        "expires_before_market_close": True,
                    },
                },
            }
        elif brk_mode == "lib_split_brain":
            brokers_payload = {
                "kss": {"slug": "kss", "label": "Krungsri (KSS)", "authenticated": True, "account": "9000001 (Margin)", "port": 9333, "cdp": {"daemon_up": True, "state": "AUTHENTICATED", "pid": 4120, "sbl": {"state": "AUTHENTICATED"}}},
                "lib": {
                    "slug": "lib",
                    "label": "Liberator",
                    "authenticated": False,
                    "account": "8000001 CASH",
                    "port": 9334,
                    "cdp": {
                        "daemon_up": True,
                        "state": "SESSION_EXPIRED",
                        "read_alive": True,
                        "write_revoked": True,
                        "can_trade": False,
                        "drop_reason": "อ่านพอร์ตได้ / ส่งคำสั่งไม่ได้ — เซสชันส่งคำสั่งถูกยึดจากมือถือ (รอยืนยัน OTP ใหม่)",
                        "pid": 4185,
                        "token_exp": int(time.time()) + 54000,
                        "token_expires_hhmm": "09:40",
                        "expires_before_market_close": False,
                    },
                },
            }
        elif brk_mode == "lib_cooldown_403":
            cd_until = time.time() + 195.0
            brokers_payload = {
                "kss": {"slug": "kss", "label": "Krungsri (KSS)", "authenticated": True, "account": "9000001 (Margin)", "port": 9333, "cdp": {"daemon_up": True, "state": "AUTHENTICATED", "pid": 4120, "sbl": {"state": "AUTHENTICATED"}}},
                "lib": {
                    "slug": "lib",
                    "label": "Liberator",
                    "authenticated": False,
                    "account": "8000001 (Cash)",
                    "port": 9334,
                    "cdp": {
                        "daemon_up": False,
                        "state": "DAEMON_DOWN",
                        "pid": None,
                        "waf_cooldown": {
                            "active": True,
                            "remaining_seconds": 195,
                            "cooldown_until": cd_until,
                        },
                    },
                },
            }
            login_prog_payload["lib"] = {
                "broker": "lib",
                "phase": "cooldown_403",
                "step": 2,
                "cooldown_until": cd_until,
                "cooldown_remaining_seconds": 195,
            }
        else:
            brokers_payload = {
                "kss": {"slug": "kss", "label": "Krungsri (KSS)", "authenticated": True, "account": "9000001 (Margin)", "port": 9333, "cdp": {"daemon_up": True, "state": "AUTHENTICATED", "pid": 4120, "sbl": {"state": "AUTHENTICATED"}}},
                "lib": {"slug": "lib", "label": "Liberator", "authenticated": True, "account": "8000001 (Cash)", "port": 9334, "cdp": {"daemon_up": True, "state": "AUTHENTICATED", "pid": 4185, "token_exp": int(time.time()) + 82000, "token_expires_hhmm": "09:40", "expires_before_market_close": False}},
            }
        return {
            "mode": {"is_live": False, "label": "DRY-RUN"},
            "kill_switch": {"is_active": False},
            "brokers": brokers_payload,
            "login_progress": login_prog_payload,
            "otp_relay": {"ready": True, "channel": "miniapp"},
            "line_quota": {"used": 42, "limit": 300, "pct": 14, "exhausted": False, "push_mode": "eod_only"},
            "channels_quota": {
                "active_channel": "primary_failover",
                "channel_order": "primary_first",
                "quota_saver_pct": 85,
                "combined": {"used": 42, "limit": 600, "pct": 7, "exhausted": False, "configured_channels": 2},
                "primary_failover": {"label": "a14s homelab", "used": 42, "limit": 300, "remaining": 258, "pct": 14, "exhausted": False, "configured": True},
                "notify": {"label": "Homelab Alerts", "used": 0, "limit": 300, "remaining": 300, "pct": 0, "exhausted": False, "configured": True},
            },
            "inbox_unread": 2,
            "eod_status": {"enabled": True, "push_time": "17:05", "last_result": {"date": "2026-11-20", "sent": False, "net_equity": 1248500}},
            "account_routing": {
                "short_broker": "kss",
                "short_account": "margin",
                "short_account_no": "9000001",
                "long_broker": "lib",
                "long_account": "cash",
                "long_account_no": "8000001",
                "locked": True,
                "options": {
                    "short": [{"value": "kss:margin", "label": "Krungsri · Credit Balance (Margin)"}],
                    "long": [{"value": "lib:cash", "label": "Liberator · Cash Balance"}],
                },
            },
            "trading_rules": {"short_open_uptick_ticks": 1, "short_uptick_ticks": 0, "auto_minus10_strict": True, "auto_strict_details": []},
        }

    @app.get("/api/v1/miniapp/portfolio")
    async def portfolio():
        port_mode = str(state_cfg.get("portfolio_mode") or "online")
        if port_mode == "session_drop":
            return {
                "dry_run": True,
                "accounts": [
                    {"key": "kss_margin", "broker": "kss", "label": "Krungsri · Margin", "available": True, "stale_cached": True, "session_expired": True, "cached_as_of": "2026-11-25T13:20:00+07:00", "selected_in_routing": True, "account_no": "9000001", "account_type": "CREDIT_BALANCE", "cash_balance": 180000.0, "line_available": 450000.0, "net_equity": 568500.0, "rows": [
                        {"symbol": "DELTA", "position_type": "SHORT", "volume": 1000, "borrow_qty": 1000, "returnable_qty": 0, "cost": 142.0, "last": 137.5, "market_value": 137500.0, "unrealized_pnl": 4500.0, "unrealized_pnl_pct": 3.17, "broker": "kss", "account_type": "MARGIN"},
                    ]},
                    {"key": "lib_cash", "broker": "lib", "label": "Liberator · Cash", "available": True, "stale_cached": False, "session_expired": False, "selected_in_routing": True, "account_no": "8000001", "account_type": "CASH_BALANCE", "cash_balance": 240000.0, "line_available": 200000.0, "net_equity": 680000.0, "rows": [
                        {"symbol": "ADVANC", "position_type": "LONG", "volume": 500, "cost": 278.0, "last": 285.0, "market_value": 142500.0, "unrealized_pnl": 3500.0, "unrealized_pnl_pct": 2.52, "broker": "lib", "account_type": "CASH"},
                    ]},
                ],
                "summary": {
                    "available_count": 2,
                    "partial": False,
                    "aggregate_available": True,
                    "stale_cached": True,
                    "off_hours_cached": False,
                    "session_expired": True,
                    "cached_as_of": "2026-11-25T13:20:00+07:00",
                    "session_expired_brokers": [{"broker": "kss", "key": "kss_margin", "label": "Krungsri · Margin", "cached_as_of": "2026-11-25T13:20:00+07:00", "drop_reason": "Krungsri (KSS) เซสชันหมดอายุหรือถูกล็อกอินซ้ำจากอุปกรณ์อื่น"}],
                    "offline_brokers": [],
                    "total_net_equity": 1248500.0,
                    "total_cash_balance": 420000.0,
                    "total_line_available": 650000.0,
                    "total_unrealized_pnl": 8000.0,
                    "selected_account_labels": ["Krungsri · Margin (9000001)", "Liberator · Cash (8000001)"],
                },
                "sbl": {"source": "CACHE", "lots": [{"symbol": "DELTA", "lot_id": "SBL-01", "remaining_qty": 1000}]},
                "brokers": {
                    "kss": {"available": True, "stale_cached": True, "session_expired": True, "account_no": "9000001", "account_type": "MARGIN", "cash_balance": 180000.0, "line_available": 450000.0, "net_equity": 568500.0, "positions": [{"symbol": "DELTA", "position_type": "SHORT", "volume": 1000, "borrow_qty": 1000, "returnable_qty": 0, "avg_cost": 142.0, "market_price": 137.5, "market_value": 137500.0, "unrealized_pnl": 4500.0, "unrealized_pnl_pct": 3.17, "broker": "kss", "account_type": "MARGIN"}]},
                    "lib": {"available": True, "stale_cached": False, "session_expired": False, "account_no": "8000001", "account_type": "CASH", "cash_balance": 240000.0, "line_available": 200000.0, "net_equity": 680000.0, "positions": [{"symbol": "ADVANC", "position_type": "LONG", "volume": 500, "avg_cost": 278.0, "market_price": 285.0, "market_value": 142500.0, "unrealized_pnl": 3500.0, "unrealized_pnl_pct": 2.52, "broker": "lib", "account_type": "CASH"}]},
                },
            }
        if port_mode == "partial":
            return {
                "dry_run": True,
                "accounts": [
                    {"key": "kss_margin", "broker": "kss", "label": "Krungsri · Margin", "available": False, "selected_in_routing": True, "account_no": "9000001", "account_type": "CREDIT_BALANCE", "state": "SESSION_EXPIRED", "rows": []},
                    {"key": "lib_cash", "broker": "lib", "label": "Liberator · Cash", "available": True, "selected_in_routing": True, "account_no": "8000001", "account_type": "CASH_BALANCE", "cash_balance": 240000.0, "line_available": 200000.0, "net_equity": 680000.0, "rows": [
                        {"symbol": "ADVANC", "position_type": "LONG", "volume": 500, "cost": 278.0, "last": 285.0, "market_value": 142500.0, "unrealized_pnl": 3500.0, "unrealized_pnl_pct": 2.52, "broker": "lib", "account_type": "CASH"},
                    ]},
                    {"key": "bbl_cash", "broker": "bbl", "label": "BBL · Cash Reserve", "available": True, "selected_in_routing": False, "account_no": "BBL-RESERVE", "account_type": "BANK_SAVINGS", "cash_balance": 2153.73, "net_equity": 2153.73, "rows": []},
                ],
                "summary": {
                    "available_count": 1,
                    "partial": True,
                    "aggregate_available": False,
                    "offline_brokers": [{"key": "kss_margin", "broker": "kss", "label": "Krungsri · Margin", "state": "SESSION_EXPIRED"}],
                    "unavailable_reason": "บางโบรกเกอร์ออฟไลน์หรือเซสชันหมดอายุ จึงไม่สามารถคำนวณยอดรวมพอร์ตที่ถูกต้องได้",
                    "total_net_equity": 680000.0,
                    "bbl_cash_reserve": 2153.73,
                    "selected_account_labels": ["Krungsri · Margin (9000001)", "Liberator · Cash (8000001)"],
                },
                "sbl": {"source": "UNAVAILABLE", "lots": []},
                "brokers": {
                    "kss": {"available": False, "state": "SESSION_EXPIRED", "positions": []},
                    "lib": {"available": True, "account_no": "8000001", "account_type": "CASH", "cash_balance": 240000.0, "line_available": 200000.0, "net_equity": 680000.0, "positions": [
                        {"symbol": "ADVANC", "position_type": "LONG", "volume": 500, "avg_cost": 278.0, "market_price": 285.0, "market_value": 142500.0, "unrealized_pnl": 3500.0, "unrealized_pnl_pct": 2.52, "broker": "lib", "account_type": "CASH"},
                    ]},
                },
            }
        return {
            "dry_run": True,
            "summary": {"available_count": 2, "aggregate_available": True, "offline_brokers": [], "total_net_equity": 1248500.0, "total_cash_balance": 420000.0, "total_line_available": 650000.0, "total_unrealized_pnl": 18420.5, "partial": False, "selected_account_labels": ["KSS Margin", "LIB Cash"]},
            "sbl": {"source": "LIVE", "lots": [{"symbol": "DELTA", "lot_id": "SBL-01", "remaining_qty": 1000}]},
            "brokers": {
                "kss": {"available": True, "account_no": "9000001", "account_type": "MARGIN", "cash_balance": 180000.0, "line_available": 450000.0, "net_equity": 568500.0, "positions": [{"symbol": "DELTA", "position_type": "SHORT", "volume": 1000, "borrow_qty": 1000, "returnable_qty": 0, "avg_cost": 142.0, "market_price": 137.5, "market_value": 137500.0, "unrealized_pnl": 4500.0, "unrealized_pnl_pct": 3.17, "broker": "kss", "account_type": "MARGIN"}]},
                "lib": {"available": True, "account_no": "8000001", "account_type": "CASH", "cash_balance": 240000.0, "line_available": 200000.0, "net_equity": 680000.0, "positions": [
                    {"symbol": "ADVANC", "position_type": "LONG", "volume": 500, "avg_cost": 278.0, "market_price": 285.0, "market_value": 142500.0, "unrealized_pnl": 3500.0, "unrealized_pnl_pct": 2.52, "broker": "lib", "account_type": "CASH"},
                    {"symbol": "PTT", "position_type": "LONG", "volume": 4000, "avg_cost": 34.5, "market_price": 33.75, "market_value": 135000.0, "unrealized_pnl": -3000.0, "unrealized_pnl_pct": -2.17, "broker": "lib", "account_type": "CASH"},
                ]},
            },
        }

    @app.get("/api/v1/miniapp/eod/net-equity-history")
    @app.get("/api/v1/miniapp/portfolio/eod-history")
    async def eod_history(limit: int = 0):
        from app.services.net_equity_history import compute_equity_metrics

        eod_mode = str(state_cfg.get("eod_mode") or "long")
        all_entries = _build_mock_eod_entries(eod_mode)
        out_entries = all_entries[-limit:] if limit > 0 and len(all_entries) > limit else all_entries
        return {
            "count": len(out_entries),
            "total_entries": len(all_entries),
            "metrics": compute_equity_metrics(out_entries),
            "entries": out_entries,
            "points": out_entries,
        }

    @app.get("/api/v1/miniapp/orders")
    async def orders():
        ord_mode = str(state_cfg.get("orders_mode") or "online")
        if ord_mode == "session_drop":
            return {
                "counts": {"open": 2, "matched": 1, "total": 3},
                "stale_cached": True,
                "off_hours_cached": False,
                "session_expired": True,
                "cached_as_of": "2026-11-25T13:20:00+07:00",
                "session_expired_brokers": [{"broker": "kss", "label": "Krungsri (KSS)", "cached_as_of": "2026-11-25T13:20:00+07:00", "drop_reason": "Krungsri (KSS) เซสชันหมดอายุหรือถูกล็อกอินซ้ำจากอุปกรณ์อื่น"}],
                "brokers": {
                    "kss": {"broker": "kss", "available": True, "stale_cached": True, "session_expired": True, "cached_as_of": "2026-11-25T13:20:00+07:00"},
                    "lib": {"broker": "lib", "available": True, "stale_cached": False, "session_expired": False},
                },
                "orders": [
                    {"order_no": "11008198", "broker": "lib", "symbol": "ADVANC", "side": "BUY", "price": 284.0, "volume": 500, "matched_volume": 0, "balance": 500, "status": "OPEN", "kind": "open", "cancellable": True, "session_expired": False},
                    {"order_no": "22009114", "broker": "kss", "symbol": "DELTA", "side": "COVER", "price": 137.0, "volume": 1000, "matched_volume": 0, "balance": 1000, "status": "OPEN", "kind": "open", "cancellable": False, "stale_cached": True, "session_expired": True},
                    {"order_no": "22009001", "broker": "kss", "symbol": "TPIPP", "side": "COVER", "price": 1.44, "volume": 48700, "matched_volume": 48700, "balance": 0, "status": "MATCHED", "kind": "matched", "cancellable": False, "stale_cached": True, "session_expired": True},
                ],
            }
        return {
            "counts": {"open": 2, "matched": 1, "total": 3},
            "brokers": {"kss": {"broker": "kss", "available": True}, "lib": {"broker": "lib", "available": True}},
            "orders": [
                {"order_no": "11008198", "broker": "lib", "symbol": "ADVANC", "side": "BUY", "price": 284.0, "volume": 500, "matched_volume": 0, "balance": 500, "status": "OPEN", "kind": "open", "cancellable": True},
                {"order_no": "22009114", "broker": "kss", "symbol": "DELTA", "side": "COVER", "price": 137.0, "volume": 1000, "matched_volume": 0, "balance": 1000, "status": "OPEN", "kind": "open", "cancellable": True},
                {"order_no": "22009001", "broker": "kss", "symbol": "TPIPP", "side": "COVER", "price": 1.44, "volume": 48700, "matched_volume": 48700, "balance": 0, "status": "MATCHED", "kind": "matched", "cancellable": False},
            ],
        }

    @app.get("/api/v1/miniapp/nego/schedule")
    async def nego_schedule():
        return _build_mock_schedule(schedule_mode_ref["mode"])

    @app.get("/api/v1/miniapp/calendar/week")
    async def calendar_week(offset: int = 0):
        from app.services.set_calendar import week_market_calendar

        sched = _build_mock_schedule(schedule_mode_ref["mode"])
        return week_market_calendar(sched["daily_date"], week_offset=offset)

    @app.get("/api/v1/miniapp/trade/hub-summary")
    @app.get("/api/v1/miniapp/trade/hub")
    async def trade_hub():
        trade_mode = str(state_cfg.get("trade_mode") or schedule_mode_ref.get("mode") or "TRADING_DAY").upper()
        if trade_mode == "SUNDAY":
            return {
                "daily_date": "2026-11-22",
                "now_bkk": "11:45:00",
                "market_phase": "WEEKEND",
                "is_holiday": False,
                "holiday_name": None,
                "is_trading_day": False,
                "day_type": "SUNDAY",
                "day_label_th": "วันอาทิตย์ (ตลาดปิด)",
                "day_label_en": "Sunday (Market Closed)",
                "closed_reason": "วันอาทิตย์ · ตลาดปิด",
                "closed_reason_en": "Sunday · Market Closed",
                "next_trading_day": "2026-11-23",
                "next_trading_day_label": "จ. 23 พ.ย.",
                "next_trading_day_label_en": "Mon 23 Nov",
                "today_label_th": "อา. 22 พ.ย.",
                "today_label_en": "Sun 22 Nov",
                "dry_run": True,
                "auto_exit": {
                    "ledger_available": True,
                    "count": 1,
                    "is_today": False,
                    "as_of": "2026-11-20",
                    "items": [{"symbol": "PTT", "action": "SELL", "shares": 4000}],
                    "schedule": {"status": "MARKET_CLOSED", "scheduled_time": "10:14"},
                },
                "suggest_entry": {
                    "ledger_available": True,
                    "is_today": False,
                    "as_of": "2026-11-20",
                    "is_hold_cash": False,
                    "remaining_total": 2,
                    "budget_per_slot_thb": 150000,
                    "budget_mode": "auto",
                    "quota": {"model_long": 2, "model_short": 1, "free_slots": 4, "remaining_unique_tickers": 3, "cap_unique_tickers": 7},
                    "regime": {"regime_10": "Neutral-Bull", "mode": "NORMAL"},
                    "sizing_reference": {"margin_multiplier": 1.0, "house_money_multiplier": 1.05},
                    "candidate_sides": {"ADVANC": "LONG", "DELTA": "SHORT"},
                },
                "account_power": {
                    "as_of": "2026-11-20T17:05:00+07:00",
                    "short": {"available": True, "label": "KSS Margin", "excess_equity": 450000.0, "line_available": 650000.0, "max_lots": 3, "safe_max_lots": 2},
                    "long": {"available": True, "label": "LIB Cash", "buying_power": 240000.0, "cash_balance": 240000.0, "line_available": 240000.0, "max_lots": 1},
                },
            }
        return {
            "daily_date": "2026-11-23",
            "now_bkk": "10:15:00",
            "market_phase": "MARKET_OPEN_AM",
            "is_holiday": False,
            "holiday_name": None,
            "is_trading_day": True,
            "day_type": "TRADING_DAY",
            "day_label_th": "วันทำการตลาด SET",
            "day_label_en": "SET Trading Day",
            "closed_reason": None,
            "closed_reason_en": None,
            "next_trading_day": "2026-11-24",
            "next_trading_day_label": "อ. 24 พ.ย.",
            "next_trading_day_label_en": "Tue 24 Nov",
            "today_label_th": "จ. 23 พ.ย.",
            "today_label_en": "Mon 23 Nov",
            "dry_run": True,
            "auto_exit": {
                "ledger_available": True,
                "count": 1,
                "is_today": True,
                "as_of": "2026-11-23",
                "items": [{"symbol": "PTT", "action": "SELL", "shares": 4000}],
                "schedule": {"status": "PENDING", "scheduled_time": "10:14"},
            },
            "suggest_entry": {
                "ledger_available": True,
                "is_today": True,
                "as_of": "2026-11-23",
                "is_hold_cash": False,
                "remaining_total": 2,
                "budget_per_slot_thb": 150000,
                "budget_mode": "auto",
                "quota": {"model_long": 2, "model_short": 1, "free_slots": 4, "remaining_unique_tickers": 3, "cap_unique_tickers": 7},
                "regime": {"regime_10": "Neutral-Bull", "mode": "NORMAL"},
                "sizing_reference": {"margin_multiplier": 1.0, "house_money_multiplier": 1.05},
                "candidate_sides": {"ADVANC": "LONG", "DELTA": "SHORT"},
            },
            "account_power": {
                "as_of": "2026-11-23T10:05:00+07:00",
                "short": {"available": True, "label": "KSS Margin", "excess_equity": 450000.0, "line_available": 650000.0, "max_lots": 3, "safe_max_lots": 2},
                "long": {"available": True, "label": "LIB Cash", "buying_power": 240000.0, "cash_balance": 240000.0, "line_available": 240000.0, "max_lots": 1},
            },
        }

    @app.get("/api/v1/miniapp/funds/status")
    async def funds_status(refresh: bool = False):
        return {
            "ok": True,
            "dry_run_mode": True,
            "routing_locked": True,
            "accounts": {
                "lib": {
                    "broker": "lib",
                    "account": "cash",
                    "side_role": "LONG",
                    "label": "Liberator · Cash Balance",
                    "account_no_masked": "8000001",
                    "session_status": "OK",
                    "form_probed": True,
                    "deposit": {
                        "mode": "dynamic_qr",
                        "supported": True,
                        "min_thb": 1,
                        "max_thb": 2000000,
                        "cutoff_note": "เข้าพอร์ตใน ~15 นาที · 08:30–12:30 / 13:30–16:45 น. · สูงสุด 2,000,000 บาท/วัน",
                    },
                    "withdraw": {
                        "mode": "bank_transfer",
                        "supported": True,
                        "withdrawable_thb": 133956.99,
                        "balance_as_of": "2026-12-02T10:15:00+07:00",
                        "min_thb": 3000,
                        "allow_withdraw_all": True,
                        "bank_accounts": [
                            {"id": "bbl-4473", "label": "Bangkok Bank (BBL) · xxx-x-x447-3"},
                        ],
                        "effective_date": "04 Dec 2026",
                        "pin_required": False,
                        "cutoff_note": "ก่อน 12:00 ได้ T+1 · หลัง 12:00 ได้ T+2",
                    },
                    "business_hours_note": "จ.-ศ. 08:30–16:45 น.",
                    "error_code": None,
                    "error": None,
                    "as_of": "2026-12-02T10:15:00+07:00",
                },
                "kss": {
                    "broker": "kss",
                    "account": "margin",
                    "side_role": "SHORT",
                    "label": "Krungsri · Credit Balance",
                    "account_no_masked": "9000001",
                    "session_status": "OK",
                    "form_probed": True,
                    "deposit": {
                        "mode": "static_qr",
                        "supported": True,
                        "cutoff_note": "โอนก่อน 17:00 น. เข้าภายในวัน · ชื่อผู้ฝากต้องตรงกับบัญชีที่ลงทะเบียนกับ KSS",
                    },
                    "withdraw": {
                        "mode": "ats",
                        "supported": True,
                        "withdrawable_ee_thb": 412500.0,
                        "cash_balance_thb": 180000.0,
                        "balance_as_of": "02/12/2026",
                        "bank_display": "Krungsri (BAY) · xxx-x-x123-4",
                        "tran_dates": ["03/12/2026", "04/12/2026"],
                        "amt_modes": ["AMT", "ALL", "EE"],
                        "pin_required": True,
                        "cutoff_note": "โอนเข้าบัญชี ATS ที่ผูกไว้กับ KSS",
                    },
                    "error_code": None,
                    "error": None,
                    "as_of": "2026-12-02T10:15:00+07:00",
                },
            },
        }

    @app.post("/api/v1/miniapp/funds/deposit-qr")
    async def funds_deposit_qr(request: Request):
        body = await request.json()
        broker = str(body.get("broker") or "lib").lower()
        if broker == "kss":
            return {
                "ok": True,
                "broker": "kss",
                "account": "margin",
                "mode": "static_qr",
                "account_label": "KSS Credit Balance",
                "account_no_masked": "9000001",
                "ref1": "9000001",
                "ref2": "1101xxxxxxxx86",
                "qr_image_data_uri": _build_mock_qr_png_data_uri(accent_rgb=(146, 64, 14), seed=7),
                "as_of": "2026-12-02T10:15:00+07:00",
            }
        amount = float(body.get("amount") or 50000)
        return {
            "ok": True,
            "broker": "lib",
            "account": "cash",
            "mode": "dynamic_qr",
            "amount_thb": amount,
            "account_label": "Liberator · Cash Balance",
            "account_no_masked": "8000001",
            "qr_image_data_uri": _build_mock_qr_png_data_uri(accent_rgb=(27, 67, 50), seed=3),
            "as_of": "2026-12-02T10:15:00+07:00",
        }

    @app.post("/api/v1/miniapp/funds/withdraw/preview")
    async def funds_withdraw_preview(request: Request):
        body = await request.json()
        broker = str(body.get("broker") or "kss").lower()
        amt_mode = str(body.get("amt_mode") or "AMT").upper()
        amount = body.get("amount")
        if broker == "kss":
            resolved = 412500.0 if amt_mode == "EE" else 180000.0 if amt_mode == "ALL" else float(amount or 30000)
            return {
                "ok": True,
                "dry_run": True,
                "broker": "kss",
                "account": "margin",
                "account_label": "Krungsri · Credit Balance (9000001)",
                "amt_mode": amt_mode,
                "amount_thb": resolved,
                "bank_display": "Krungsri (BAY) · xxx-x-x123-4",
                "effective_date": body.get("tran_date") or "03/12/2026",
                "above_cash_balance": resolved > 180000.0,
                "margin_interest_warning": resolved > 180000.0,
                "pin_required": True,
            }
        wd_all = bool(body.get("withdraw_all"))
        resolved = 133956.99 if wd_all else float(amount or 20000)
        return {
            "ok": True,
            "dry_run": True,
            "broker": "lib",
            "account": "cash",
            "account_label": "Liberator · Cash Balance (8000001)",
            "amt_mode": "ALL" if wd_all else "AMT",
            "withdraw_all": wd_all,
            "amount_thb": resolved,
            "bank_display": "Bangkok Bank (BBL) · xxx-x-x447-3",
            "effective_date": "04 Dec 2026",
            "pin_required": False,
        }

    @app.post("/api/v1/miniapp/funds/withdraw/execute")
    async def funds_withdraw_execute(request: Request):
        body = await request.json()
        if not body.get("confirm") or not str(body.get("idempotency_key") or "").strip():
            return JSONResponse({"ok": False, "code": "CONFIRM_REQUIRED", "message": "Confirmation required"}, status_code=400)
        return {
            "ok": True,
            "dry_run": True,
            "status": "DRY_RUN",
            "reference_id": "DRY-WD-20261202-01",
            "idempotent_replay": False,
            "message": "Simulated withdrawal in DRY_RUN mode",
        }

    @app.get("/api/v1/miniapp/inbox")
    async def inbox():
        return {
            "unread": 2,
            "items": [
                {"id": "n1", "category": "trade", "severity": "success", "title": "จับคู่คำสั่ง COVER TPIPP", "body": "48,700 หุ้น @ ฿1.44 (KSS Margin)", "ts": "2026-11-20T15:42:00+07:00", "read": False, "line_pushed": True, "action_tab": "orders"},
                {"id": "n2", "category": "eod", "severity": "info", "title": "สรุปปิดตลาดประจำวัน", "body": "มูลค่าสุทธิ ฿1,248,500 · จับคู่ 1 รายการ", "ts": "2026-11-20T17:05:00+07:00", "read": False, "line_pushed": False, "action_tab": "portfolio"},
            ],
        }

    @app.get("/api/v1/miniapp/notifications/settings")
    async def notify_settings():
        return {"settings": {"master_enabled": True, "quota_saver_pct": 85, "channel_order": "primary_first"}, "catalog": [{"key": "order_matched", "label": "คำสั่งซื้อขายจับคู่สำเร็จ", "priority": "P0", "group": "trade", "enabled": True}, {"key": "morning_plan", "label": "แผนเทรดเช้า 07:00", "priority": "P1", "group": "schedule", "enabled": True}]}

    @app.get("/api/v1/miniapp/events")
    async def sse_stub():
        return JSONResponse({"ok": True})

    # Console populated API stubs (zero HTTP 404s)
    @app.get("/health")
    @app.get("/api/v1/system/status")
    @app.get("/api/v1/brokers/status")
    @app.get("/api/v1/kill-switch/status")
    @app.get("/api/v1/agentic/kill-switch/status")
    async def console_stubs():
        return {"status": "ok", "is_active": False, "brokers": {}}

    @app.get("/api/v1/session/health")
    async def console_session_health():
        return {
            "status": "READY",
            "mode": "DRY-RUN",
            "brokers": {
                "krungsri": {"state": "AUTHENTICATED", "logged_in": True, "account": "9000001 (Margin)", "cdp_port": 9333},
                "liberator": {"state": "AUTHENTICATED", "logged_in": True, "account": "8000001 (Cash)", "cdp_port": 9334},
            },
            "otp_relay": {"ready": True, "channel": "miniapp"},
        }

    @app.get("/api/v1/orders/hitl/pending")
    async def console_hitl_pending():
        return {"pending": []}

    @app.get("/api/v1/orders")
    async def console_orders():
        return {"orders": []}

    @app.get("/api/v1/simulation/live/probe/krungsri-sbl/cached")
    async def console_sbl_cached():
        return {"available": True, "count": 198, "updated_at": "2026-11-21T07:05:00+07:00"}

    @app.get("/api/v1/admin/feature-matrix")
    async def console_feature_matrix():
        return {
            "brokers": [
                {"key": "krungsri", "name": "Krungsri TradeMan", "in_use": True},
                {"key": "liberator", "name": "Liberator", "in_use": True},
                {"key": "settrade", "name": "Settrade Open API", "in_use": False},
            ],
            "status_meta": {
                "ready": {"icon": "✓", "label": "Ready", "color": "#166534"},
                "standby": {"icon": "○", "label": "Standby", "color": "#57534E"},
                "na": {"icon": "—", "label": "N/A", "color": "#635E59"},
            },
            "pillars": [
                {"pillar": "P1", "name": "Portfolio & SBL Sync", "notes": "Live CDP balances, holdings & borrow pool", "cells": {"krungsri": "ready", "liberator": "ready", "settrade": "standby"}},
                {"pillar": "P2", "name": "Order Entry & Auto-Exit", "notes": "Runbook exits & guard validation", "cells": {"krungsri": "ready", "liberator": "ready", "settrade": "standby"}},
                {"pillar": "P3", "name": "Auto-Nego Scheduler", "notes": "Lure / Match price amendments & SBL return", "cells": {"krungsri": "ready", "liberator": "ready", "settrade": "na"}},
            ],
        }

    @app.get("/api/v1/admin/components")
    async def console_components():
        return {
            "trading_mode": "DRY-RUN",
            "trading_mode_note": "Simulated order execution enabled",
            "groups": [
                {"key": "core", "label": "Core Gateway"},
                {"key": "automation", "label": "Automation"},
            ],
            "components": [
                {"key": "gateway", "label": "Homelab Gateway", "env_key": "GATEWAY_ENABLED", "description": "FastAPI core gateway & LINE MiniApp host", "group": "core", "enabled": True, "restart_required": False},
                {"key": "nego_scheduler", "label": "Auto-Nego Scheduler", "env_key": "NEGO_SCHEDULER_ENABLED", "description": "Intraday Lure/Match amendment & post-close SBL return", "group": "automation", "enabled": True, "restart_required": False},
                {"key": "eod_summary", "label": "EOD Net Equity Tracker", "env_key": "EOD_SUMMARY_ENABLED", "description": "Daily 17:05 net equity snapshot & CSV ledger", "group": "automation", "enabled": True, "restart_required": False},
            ],
        }

    # Runbook Console & Daily Mobile API stubs (zero HTTP 404s)
    @app.get("/api/status")
    async def rb_api_status():
        return {
            "ok": True,
            "running": False,
            "job": None,
            "last_daily": {"date": "2026-11-20", "status": "OK", "finished_at": "2026-11-20 07:03:18"},
            "last_weekly": {"date": "2026-11-21", "status": "OK", "finished_at": "2026-11-21 09:01:12"},
            "readiness": {"score": 5, "total": 5, "ok": True, "label": "พร้อมรันครบ 5/5"},
            "sbl": {"rows": 122, "updated": "2026-11-20 07:01"},
        }

    @app.get("/api/state")
    async def rb_api_state():
        return {
            "ok": True,
            "host_env": "homelab",
            "hostname": "home-lab",
            "data_root": "/srv/antigravity/shadow",
            "config_path": "snapshot_console_config.json",
            "config": {
                "active_profile": "Default_2026H2",
                "active_model_track": "T11_V4_Macro",
                "active_compass_snapshot": "snapshot_2026H1",
                "active_overtrading_snapshot": "snapshot_2026H1",
                "active_market_holiday": "v2026.1",
                "active_universe_snapshot": "2026H2",
                "profiles": {
                    "Default_2026H2": {
                        "active_compass_snapshot": "snapshot_2026H1",
                        "active_overtrading_snapshot": "snapshot_2026H1",
                        "active_market_holiday": "v2026.1",
                        "active_universe_snapshot": "2026H2",
                    }
                },
            },
            "last_daily_run": {"target_date": "2026-11-20", "failed": False, "seconds": 38.4, "phase": "morning", "mode": "live"},
            "last_weekly_run": {"week_start": "2026-11-16", "week_end": "2026-11-21", "failed": False, "seconds": 42.3, "scanned_signals": 14, "appended_positions": 0, "already_merged": True},
            "sbl": {
                "exists": True,
                "age_hours": 12,
                "source": "KSS CDP",
                "generated_at": "2026-11-21T07:05:00+07:00",
                "date_label": "2026-11-21",
                "summary": {"total": 122, "safe": 90, "caution": 20, "depleted": 12, "corporate_actions": 3},
            },
            "compass": {"snapshots": [{"tag": "snapshot_2026H1", "cutoff": "2026-06-30"}]},
            "overtrading": {"snapshots": [{"tag": "snapshot_2026H1", "cutoff": "2026-06-30"}]},
            "holidays": {"registry": {"versions": {"v2026.1": {"year": 2026, "count": 16}}}},
            "universe": {"columns": [{"column": "2026H2", "count": 198}]},
            "readiness": {"score": 5, "total": 5, "ok": True, "items": [
                {"id": "ohlcv", "label": "OHLCV & Universe", "ok": True},
                {"id": "compass", "label": "Decision Compass", "ok": True},
                {"id": "sentiment", "label": "BLS Fear & Greed", "ok": True},
                {"id": "sbl", "label": "KSS SBL Pool", "ok": True},
                {"id": "ledger", "label": "Positions Ledger", "ok": True},
            ]},
            "lifecycle": {},
            "artifacts": [],
            "automation_timers": [],
            "cron_failures": [],
        }

    @app.get("/api/logs")
    async def rb_api_logs():
        return {"ok": True, "lines": ["[09:00:08] Weekly pipeline completed (42.3s)", "[09:00:50] Snapshot readiness: 5/5 OK"]}

    @app.get("/api/reports")
    async def rb_api_reports():
        return {"ok": True, "reports": [{"name": "daily_master_report_2026-11-20.html", "date": "2026-11-20", "size_kb": 257}]}

    if runbook_dir and runbook_dir.is_dir():
        @app.get("/rb/{subpath:path}")
        async def serve_rb(subpath: str):
            target = (runbook_dir / subpath).resolve()
            if not target.is_file():
                # Fallback to /srv/antigravity/site/assets for chart images
                alt = Path("/srv/antigravity/site") / subpath
                if alt.is_file():
                    from fastapi.responses import FileResponse
                    return FileResponse(alt)
                return JSONResponse({"error": "not found"}, status_code=404)
            from fastapi.responses import FileResponse
            return FileResponse(target)

        @app.get("/assets/{subpath:path}")
        async def serve_assets(subpath: str):
            alt = Path("/srv/antigravity/site/assets") / subpath
            if alt.is_file():
                from fastapi.responses import FileResponse
                return FileResponse(alt)
            return JSONResponse({"error": "not found"}, status_code=404)

    return app


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def run_audit(out_dir: Path, runbook_dir: Optional[Path]) -> Dict[str, Any]:
    from playwright.async_api import async_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    schedule_mode = {"mode": "SATURDAY"}
    audit_state: Dict[str, Any] = {"eod_mode": "long", "trade_mode": "TRADING_DAY"}
    app = _create_audit_app(schedule_mode, runbook_dir, audit_state=audit_state)
    port = _pick_free_port()

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(40):
        if server.started:
            break
        time.sleep(0.1)

    base = f"http://127.0.0.1:{port}"
    report: Dict[str, Any] = {"captures": {}}

    launch_kwargs: Dict[str, Any] = {"headless": True}
    if os.path.exists("/usr/bin/google-chrome"):
        launch_kwargs["executable_path"] = "/usr/bin/google-chrome"

    async with async_playwright() as p:
        browser = await p.chromium.launch(**launch_kwargs)

        # 1. LINE OA Rich Menu (2500x1686 — 2 Tabs: Main & More)
        ctx_rm = await browser.new_context(viewport={"width": RICH_MENU_WIDTH, "height": RICH_MENU_HEIGHT}, device_scale_factor=1.0)
        page_rm = await ctx_rm.new_page()
        await page_rm.set_content(get_rich_menu_html(tab="main"), wait_until="networkidle")
        rm1_path = out_dir / "01a_rich_menu_tab1_2500x1686.png"
        await page_rm.screenshot(path=str(rm1_path), clip={"x": 0, "y": 0, "width": RICH_MENU_WIDTH, "height": RICH_MENU_HEIGHT})
        report["captures"]["rich_menu_tab1"] = {"file": str(rm1_path), **(await page_rm.evaluate(AUDIT_JS))}

        await page_rm.set_content(get_rich_menu_html(tab="more"), wait_until="networkidle")
        rm2_path = out_dir / "01b_rich_menu_tab2_2500x1686.png"
        await page_rm.screenshot(path=str(rm2_path), clip={"x": 0, "y": 0, "width": RICH_MENU_WIDTH, "height": RICH_MENU_HEIGHT})
        report["captures"]["rich_menu_tab2"] = {"file": str(rm2_path), **(await page_rm.evaluate(AUDIT_JS))}
        await ctx_rm.close()

        # 2. MiniApp Mobile (390x844) with mocked LIFF
        ctx_m = await browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
        await ctx_m.route("**/static.line-scdn.net/**", lambda route: route.fulfill(status=200, content_type="application/javascript", body="window.liff = { init: async () => {}, isLoggedIn: () => true, getIDToken: () => 'audit-token', getProfile: async () => ({ userId: 'U_AUDIT', displayName: 'Audit' }) };"))
        page_m = await ctx_m.new_page()

        async def snap_miniapp(name: str, full_page: bool = False):
            await page_m.wait_for_timeout(350)
            fp = out_dir / f"{name}.png"
            await page_m.screenshot(path=str(fp), full_page=full_page)
            report["captures"][name] = {"file": str(fp), **(await page_m.evaluate(AUDIT_JS))}

        await page_m.goto(f"{base}/miniapp/?tab=portfolio", wait_until="networkidle")
        await snap_miniapp("02_miniapp_portfolio_th", full_page=True)
        await page_m.click("#port-toggle-details-btn")
        await snap_miniapp("02b_miniapp_portfolio_details_th", full_page=True)
        await page_m.click("#port-toggle-details-btn")

        # Switch to EN on Portfolio
        await page_m.click("#top-lang-btn")
        await snap_miniapp("03_miniapp_portfolio_en", full_page=True)

        # Switch back to TH and click ALL range + also capture Short-span (<30d) guard
        await page_m.click("#top-lang-btn")
        await page_m.click('[data-chart-range="ALL"]')
        await snap_miniapp("03b_miniapp_portfolio_all_th", full_page=True)

        audit_state["eod_mode"] = "short"
        await page_m.click("#port-sync-btn")
        await snap_miniapp("03c_miniapp_portfolio_short_th", full_page=True)
        audit_state["eod_mode"] = "long"

        # Portfolio partial-offline "Information Unavailable" state (TH + EN)
        audit_state["portfolio_mode"] = "partial"
        audit_state["brokers_mode"] = "expired"
        await page_m.click("#port-sync-btn")
        await snap_miniapp("03d_miniapp_portfolio_unavailable_th", full_page=True)
        await page_m.click("#top-lang-btn")
        await snap_miniapp("03e_miniapp_portfolio_unavailable_en", full_page=True)
        await page_m.click("#top-lang-btn")
        audit_state["portfolio_mode"] = "online"
        audit_state["brokers_mode"] = "online"
        await page_m.click("#port-sync-btn")

        # Portfolio intraday session-drop [CACHED] + Smart Reconnect banner (TH + EN)
        audit_state["portfolio_mode"] = "session_drop"
        audit_state["brokers_mode"] = "expired"
        await page_m.click("#port-sync-btn")
        await page_m.click("#port-toggle-details-btn")
        await snap_miniapp("03f_miniapp_portfolio_session_drop_th", full_page=True)
        await page_m.click("#top-lang-btn")
        await snap_miniapp("03g_miniapp_portfolio_session_drop_en", full_page=True)
        await page_m.click("#top-lang-btn")
        await page_m.click("#port-toggle-details-btn")
        audit_state["portfolio_mode"] = "online"
        audit_state["brokers_mode"] = "online"
        await page_m.click("#port-sync-btn")

        # Orders tab (TH + intraday session-drop [CACHED] TH & EN)
        await page_m.click('.tab-btn[data-tab="orders"]')
        await snap_miniapp("04_miniapp_orders_th", full_page=True)
        audit_state["orders_mode"] = "session_drop"
        audit_state["brokers_mode"] = "expired"
        await page_m.click("#orders-sync-btn")
        await snap_miniapp("04b_miniapp_orders_session_drop_th", full_page=True)
        await page_m.click("#top-lang-btn")
        await snap_miniapp("04c_miniapp_orders_session_drop_en", full_page=True)
        await page_m.click("#top-lang-btn")
        audit_state["orders_mode"] = "online"
        audit_state["brokers_mode"] = "online"
        await page_m.click("#orders-sync-btn")

        # Schedule tab — Saturday (TH)
        schedule_mode["mode"] = "SATURDAY"
        await page_m.click('.tab-btn[data-tab="nego"]')
        await snap_miniapp("05_miniapp_schedule_saturday_th", full_page=True)

        # Schedule tab — Saturday (EN)
        await page_m.click("#top-lang-btn")
        await snap_miniapp("06_miniapp_schedule_saturday_en", full_page=True)
        await page_m.click("#top-lang-btn")

        # Schedule tab — Trading Day (TH)
        schedule_mode["mode"] = "TRADING_DAY"
        await page_m.click("#nego-reload-btn")
        await snap_miniapp("07_miniapp_schedule_trading_th", full_page=True)

        # Schedule tab — SET Holiday (TH) & tap holiday cell + off-week Next button ("สัปดาห์นี้")
        schedule_mode["mode"] = "MARKET_HOLIDAY"
        await page_m.click("#nego-reload-btn")
        await page_m.wait_for_timeout(200)
        hol_btn = page_m.locator('#sched-week-calendar-card .week-cal-cell.is-holiday').first
        if await hol_btn.count() > 0:
            await hol_btn.click()
        await snap_miniapp("08_miniapp_schedule_holiday_th", full_page=True)
        await page_m.click("#sched-cal-next")
        await snap_miniapp("08b_miniapp_schedule_nextweek_th", full_page=True)

        # Trade tab — Sunday Closed Day (TH + expanded drawer + EN)
        audit_state["trade_mode"] = "SUNDAY"
        await page_m.click('.tab-btn[data-tab="trade"]')
        await snap_miniapp("09a_miniapp_trade_sunday_th", full_page=True)
        await page_m.click("#tr-closed-ref-toggle")
        await snap_miniapp("09b_miniapp_trade_sunday_ref_open_th", full_page=True)
        await page_m.click("#top-lang-btn")
        await snap_miniapp("09c_miniapp_trade_sunday_en", full_page=True)
        await page_m.click("#top-lang-btn")

        # Trade tab — Trading Day (TH + EN)
        audit_state["trade_mode"] = "TRADING_DAY"
        await page_m.click('.tab-btn[data-tab="portfolio"]')
        await page_m.wait_for_timeout(200)
        await page_m.click('.tab-btn[data-tab="trade"]')
        await snap_miniapp("09_miniapp_trade_th", full_page=True)
        await page_m.click("#top-lang-btn")
        await snap_miniapp("09d_miniapp_trade_en", full_page=True)
        await page_m.click("#top-lang-btn")

        # Trade tab — Layout A Deposit & Withdraw (Funds subtab, TH + EN)
        await page_m.click('[data-funds-jump="lib:deposit"]')
        await page_m.wait_for_selector("#funds-lib-qr-btn", timeout=5000)
        await page_m.click("#funds-lib-qr-btn")
        await page_m.wait_for_selector("#funds-lib-qr-img", timeout=5000)
        await snap_miniapp("miniapp_trade_funds_lib_th", full_page=True)

        await page_m.click('[data-funds-broker="kss"]')
        await page_m.wait_for_selector("#funds-kss-qr-img", timeout=5000)
        await snap_miniapp("miniapp_trade_funds_kss_qr_th", full_page=True)

        await page_m.click('[data-funds-op="withdraw"]')
        await page_m.wait_for_selector("#funds-kss-date", timeout=5000)
        await snap_miniapp("miniapp_trade_funds_kss_wd_th", full_page=True)

        await page_m.click("#top-lang-btn")
        await snap_miniapp("miniapp_trade_funds_en", full_page=True)
        await page_m.click("#top-lang-btn")

        # Brokers tab (TH + EN expanded System & Trading Rules panel)
        await page_m.click('.tab-btn[data-tab="brokers"]')
        await snap_miniapp("10_miniapp_brokers_th", full_page=True)
        await page_m.click("#brokers-sys-adv-toggle")
        await snap_miniapp("10b_miniapp_brokers_sys_open_th", full_page=True)
        await page_m.click("#top-lang-btn")
        await snap_miniapp("10c_miniapp_brokers_sys_open_en", full_page=True)
        await page_m.click("#top-lang-btn")

        # Brokers tab — SESSION_EXPIRED amber state (TH + EN)
        audit_state["brokers_mode"] = "expired"
        await page_m.goto(f"{base}/miniapp/?tab=brokers", wait_until="networkidle")
        await snap_miniapp("10d_miniapp_brokers_expired_th", full_page=True)
        await page_m.click("#top-lang-btn")
        await snap_miniapp("10e_miniapp_brokers_expired_en", full_page=True)
        await page_m.click("#top-lang-btn")

        # Brokers tab — Liberator expiring before 17:15 close (TH + EN)
        audit_state["brokers_mode"] = "lib_expiring"
        await page_m.goto(f"{base}/miniapp/?tab=brokers", wait_until="networkidle")
        await snap_miniapp("10f_miniapp_brokers_lib_expiring_th", full_page=True)
        await page_m.click("#top-lang-btn")
        await snap_miniapp("10g_miniapp_brokers_lib_expiring_en", full_page=True)
        await page_m.click("#top-lang-btn")

        # Brokers tab — Liberator HTTP 403 Quiet Cooldown countdown (TH + EN)
        audit_state["brokers_mode"] = "lib_cooldown_403"
        await page_m.goto(f"{base}/miniapp/?tab=brokers", wait_until="networkidle")
        await snap_miniapp("10h_miniapp_brokers_lib_cooldown403_th", full_page=True)
        await page_m.click("#top-lang-btn")
        await snap_miniapp("10i_miniapp_brokers_lib_cooldown403_en", full_page=True)
        await page_m.click("#top-lang-btn")

        # Brokers tab — Liberator Split-Brain (Read-Alive / Write-Revoked) + Reclaim OTP CTA (TH + EN)
        audit_state["brokers_mode"] = "lib_split_brain"
        await page_m.goto(f"{base}/miniapp/?tab=brokers", wait_until="networkidle")
        await snap_miniapp("10j_miniapp_brokers_lib_split_brain_th", full_page=True)
        await page_m.click("#top-lang-btn")
        await snap_miniapp("10k_miniapp_brokers_lib_split_brain_en", full_page=True)
        await page_m.click("#top-lang-btn")

        # Brokers tab — Online with Liberator Advanced panel open (Check Authority + Force Fresh OTP)
        audit_state["brokers_mode"] = "online"
        await page_m.goto(f"{base}/miniapp/?tab=brokers", wait_until="networkidle")
        await page_m.click("[data-broker-adv='lib']")
        await snap_miniapp("10l_miniapp_brokers_lib_adv_open_th", full_page=True)

        # Inbox Drawer (TH)
        await page_m.click("#top-inbox-btn")
        await snap_miniapp("11_miniapp_inbox_th", full_page=False)
        await ctx_m.close()

        # 3. Homelab /console (1440x900)
        ctx_d = await browser.new_context(viewport={"width": 1440, "height": 900})
        page_d = await ctx_d.new_page()
        await page_d.goto(f"{base}/console", wait_until="domcontentloaded")
        await page_d.wait_for_timeout(500)
        fp_c = out_dir / "12_homelab_console_desktop.png"
        await page_d.screenshot(path=str(fp_c), full_page=False)
        report["captures"]["homelab_console"] = {"file": str(fp_c), **(await page_d.evaluate(AUDIT_JS))}

        # 4. Trading Runbook pages (if provided)
        if runbook_dir and runbook_dir.is_dir():
            rb_targets = [
                ("13_runbook_daily_mobile", "daily.html", 390, 844, True),
                ("14_runbook_index_desktop", "index.html", 1440, 900, False),
                ("15_runbook_sbl_desktop", "sbl.html", 1280, 800, False),
                ("16_runbook_weekly_desktop", "weekly/index.html", 1280, 800, False),
                ("17_runbook_dashboard_desktop", "latest_dashboard.html", 1440, 900, False),
                ("18_runbook_dashboard_mobile", "latest_dashboard.html", 390, 844, False),
            ]
            for label, rel, w, h, mobile in rb_targets:
                if not (runbook_dir / rel).is_file():
                    continue
                c_rb = await browser.new_context(viewport={"width": w, "height": h}, has_touch=mobile, is_mobile=mobile)
                p_rb = await c_rb.new_page()
                await p_rb.goto(f"{base}/rb/{rel}", wait_until="domcontentloaded")
                await p_rb.wait_for_timeout(450)
                fp = out_dir / f"{label}.png"
                await p_rb.screenshot(path=str(fp), full_page=False)
                report["captures"][label] = {"file": str(fp), **(await p_rb.evaluate(AUDIT_JS))}
                await c_rb.close()

        await ctx_d.close()
        await browser.close()

    server.should_exit = True
    rep_path = out_dir / "audit_report.json"
    rep_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"✅ Captured {len(report['captures'])} views -> {rep_path}")
    for k, v in report["captures"].items():
        print(
            f"  {k:32s} overflow={v['overflow_px']}px  contrast_issues={v['contrast_issue_count']}  small_btns={len(v['small_touch_targets'])}  bg={v['body_bg']}"
        )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture rendered UX/UI audit screenshots & WCAG metrics")
    parser.add_argument("--out", required=True, help="Output directory for PNG screenshots & audit_report.json")
    parser.add_argument("--runbook-dir", default="", help="Directory containing Runbook HTML pages to capture")
    args = parser.parse_args()
    rb_dir = Path(args.runbook_dir).resolve() if args.runbook_dir else None
    asyncio.run(run_audit(Path(args.out).resolve(), rb_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
