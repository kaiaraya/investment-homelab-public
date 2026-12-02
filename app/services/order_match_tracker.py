"""Piggyback-Only Order Match & Rejection Tracker (Zero Background Loops / Zero CDP Calls).

Observes order snapshots already fetched by normal user actions or scheduled
Homelab workflows (`fetch_orders_overview`), detects newly matched/filled or
rejected orders, and dispatches batched 1:1 LINE alerts via `notification_dispatcher`.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, time
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.services.line_cli import cards
from app.services.notification_dispatcher import notification_dispatcher

logger = logging.getLogger(__name__)
_BKK = ZoneInfo("Asia/Bangkok")
_SEED_CUTOFF_TIME = time(10, 2)


def _order_key(order: Dict[str, Any]) -> str:
    broker = str(order.get("broker") or "").strip().lower() or "unknown"
    order_no = str(order.get("order_no") or order.get("broker_order_no") or "").strip()
    if order_no:
        return f"{broker}:{order_no}"
    sym = str(order.get("symbol") or "").strip().upper()
    side = str(order.get("side") or "").strip().upper()
    tm = str(order.get("time") or order.get("order_time") or "").strip()
    return f"{broker}:{sym}:{side}:{tm}"


def _is_matched(order: Dict[str, Any]) -> bool:
    kind = str(order.get("kind") or "").strip().lower()
    if kind == "matched":
        return True
    st = str(order.get("status") or "").strip().upper()
    if st in {"M", "MATCHED", "FULLY MATCHED", "ALL MATCHED", "FILLED"}:
        return True
    return "MATCH" in st and "UNMATCH" not in st and "PARTIAL" not in st


def _is_rejected(order: Dict[str, Any]) -> bool:
    kind = str(order.get("kind") or "").strip().lower()
    if kind == "rejected":
        return True
    st = str(order.get("status") or "").strip().upper()
    return "REJECT" in st


class OrderMatchTracker:
    """Stateless-friendly Piggyback diff tracker persisted atomically on disk."""

    def __init__(self, *, clock_fn=None) -> None:
        self._lock = asyncio.Lock()
        self._clock_fn = clock_fn

    def _now(self) -> datetime:
        if self._clock_fn is not None:
            dt = self._clock_fn()
            return dt.astimezone(_BKK) if dt.tzinfo else dt.replace(tzinfo=_BKK)
        return datetime.now(_BKK)

    @staticmethod
    def _state_path() -> Path:
        raw = getattr(settings, "ORDER_MATCH_TRACKER_STATE_PATH", "data/order_match_tracker_state.json")
        return Path(raw or "data/order_match_tracker_state.json")

    @staticmethod
    def _empty_state(today_str: str) -> Dict[str, Any]:
        return {
            "daily_date": today_str,
            "seeded": False,
            "seen_matched": {},
            "seen_rejected": [],
        }

    def _load_state_sync(self, today_str: str) -> Dict[str, Any]:
        path = self._state_path()
        if not path.exists():
            return self._empty_state(today_str)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("daily_date") != today_str:
                return self._empty_state(today_str)
            seen_m = raw.get("seen_matched")
            seen_r = raw.get("seen_rejected")
            return {
                "daily_date": today_str,
                "seeded": bool(raw.get("seeded", False)),
                "seen_matched": {str(k): int(v) for k, v in seen_m.items()} if isinstance(seen_m, dict) else {},
                "seen_rejected": [str(x) for x in seen_r] if isinstance(seen_r, list) else [],
            }
        except Exception as exc:
            logger.warning("[OrderMatchTracker] Failed loading %s: %s", path, exc)
            return self._empty_state(today_str)

    def _save_state_sync(self, state: Dict[str, Any]) -> None:
        path = self._state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f"{path.suffix}.tmp.{os.getpid()}")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def mark_order_submitted(self, broker: str = "", symbol: str = "", side: str = "") -> None:
        """Mark today as seeded so orders submitted by Homelab are always eligible for match alerts."""
        today_str = self._now().strftime("%Y-%m-%d")
        st = self._load_state_sync(today_str)
        if not st["seeded"]:
            st["seeded"] = True
            self._save_state_sync(st)

    async def observe_orders(
        self,
        orders: List[Dict[str, Any]],
        *,
        source: str = "piggyback",
        notify_on_first_seed: bool = False,
    ) -> Dict[str, Any]:
        """Diff observed order ledger against seen state and batch-dispatch newly matched/rejected orders."""
        if not orders:
            return {"observed": 0, "newly_matched": 0, "newly_rejected": 0, "seeded_only": False}

        now = self._now()
        today_str = now.strftime("%Y-%m-%d")
        newly_matched: List[Dict[str, Any]] = []
        newly_rejected: List[Dict[str, Any]] = []
        seeded_only = False

        async with self._lock:
            st = self._load_state_sync(today_str)
            seen_m: Dict[str, int] = st["seen_matched"]
            seen_r: List[str] = st["seen_rejected"]
            seen_r_set = set(seen_r)

            if (
                not st["seeded"]
                and not notify_on_first_seed
                and now.time().replace(tzinfo=None) >= _SEED_CUTOFF_TIME
            ):
                for od in orders:
                    if not isinstance(od, dict):
                        continue
                    key = _order_key(od)
                    vol = int(od.get("volume") or 0)
                    mv = int(od.get("matched_volume") or 0)
                    if _is_matched(od) or mv > 0:
                        seen_m[key] = max(mv, vol if _is_matched(od) else 0, 1)
                    if _is_rejected(od) and key not in seen_r_set:
                        seen_r.append(key)
                        seen_r_set.add(key)
                st["seeded"] = True
                self._save_state_sync(st)
                return {
                    "observed": len(orders),
                    "newly_matched": 0,
                    "newly_rejected": 0,
                    "seeded_only": True,
                }

            st["seeded"] = True
            for od in orders:
                if not isinstance(od, dict):
                    continue
                key = _order_key(od)
                vol = int(od.get("volume") or 0)
                mv = int(od.get("matched_volume") or 0)
                matched_flag = _is_matched(od)
                eff_matched_vol = max(mv, vol if matched_flag else 0)

                prev_vol = seen_m.get(key)
                if matched_flag and prev_vol is None:
                    newly_matched.append({**od, "_matched_vol": max(eff_matched_vol, 1), "_key": key})
                    seen_m[key] = max(eff_matched_vol, 1)
                elif mv > 0 and (prev_vol is None or mv > prev_vol):
                    newly_matched.append({**od, "_matched_vol": mv, "_key": key})
                    seen_m[key] = mv

                if _is_rejected(od) and key not in seen_r_set:
                    newly_rejected.append({**od, "_key": key})
                    seen_r.append(key)
                    seen_r_set.add(key)

            self._save_state_sync(st)

        if newly_matched:
            lines = []
            for od in newly_matched[:8]:
                br = str(od.get("broker") or "?").upper()
                side = str(od.get("side") or "?").upper()
                sym = str(od.get("symbol") or "?").upper()
                mv_show = int(od.get("_matched_vol") or od.get("matched_volume") or od.get("volume") or 0)
                px = float(od.get("price") or 0.0)
                lines.append(f"• {br} {side} {sym} {mv_show:,} หุ้น @ ฿{px:,.2f}")
            if len(newly_matched) > 8:
                lines.append(f"...และอีก {len(newly_matched) - 8} รายการ")
            title = (
                f"✅ Order Matched: {newly_matched[0].get('symbol', '')} ({newly_matched[0].get('side', '')})"
                if len(newly_matched) == 1
                else f"✅ Order Matched {len(newly_matched)} รายการ"
            )
            await notification_dispatcher.dispatch(
                event_key="order_matched",
                title=title,
                body="\n".join(lines),
                severity="success",
                category="trade",
                action_tab="orders",
                action_label="เปิดดูคำสั่งใน MiniApp",
                action_url=cards._resolve_miniapp_url("orders"),
                meta={
                    "source": source,
                    "count": len(newly_matched),
                    "keys": [x["_key"] for x in newly_matched],
                },
            )

        if newly_rejected:
            r_lines = [
                f"• {str(od.get('broker') or '?').upper()} {od.get('side', '')} {od.get('symbol', '')} ({od.get('status', 'REJECTED')})"
                for od in newly_rejected[:6]
            ]
            batch_key = "reject_" + "_".join(sorted(x["_key"] for x in newly_rejected))[:80]
            await notification_dispatcher.dispatch(
                event_key="critical_error",
                title=f"🚨 คำสั่งถูกปฏิเสธ (Rejected {len(newly_rejected)} รายการ)",
                body="\n".join(r_lines),
                severity="error",
                category="trade",
                action_tab="orders",
                dedup_key=batch_key,
                dedup_ttl_sec=1800,
                meta={"source": source, "keys": [x["_key"] for x in newly_rejected]},
            )

        return {
            "observed": len(orders),
            "newly_matched": len(newly_matched),
            "newly_rejected": len(newly_rejected),
            "seeded_only": seeded_only,
        }


order_match_tracker = OrderMatchTracker()
