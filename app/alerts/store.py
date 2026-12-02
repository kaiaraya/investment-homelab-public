"""SQLite WAL store for a14s PWA Alerts Hub (subscriptions, preferences, messages, read watermarks)."""

from __future__ import annotations

from contextlib import contextmanager
import json
import logging
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Sequence
import uuid

from app.core.config import settings

logger = logging.getLogger(__name__)

VALID_ROOMS = ("trade", "trust", "shop")
VALID_SEVERITIES = ("info", "warning", "critical")
_DEFAULT_DB_PATH = Path("data/alerts_hub.db")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id TEXT PRIMARY KEY,
    line_uid TEXT NOT NULL,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    device_label TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    last_used_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_push_subs_line_uid ON push_subscriptions(line_uid);

CREATE TABLE IF NOT EXISTS room_preferences (
    line_uid TEXT NOT NULL,
    room TEXT NOT NULL,
    muted INTEGER NOT NULL DEFAULT 0,
    min_severity TEXT NOT NULL DEFAULT 'info',
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (line_uid, room)
);

CREATE TABLE IF NOT EXISTS alert_messages (
    alert_id TEXT PRIMARY KEY,
    room TEXT NOT NULL,
    severity TEXT NOT NULL,
    event_key TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    action_url TEXT NOT NULL DEFAULT '',
    dedup_key TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alert_messages_room_created
    ON alert_messages(room, created_at DESC);

CREATE TABLE IF NOT EXISTS alert_reads (
    line_uid TEXT NOT NULL,
    room TEXT NOT NULL,
    last_read_at INTEGER NOT NULL,
    last_read_seq INTEGER NOT NULL DEFAULT -1,
    PRIMARY KEY (line_uid, room)
);
"""


def _validate_room(room: str) -> str:
    norm = (room or "").strip().lower()
    if norm not in VALID_ROOMS:
        raise ValueError(f"Invalid room {room!r}; expected one of {VALID_ROOMS}")
    return norm


def _validate_severity(severity: str) -> str:
    norm = (severity or "").strip().lower()
    if norm not in VALID_SEVERITIES:
        raise ValueError(f"Invalid severity {severity!r}; expected one of {VALID_SEVERITIES}")
    return norm


class AlertsStore:
    """Thread-safe SQLite WAL persistence for Web Push subscriptions and alert rooms."""

    def __init__(self, db_path: Optional[str | Path] = None) -> None:
        self._fixed_path = Path(db_path) if db_path is not None else None
        self._lock = threading.RLock()
        self._initialized_paths: set[str] = set()

    def resolve_path(self) -> Path:
        if self._fixed_path is not None:
            return self._fixed_path
        raw = getattr(settings, "ALERTS_DB_PATH", None) or str(_DEFAULT_DB_PATH)
        return Path(raw)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        path = self.resolve_path()
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(path), timeout=5.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=5000")
                key = str(path.resolve())
                if key not in self._initialized_paths:
                    conn.executescript(_SCHEMA_SQL)
                    cols = {
                        row["name"]
                        for row in conn.execute("PRAGMA table_info(alert_reads)").fetchall()
                    }
                    if "last_read_seq" not in cols:
                        conn.execute(
                            "ALTER TABLE alert_reads ADD COLUMN last_read_seq INTEGER NOT NULL DEFAULT -1"
                        )
                    conn.commit()
                    self._initialized_paths.add(key)
                yield conn
            finally:
                conn.close()

    # ── Web Push Subscriptions ────────────────────────────────────────────

    def upsert_subscription(
        self,
        line_uid: str,
        endpoint: str,
        p256dh: str,
        auth: str,
        *,
        device_label: str = "",
        user_agent: str = "",
    ) -> Dict[str, Any]:
        uid = (line_uid or "").strip()
        ep = (endpoint or "").strip()
        p256 = (p256dh or "").strip()
        auth_tok = (auth or "").strip()
        if not uid or not ep or not p256 or not auth_tok:
            raise ValueError("line_uid, endpoint, p256dh, and auth are required")

        now = int(time.time())
        sub_id = f"sub_{uuid.uuid4().hex[:16]}"
        label = (device_label or "").strip()[:120]
        ua = (user_agent or "").strip()[:300]

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO push_subscriptions
                    (id, line_uid, endpoint, p256dh, auth, device_label, user_agent, created_at, last_used_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(endpoint) DO UPDATE SET
                    line_uid = excluded.line_uid,
                    p256dh = excluded.p256dh,
                    auth = excluded.auth,
                    device_label = CASE
                        WHEN excluded.device_label != '' THEN excluded.device_label
                        ELSE push_subscriptions.device_label
                    END,
                    user_agent = CASE
                        WHEN excluded.user_agent != '' THEN excluded.user_agent
                        ELSE push_subscriptions.user_agent
                    END,
                    last_used_at = excluded.last_used_at
                """,
                (sub_id, uid, ep, p256, auth_tok, label, ua, now, now),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM push_subscriptions WHERE endpoint = ?",
                (ep,),
            ).fetchone()
            return dict(row) if row else {"id": sub_id, "line_uid": uid, "endpoint": ep}

    def list_user_subscriptions(self, line_uid: str) -> List[Dict[str, Any]]:
        uid = (line_uid or "").strip()
        if not uid:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, line_uid, endpoint, p256dh, auth, device_label, user_agent, created_at, last_used_at
                FROM push_subscriptions
                WHERE line_uid = ?
                ORDER BY last_used_at DESC, created_at DESC
                """,
                (uid,),
            ).fetchall()
            return [dict(r) for r in rows]

    def count_user_subscriptions(self, line_uid: str) -> int:
        uid = (line_uid or "").strip()
        if not uid:
            return 0
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM push_subscriptions WHERE line_uid = ?",
                (uid,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def delete_subscription(self, sub_id: str, *, line_uid: Optional[str] = None) -> bool:
        sid = (sub_id or "").strip()
        if not sid:
            return False
        with self._connect() as conn:
            if line_uid is not None:
                cur = conn.execute(
                    "DELETE FROM push_subscriptions WHERE id = ? AND line_uid = ?",
                    (sid, line_uid.strip()),
                )
            else:
                cur = conn.execute("DELETE FROM push_subscriptions WHERE id = ?", (sid,))
            conn.commit()
            return cur.rowcount > 0

    def delete_subscription_by_endpoint(self, endpoint: str) -> bool:
        ep = (endpoint or "").strip()
        if not ep:
            return False
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (ep,))
            conn.commit()
            return cur.rowcount > 0

    def touch_subscription(self, sub_id: str) -> None:
        sid = (sub_id or "").strip()
        if not sid:
            return
        with self._connect() as conn:
            conn.execute(
                "UPDATE push_subscriptions SET last_used_at = ? WHERE id = ?",
                (int(time.time()), sid),
            )
            conn.commit()

    def purge_user_subscriptions(self, line_uid: str) -> int:
        uid = (line_uid or "").strip()
        if not uid:
            return 0
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM push_subscriptions WHERE line_uid = ?", (uid,))
            conn.commit()
            return int(cur.rowcount or 0)

    # ── Room Preferences ──────────────────────────────────────────────────

    def get_room_preferences(self, line_uid: str, room: str) -> Dict[str, Any]:
        uid = (line_uid or "").strip()
        rm = _validate_room(room)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT line_uid, room, muted, min_severity, updated_at FROM room_preferences WHERE line_uid = ? AND room = ?",
                (uid, rm),
            ).fetchone()
            if not row:
                return {
                    "line_uid": uid,
                    "room": rm,
                    "muted": False,
                    "min_severity": "info",
                    "updated_at": 0,
                }
            return {
                "line_uid": row["line_uid"],
                "room": row["room"],
                "muted": bool(row["muted"]),
                "min_severity": row["min_severity"],
                "updated_at": int(row["updated_at"]),
            }

    def set_room_preferences(
        self,
        line_uid: str,
        room: str,
        *,
        muted: bool,
        min_severity: str = "info",
    ) -> Dict[str, Any]:
        uid = (line_uid or "").strip()
        rm = _validate_room(room)
        sev = _validate_severity(min_severity)
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO room_preferences (line_uid, room, muted, min_severity, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(line_uid, room) DO UPDATE SET
                    muted = excluded.muted,
                    min_severity = excluded.min_severity,
                    updated_at = excluded.updated_at
                """,
                (uid, rm, 1 if muted else 0, sev, now),
            )
            conn.commit()
        return {
            "line_uid": uid,
            "room": rm,
            "muted": bool(muted),
            "min_severity": sev,
            "updated_at": now,
        }

    # ── Alert Messages & Read Watermarks ──────────────────────────────────

    def create_alert(
        self,
        *,
        room: str,
        severity: str,
        title: str,
        body: str,
        event_key: str = "",
        action_url: str = "",
        dedup_key: str = "",
        meta: Optional[Dict[str, Any]] = None,
        alert_id: Optional[str] = None,
        created_at: Optional[int] = None,
    ) -> Dict[str, Any]:
        rm = _validate_room(room)
        sev = _validate_severity(severity)
        aid = (alert_id or f"al_{uuid.uuid4().hex[:16]}").strip()
        ts = int(created_at if created_at is not None else time.time())
        meta_dict = dict(meta) if isinstance(meta, dict) else {}
        meta_json = json.dumps(meta_dict, separators=(",", ":"), ensure_ascii=False)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO alert_messages
                    (alert_id, room, severity, event_key, title, body, action_url, dedup_key, meta_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    rm,
                    sev,
                    (event_key or "").strip(),
                    (title or "").strip(),
                    (body or "").strip(),
                    (action_url or "").strip(),
                    (dedup_key or "").strip(),
                    meta_json,
                    ts,
                ),
            )
            conn.commit()

        return {
            "alert_id": aid,
            "room": rm,
            "severity": sev,
            "event_key": (event_key or "").strip(),
            "title": (title or "").strip(),
            "body": (body or "").strip(),
            "action_url": (action_url or "").strip(),
            "dedup_key": (dedup_key or "").strip(),
            "meta": meta_dict,
            "created_at": ts,
        }

    def list_room_messages(
        self,
        room: str,
        *,
        limit: int = 50,
        before_ts: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        rm = _validate_room(room)
        eff_limit = max(1, min(int(limit), 200))
        with self._connect() as conn:
            if before_ts is not None:
                rows = conn.execute(
                    """
                    SELECT alert_id, room, severity, event_key, title, body, action_url, dedup_key, meta_json, created_at
                    FROM alert_messages
                    WHERE room = ? AND created_at < ?
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    (rm, int(before_ts), eff_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT alert_id, room, severity, event_key, title, body, action_url, dedup_key, meta_json, created_at
                    FROM alert_messages
                    WHERE room = ?
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    (rm, eff_limit),
                ).fetchall()

        out: List[Dict[str, Any]] = []
        for r in rows:
            try:
                meta_obj = json.loads(r["meta_json"] or "{}")
            except Exception:
                meta_obj = {}
            out.append(
                {
                    "alert_id": r["alert_id"],
                    "room": r["room"],
                    "severity": r["severity"],
                    "event_key": r["event_key"],
                    "title": r["title"],
                    "body": r["body"],
                    "action_url": r["action_url"],
                    "dedup_key": r["dedup_key"],
                    "meta": meta_obj,
                    "created_at": int(r["created_at"]),
                }
            )
        return out

    def mark_room_read(self, line_uid: str, room: str) -> Dict[str, Any]:
        uid = (line_uid or "").strip()
        rm = _validate_room(room)
        now = int(time.time())
        with self._connect() as conn:
            max_row = conn.execute(
                "SELECT COALESCE(MAX(rowid), 0) AS max_seq FROM alert_messages WHERE room = ?",
                (rm,),
            ).fetchone()
            max_seq = int(max_row["max_seq"]) if max_row else 0
            conn.execute(
                """
                INSERT INTO alert_reads (line_uid, room, last_read_at, last_read_seq)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(line_uid, room) DO UPDATE SET
                    last_read_at = excluded.last_read_at,
                    last_read_seq = excluded.last_read_seq
                """,
                (uid, rm, now, max_seq),
            )
            conn.commit()
        return {"line_uid": uid, "room": rm, "last_read_at": now, "unread_count": 0}

    def get_room_unread_count(self, line_uid: str, room: str) -> int:
        uid = (line_uid or "").strip()
        rm = _validate_room(room)
        with self._connect() as conn:
            read_row = conn.execute(
                "SELECT last_read_at, last_read_seq FROM alert_reads WHERE line_uid = ? AND room = ?",
                (uid, rm),
            ).fetchone()
            if not read_row:
                cnt_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM alert_messages WHERE room = ?",
                    (rm,),
                ).fetchone()
                return int(cnt_row["cnt"]) if cnt_row else 0

            last_seq = int(read_row["last_read_seq"]) if read_row["last_read_seq"] is not None else -1
            if last_seq >= 0:
                cnt_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM alert_messages WHERE room = ? AND rowid > ?",
                    (rm, last_seq),
                ).fetchone()
            else:
                cnt_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM alert_messages WHERE room = ? AND created_at > ?",
                    (rm, int(read_row["last_read_at"])),
                ).fetchone()
            return int(cnt_row["cnt"]) if cnt_row else 0

    def get_rooms_summary(self, line_uid: str, authorized_rooms: Sequence[str]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for raw_room in authorized_rooms:
            if raw_room not in VALID_ROOMS:
                continue
            pref = self.get_room_preferences(line_uid, raw_room)
            unread = self.get_room_unread_count(line_uid, raw_room)
            latest_list = self.list_room_messages(raw_room, limit=1)
            out.append(
                {
                    "room": raw_room,
                    "unread_count": unread,
                    "muted": pref["muted"],
                    "min_severity": pref["min_severity"],
                    "latest_alert": latest_list[0] if latest_list else None,
                }
            )
        return out


alerts_store = AlertsStore()
_hook_registered = False


def purge_user_subscriptions(line_uid: str) -> int:
    """Charter offboard hook: immediately purge all Web Push subscriptions for ``line_uid``."""
    return alerts_store.purge_user_subscriptions(line_uid)


def count_user_subscriptions(line_uid: str) -> int:
    """Count active Web Push subscriptions for ``line_uid`` (consumed by Charter governance UI)."""
    return alerts_store.count_user_subscriptions(line_uid)


def ensure_offboard_hook_registered() -> bool:
    """Register ``purge_user_subscriptions`` with ``admin_charter.register_offboard_hook`` defensively."""
    global _hook_registered
    if _hook_registered:
        return True
    try:
        from app.services import admin_charter

        reg = getattr(admin_charter, "register_offboard_hook", None)
        if callable(reg):
            reg(purge_user_subscriptions)
            _hook_registered = True
            return True
    except Exception as exc:
        logger.debug("admin_charter offboard hook registration deferred: %s", exc)
    return False


ensure_offboard_hook_registered()
