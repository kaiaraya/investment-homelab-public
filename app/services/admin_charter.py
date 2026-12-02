"""Admin Charter SSOT: @678clhio OA-only followers, multi-business RBAC, 5-layer Safe Offboarding & Admin Broadcast."""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

BKK_TZ = ZoneInfo("Asia/Bangkok")
DEFAULT_CHARTER_PATH = Path("data/admin_charter.json")
_DEFAULT_SHOP_INTERNAL_URL = os.environ.get("SHOP_ADMIN_INTERNAL_URL", "http://127.0.0.1:8095").rstrip("/")
_DEFAULT_SHOP_DB_PATH = Path("/home/araya-sawasdichai/Documents/antigravity/a14s-shop/data/a14s_shop.db")
_DEFAULT_SHOP_ENV_PATH = Path("/home/araya-sawasdichai/Documents/antigravity/a14s-shop/.env")
_DEFAULT_TRUST_DB_PATH = Path("/home/araya-sawasdichai/Documents/antigravity/a14s-trust/data/a14s_trust.db")
_DEFAULT_TRUST_ENV_PATH = Path("/home/araya-sawasdichai/Documents/antigravity/a14s-trust/.env")

_UID_RE = re.compile(r"^U[0-9a-fA-F]{10,64}$")
_PLACEHOLDER_TOKEN_PREFIXES = ("mock_", "your_", "replace_", "changeme", "<")

VALID_TRADE_ROLES = ("OWNER", "NONE")
VALID_TRUST_ROLES = ("OWNER", "TRUST_ADMIN", "NONE")
VALID_SHOP_ROLES = ("OWNER", "SHOP_MANAGER", "SHOP_OPERATOR", "NONE")
VALID_ROOMS = ("trade", "trust", "shop")

_LINE_PROFILE_URL = "https://api.line.me/v2/bot/profile/{uid}"
_LINE_FOLLOWERS_IDS_URL = "https://api.line.me/v2/bot/followers/ids"
_LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"
_DEFAULT_ALERTS_DB_PATH = Path("data/alerts_hub.db")


def _now_iso() -> str:
    return datetime.now(BKK_TZ).isoformat(timespec="seconds")


def _is_usable_line_token(tok: Optional[str]) -> bool:
    clean = str(tok or "").strip()
    if not clean:
        return False
    low = clean.lower()
    return not any(low.startswith(pref) for pref in _PLACEHOLDER_TOKEN_PREFIXES)


def _parse_kv_dotenv(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not path.is_file():
        return out
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k.startswith("export "):
                k = k[len("export "):].strip()
            out[k] = v.strip().strip('"').strip("'")
    except OSError:
        return {}
    return out


def _empty_state() -> Dict[str, Any]:
    return {
        "version": 1,
        "owner_uid": "",
        "followers": {},
        "assignments": {},
        "audit_logs": [],
        "seeded": False,
    }


def _normalize_roles(raw_roles: Optional[Dict[str, Any]], *, is_owner: bool = False) -> Dict[str, str]:
    src = raw_roles if isinstance(raw_roles, dict) else {}
    if is_owner:
        return {"trade": "OWNER", "trust": "OWNER", "shop": "OWNER"}
    trade = str(src.get("trade") or "NONE").strip().upper()
    trust = str(src.get("trust") or "NONE").strip().upper()
    shop = str(src.get("shop") or "NONE").strip().upper()
    if trade not in VALID_TRADE_ROLES:
        trade = "NONE"
    if trust not in VALID_TRUST_ROLES:
        trust = "NONE"
    if shop not in VALID_SHOP_ROLES:
        shop = "NONE"
    return {"trade": trade, "trust": trust, "shop": shop}


def _build_broadcast_flex(title: str, body: str, cta_url: str = "") -> Dict[str, Any]:
    clean_title = (title or "RichMeWell Admin").strip()[:120]
    clean_body = (body or "").strip()[:1500] or clean_title
    clean_url = (cta_url or "").strip()
    body_contents: List[Dict[str, Any]] = [
        {
            "type": "text",
            "text": clean_title,
            "weight": "bold",
            "size": "md",
            "color": "#1B4332",
            "wrap": True,
        },
        {
            "type": "text",
            "text": clean_body,
            "size": "sm",
            "color": "#374151",
            "wrap": True,
            "margin": "md",
        },
    ]
    bubble: Dict[str, Any] = {
        "type": "bubble",
        "size": "kilo",
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#1B4332",
            "paddingAll": "14px",
            "contents": [
                {
                    "type": "text",
                    "text": "RichMeWell Admin",
                    "color": "#F7F5F0",
                    "size": "xs",
                    "weight": "bold",
                },
            ],
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#FFFFFF",
            "paddingAll": "16px",
            "contents": body_contents,
        },
    }
    if clean_url.startswith("https://") or clean_url.startswith("http://"):
        bubble["footer"] = {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#F7F5F0",
            "paddingAll": "12px",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#1B4332",
                    "height": "sm",
                    "action": {
                        "type": "uri",
                        "label": "เปิดดูรายการ",
                        "uri": clean_url,
                    },
                }
            ],
        }
    return {
        "type": "flex",
        "altText": f"{clean_title}: {clean_body}"[:400],
        "contents": bubble,
    }


class AdminCharterStore:
    """Thread-safe atomic JSON SSOT for Admin Charter OA followers, RBAC, and offboarding."""

    def __init__(
        self,
        path: Optional[Path | str] = None,
        *,
        shop_internal_url: Optional[str] = None,
        shop_db_path: Optional[Path | str] = None,
        shop_env_path: Optional[Path | str] = None,
        trust_db_path: Optional[Path | str] = None,
        trust_env_path: Optional[Path | str] = None,
        registry_path: Optional[Path | str] = None,
    ) -> None:
        self._path = Path(path) if path is not None else DEFAULT_CHARTER_PATH
        self._shop_internal_url = (
            shop_internal_url if shop_internal_url is not None else _DEFAULT_SHOP_INTERNAL_URL
        ).rstrip("/")
        self._shop_db_path = Path(shop_db_path) if shop_db_path is not None else _DEFAULT_SHOP_DB_PATH
        self._shop_env_path = Path(shop_env_path) if shop_env_path is not None else _DEFAULT_SHOP_ENV_PATH
        self._trust_db_path = Path(trust_db_path) if trust_db_path is not None else _DEFAULT_TRUST_DB_PATH
        self._trust_env_path = Path(trust_env_path) if trust_env_path is not None else _DEFAULT_TRUST_ENV_PATH
        self._registry_path = Path(registry_path) if registry_path is not None else None
        self._lock = threading.RLock()
        self._offboard_hooks: List[Callable[[str], Any]] = []
        self._pytest_mem_state: Optional[Dict[str, Any]] = None

    def _use_pytest_mem(self) -> bool:
        return bool(os.environ.get("PYTEST_CURRENT_TEST")) and self._path == DEFAULT_CHARTER_PATH

    def reset_for_tests(self) -> None:
        """Reset isolated in-memory test state (never touches disk)."""
        with self._lock:
            self._pytest_mem_state = _empty_state()

    def _load(self) -> Dict[str, Any]:
        with self._lock:
            if self._use_pytest_mem():
                if self._pytest_mem_state is None:
                    self._pytest_mem_state = _empty_state()
                return json.loads(json.dumps(self._pytest_mem_state))

            if not self._path.is_file():
                return _empty_state()
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    return _empty_state()
            except Exception as exc:
                logger.warning("[AdminCharter] Failed reading %s: %s", self._path, exc)
                return _empty_state()

            state = _empty_state()
            if isinstance(raw.get("owner_uid"), str):
                state["owner_uid"] = raw["owner_uid"].strip()
            if isinstance(raw.get("followers"), dict):
                state["followers"] = raw["followers"]
            if isinstance(raw.get("assignments"), dict):
                state["assignments"] = raw["assignments"]
            if isinstance(raw.get("audit_logs"), list):
                state["audit_logs"] = raw["audit_logs"]
            state["seeded"] = bool(raw.get("seeded", False))
            return state

    def _save(self, state: Dict[str, Any]) -> None:
        with self._lock:
            if self._use_pytest_mem():
                self._pytest_mem_state = json.loads(json.dumps(state))
                return

            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(f".{self._path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            payload = json.dumps(state, ensure_ascii=False, indent=2)
            tmp.write_text(payload + "\n", encoding="utf-8")
            os.replace(tmp, self._path)

    def _append_audit(
        self,
        state: Dict[str, Any],
        *,
        actor_uid: str,
        actor_name: str,
        target_uid: str,
        action: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        entry = {
            "audit_id": f"CHT-{uuid.uuid4().hex[:12]}",
            "ts": _now_iso(),
            "actor_uid": str(actor_uid or "SYSTEM").strip() or "SYSTEM",
            "actor_name": str(actor_name or "System").strip()[:120] or "System",
            "target_uid": str(target_uid or "").strip(),
            "action": str(action or "EVENT").strip().upper(),
            "details": details if isinstance(details, dict) else {},
        }
        logs = state.setdefault("audit_logs", [])
        logs.append(entry)
        if len(logs) > 1000:
            state["audit_logs"] = logs[-1000:]
        return entry

    def _resolve_owner_uid(self, state: Optional[Dict[str, Any]] = None) -> str:
        st = state if state is not None else self._load()
        explicit_owner = str(st.get("owner_uid") or "").strip() if isinstance(st, dict) else ""
        if explicit_owner:
            return explicit_owner
        for uid, asg in (st.get("assignments") or {}).items():
            roles = asg.get("roles") or {}
            if asg.get("status") == "ACTIVE" and roles.get("trade") == "OWNER":
                return str(uid)

        env_owner = (
            (getattr(settings, "LINE_ADMIN_USER_ID", None) or "").strip()
            or os.environ.get("LINE_ADMIN_USER_ID", "").strip()
            or os.environ.get("TRUST_OWNER_ADMIN_UID", "").strip()
        )
        if env_owner:
            return env_owner

        for db_path, table, key in (
            (self._shop_db_path, "shop_settings", "trust_owner_admin_uid"),
            (self._trust_db_path, "system_settings", "trust_owner_admin_uid"),
        ):
            if self._can_use_db(db_path):
                try:
                    conn = sqlite3.connect(str(db_path), timeout=3.0)
                    try:
                        row = conn.execute(f"SELECT value FROM {table} WHERE key = ? LIMIT 1", (key,)).fetchone()
                        if row and str(row[0] or "").strip():
                            return str(row[0]).strip()
                    finally:
                        conn.close()
                except sqlite3.OperationalError:
                    pass
        return ""

    def _can_use_db(self, db_path: Path) -> bool:
        if os.environ.get("PYTEST_CURRENT_TEST") and db_path in (_DEFAULT_SHOP_DB_PATH, _DEFAULT_TRUST_DB_PATH):
            return False
        return db_path.is_file()

    def _can_use_env(self, env_path: Path) -> bool:
        if os.environ.get("PYTEST_CURRENT_TEST") and env_path in (_DEFAULT_SHOP_ENV_PATH, _DEFAULT_TRUST_ENV_PATH):
            return False
        return env_path.is_file()

    def _admin_oa_token(self, token_override: Optional[str] = None) -> str:
        if token_override is not None:
            return str(token_override).strip()
        return (getattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", None) or "").strip()

    def _shop_internal_headers(self) -> Dict[str, str]:
        bearer = ""
        if self._can_use_env(self._shop_env_path):
            bearer = (_parse_kv_dotenv(self._shop_env_path).get("ADMIN_BEARER_TOKEN") or "").strip()
        if not bearer and self._can_use_env(self._trust_env_path):
            bearer = (_parse_kv_dotenv(self._trust_env_path).get("ADMIN_BEARER_TOKEN") or "").strip()
        return {"Authorization": f"Bearer {bearer}"} if bearer else {}

    def _ensure_assignment(self, state: Dict[str, Any], uid: str, *, is_owner: bool = False) -> Dict[str, Any]:
        assignments = state.setdefault("assignments", {})
        cur = assignments.get(uid)
        now = _now_iso()
        if not isinstance(cur, dict):
            cur = {
                "line_uid": uid,
                "status": "ACTIVE",
                "nickname": "",
                "revoked_at": None,
                "revoked_epoch": 0,
                "revoked_by": "",
                "revoke_reason": "",
                "session_version": 1,
                "roles": _normalize_roles(None, is_owner=is_owner),
                "updated_at": now,
            }
            assignments[uid] = cur
        else:
            cur["line_uid"] = uid
            cur["status"] = "REVOKED" if str(cur.get("status") or "").upper() == "REVOKED" else "ACTIVE"
            cur["nickname"] = str(cur.get("nickname") or "").strip()[:40]
            cur["roles"] = _normalize_roles(cur.get("roles"), is_owner=is_owner and cur["status"] == "ACTIVE")
            cur.setdefault("revoked_at", None)
            cur["revoked_epoch"] = int(cur.get("revoked_epoch") or 0)
            cur.setdefault("revoked_by", "")
            cur.setdefault("revoke_reason", "")
            cur["session_version"] = max(1, int(cur.get("session_version") or 1))
            cur.setdefault("updated_at", now)
        return cur

    # ------------------------------------------------------------------
    # Seeding & Legacy Shop Staff Migration (NEVER pulls unlinked Trust investors)
    # ------------------------------------------------------------------

    def seed_initial_state(
        self,
        *,
        owner_uid: Optional[str] = None,
        trust_db_path: Optional[Path | str] = None,
        shop_db_path: Optional[Path | str] = None,
        extra_shop_staff: Optional[Sequence[Dict[str, Any]]] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """Seed initial Owner UID and migrate existing Shop staff without pulling unlinked Trust investors."""
        with self._lock:
            state = self._load()
            if state.get("seeded") and state.get("assignments") and not force:
                eff_owner = (owner_uid or "").strip() or self._resolve_owner_uid(state)
                if eff_owner and eff_owner not in state["assignments"]:
                    pass
                else:
                    return state

            eff_trust_db = Path(trust_db_path) if trust_db_path is not None else self._trust_db_path
            eff_shop_db = Path(shop_db_path) if shop_db_path is not None else self._shop_db_path

            eff_owner = (owner_uid or "").strip()
            if not eff_owner:
                eff_owner = (
                    (getattr(settings, "LINE_ADMIN_USER_ID", None) or "").strip()
                    or os.environ.get("LINE_ADMIN_USER_ID", "").strip()
                    or os.environ.get("TRUST_OWNER_ADMIN_UID", "").strip()
                )
            if not eff_owner and self._can_use_db(eff_shop_db):
                eff_owner = self._read_setting_from_sqlite(eff_shop_db, "shop_settings", "trust_owner_admin_uid")
            if not eff_owner and self._can_use_db(eff_trust_db):
                eff_owner = self._read_setting_from_sqlite(eff_trust_db, "system_settings", "trust_owner_admin_uid")

            was_seeded = bool(state.get("seeded"))
            now = _now_iso()
            if eff_owner:
                state["owner_uid"] = eff_owner
                fol = state["followers"].get(eff_owner)
                if not isinstance(fol, dict):
                    state["followers"][eff_owner] = {
                        "line_uid": eff_owner,
                        "display_name": "Owner",
                        "picture_url": "",
                        "is_following": True,
                        "first_seen_at": now,
                        "last_seen_at": now,
                        "unfollowed_at": None,
                        "source": "owner_seed",
                    }
                asg = self._ensure_assignment(state, eff_owner, is_owner=True)
                asg["status"] = "ACTIVE"
                asg["roles"] = {"trade": "OWNER", "trust": "OWNER", "shop": "OWNER"}
                asg["updated_at"] = now

            # Migrate existing Shop staff ONLY (never read investors table!)
            migrated_staff: List[Dict[str, Any]] = []
            if extra_shop_staff:
                migrated_staff.extend(dict(s) for s in extra_shop_staff if isinstance(s, dict))
            if self._can_use_db(eff_shop_db):
                migrated_staff.extend(self._read_shop_staff_sqlite(eff_shop_db))
            if not migrated_staff and self._can_use_db(eff_trust_db):
                migrated_staff.extend(self._read_legacy_trust_shop_staff(eff_trust_db))

            for st in migrated_staff:
                uid = str(st.get("line_uid") or "").strip()
                if not uid or uid == eff_owner:
                    continue
                existing_asg = state["assignments"].get(uid)
                if isinstance(existing_asg, dict):
                    if str(existing_asg.get("status") or "").upper() == "REVOKED":
                        continue
                    cur_shop = _normalize_roles(existing_asg.get("roles")).get("shop", "NONE")
                    if cur_shop != "NONE":
                        continue
                    if was_seeded and not force:
                        continue
                role_raw = str(st.get("role") or "SHOP_MANAGER").strip().upper()
                can_mgr = bool(st.get("can_manage_shop", True))
                if not can_mgr:
                    shop_role = "NONE"
                elif role_raw == "SHOP_OPERATOR":
                    shop_role = "SHOP_OPERATOR"
                else:
                    shop_role = "SHOP_MANAGER"

                if shop_role == "NONE":
                    continue

                if uid not in state["followers"]:
                    state["followers"][uid] = {
                        "line_uid": uid,
                        "display_name": str(st.get("display_name") or "").strip(),
                        "picture_url": str(st.get("picture_url") or "").strip(),
                        "is_following": True,
                        "first_seen_at": now,
                        "last_seen_at": now,
                        "unfollowed_at": None,
                        "source": "staff_migration",
                    }
                asg = self._ensure_assignment(state, uid, is_owner=False)
                asg["roles"]["shop"] = shop_role
                asg["updated_at"] = now

            state["seeded"] = True
            self._save(state)
            return state

    def ensure_seeded(self) -> Dict[str, Any]:
        state = self._load()
        if not state.get("seeded") and not os.environ.get("PYTEST_CURRENT_TEST"):
            return self.seed_initial_state()
        return state

    @staticmethod
    def _read_setting_from_sqlite(db_path: Path, table: str, key: str) -> str:
        try:
            conn = sqlite3.connect(str(db_path), timeout=3.0)
            try:
                row = conn.execute(f"SELECT value FROM {table} WHERE key = ? LIMIT 1", (key,)).fetchone()
                return str(row[0] or "").strip() if row else ""
            finally:
                conn.close()
        except sqlite3.OperationalError:
            return ""

    @staticmethod
    def _read_shop_staff_sqlite(shop_db_path: Path) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        try:
            conn = sqlite3.connect(str(shop_db_path), timeout=3.0)
            conn.row_factory = sqlite3.Row
            try:
                cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(shop_staff)").fetchall()}
                if not cols:
                    return []
                pic_expr = "picture_url" if "picture_url" in cols else "'' AS picture_url"
                rows = conn.execute(
                    f"SELECT line_uid, display_name, role, can_manage_shop, {pic_expr} FROM shop_staff"
                ).fetchall()
                for r in rows:
                    out.append(
                        {
                            "line_uid": str(r["line_uid"] or "").strip(),
                            "display_name": str(r["display_name"] or "").strip(),
                            "role": str(r["role"] or "SHOP_MANAGER").strip().upper(),
                            "can_manage_shop": bool(int(r["can_manage_shop"] or 0)),
                            "picture_url": str(r["picture_url"] or "").strip(),
                        }
                    )
            finally:
                conn.close()
        except sqlite3.OperationalError:
            return []
        return out

    @staticmethod
    def _read_legacy_trust_shop_staff(trust_db_path: Path) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        try:
            conn = sqlite3.connect(str(trust_db_path), timeout=3.0)
            try:
                row = conn.execute(
                    "SELECT value FROM system_settings WHERE key = 'shop_staff_json' LIMIT 1"
                ).fetchone()
                if row and row[0]:
                    parsed = json.loads(str(row[0]))
                    if isinstance(parsed, list):
                        for item in parsed:
                            if isinstance(item, dict) and item.get("line_uid"):
                                out.append(item)
                if not out:
                    r_all = conn.execute(
                        "SELECT value FROM system_settings WHERE key = 'shop_allowed_admin_uids_json' LIMIT 1"
                    ).fetchone()
                    if r_all and r_all[0]:
                        parsed_u = json.loads(str(r_all[0]))
                        if isinstance(parsed_u, list):
                            for u in parsed_u:
                                cu = str(u or "").strip()
                                if cu:
                                    out.append({"line_uid": cu, "role": "SHOP_MANAGER", "can_manage_shop": True})
                    r_sis = conn.execute(
                        "SELECT value FROM system_settings WHERE key = 'shop_sister_admin_uid' LIMIT 1"
                    ).fetchone()
                    if r_sis and r_sis[0]:
                        cu = str(r_sis[0] or "").strip()
                        if cu and cu not in {str(x.get("line_uid") or "").strip() for x in out}:
                            out.append({"line_uid": cu, "role": "SHOP_MANAGER", "can_manage_shop": True})
            finally:
                conn.close()
        except Exception:
            return []
        return out

    # ------------------------------------------------------------------
    # @678clhio OA Webhook Capture & Profile Refresh
    # ------------------------------------------------------------------

    def record_oa_event(
        self,
        line_uid: str,
        event_type: str,
        *,
        display_name: str = "",
        picture_url: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Capture @678clhio LINE OA 1:1 webhook event (follow/message/postback/unfollow)."""
        uid = str(line_uid or "").strip()
        if not uid:
            return None
        ev = str(event_type or "message").strip().lower() or "message"
        now = _now_iso()

        with self._lock:
            state = self._load()
            followers = state.setdefault("followers", {})
            prev = followers.get(uid) if isinstance(followers.get(uid), dict) else {}

            if ev == "unfollow":
                rec = {
                    "line_uid": uid,
                    "display_name": str(display_name or prev.get("display_name") or "").strip(),
                    "picture_url": str(picture_url or prev.get("picture_url") or "").strip(),
                    "is_following": False,
                    "first_seen_at": prev.get("first_seen_at") or now,
                    "last_seen_at": now,
                    "unfollowed_at": now,
                    "source": "oa_unfollow",
                }
            else:
                rec = {
                    "line_uid": uid,
                    "display_name": str(display_name or prev.get("display_name") or "").strip(),
                    "picture_url": str(picture_url or prev.get("picture_url") or "").strip(),
                    "is_following": True,
                    "first_seen_at": prev.get("first_seen_at") or now,
                    "last_seen_at": now,
                    "unfollowed_at": None,
                    "source": f"oa_{ev}",
                }
                owner_uid = self._resolve_owner_uid(state)
                is_owner = bool(owner_uid and uid == owner_uid)
                if uid not in state.get("assignments", {}):
                    self._ensure_assignment(state, uid, is_owner=is_owner)

            followers[uid] = rec
            self._save(state)
            return dict(rec)

    def _collect_candidate_uids(self, state: Dict[str, Any]) -> List[str]:
        """Collect external UIDs strictly as probe candidates against @678clhio (NEVER auto-added without 200 OK)."""
        seen: set[str] = set()
        candidates: List[str] = []

        def _push(raw: Any) -> None:
            u = str(raw or "").strip()
            if u and u not in seen and _UID_RE.match(u):
                seen.add(u)
                candidates.append(u)

        for u in list(state.get("followers", {}).keys()) + list(state.get("assignments", {}).keys()):
            _push(u)

        if self._can_use_db(self._shop_db_path):
            try:
                conn = sqlite3.connect(str(self._shop_db_path), timeout=3.0)
                try:
                    for row in conn.execute("SELECT line_uid FROM shop_staff").fetchall():
                        _push(row[0])
                finally:
                    conn.close()
            except sqlite3.OperationalError:
                pass

        if self._can_use_db(self._trust_db_path):
            try:
                conn = sqlite3.connect(str(self._trust_db_path), timeout=3.0)
                try:
                    for row in conn.execute("SELECT allowed_line_uid FROM investors WHERE allowed_line_uid IS NOT NULL").fetchall():
                        _push(row[0])
                finally:
                    conn.close()
            except sqlite3.OperationalError:
                pass

        alerts_db = Path(getattr(settings, "ALERTS_DB_PATH", str(_DEFAULT_ALERTS_DB_PATH)) or _DEFAULT_ALERTS_DB_PATH)
        if not (os.environ.get("PYTEST_CURRENT_TEST") and alerts_db == _DEFAULT_ALERTS_DB_PATH) and alerts_db.is_file():
            try:
                conn = sqlite3.connect(str(alerts_db), timeout=3.0)
                try:
                    for row in conn.execute("SELECT DISTINCT line_uid FROM push_subscriptions").fetchall():
                        _push(row[0])
                finally:
                    conn.close()
            except sqlite3.OperationalError:
                pass

        return candidates

    async def fetch_and_record_oa_profile(
        self,
        line_uid: str,
        event_type: str = "message",
        *,
        fallback_display_name: str = "",
        fallback_picture_url: str = "",
        token: Optional[str] = None,
        transport: Any = None,
    ) -> Dict[str, Any]:
        """Verify live @678clhio friendship via GET /v2/bot/profile/{uid} and save real LINE name + photo."""
        uid = str(line_uid or "").strip()
        ev = str(event_type or "message").strip().lower() or "message"
        if not uid:
            return {"ok": False, "verified": False, "reason": "empty_uid"}

        if ev == "unfollow":
            rec = self.record_oa_event(uid, "unfollow")
            return {"ok": True, "verified": False, "is_following": False, "record": rec}

        eff_token = self._admin_oa_token(token)
        is_webhook_ev = ev in ("follow", "message", "postback")
        can_call = bool(eff_token and (_is_usable_line_token(eff_token) or transport is not None))
        if os.environ.get("PYTEST_CURRENT_TEST") and transport is None and token is None:
            can_call = False

        if not can_call:
            if is_webhook_ev:
                rec = self.record_oa_event(
                    uid,
                    ev,
                    display_name=fallback_display_name,
                    picture_url=fallback_picture_url,
                )
                return {"ok": True, "verified": False, "is_following": True, "record": rec, "reason": "offline_record"}
            return {"ok": False, "verified": False, "reason": "no_admin_token"}

        client_kwargs: Dict[str, Any] = {"timeout": 5.0}
        if transport is not None:
            client_kwargs["transport"] = transport

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.get(
                    _LINE_PROFILE_URL.format(uid=uid),
                    headers={"Authorization": f"Bearer {eff_token}"},
                )
            if resp.status_code == 200:
                data = resp.json() or {}
                dn = str(data.get("displayName") or fallback_display_name or "").strip()
                pic = str(data.get("pictureUrl") or fallback_picture_url or "").strip()
                rec = self.record_oa_event(uid, ev, display_name=dn, picture_url=pic)
                with self._lock:
                    st = self._load()
                    if uid in st.get("followers", {}):
                        st["followers"][uid]["oa_verified"] = True
                        self._save(st)
                return {"ok": True, "verified": True, "is_following": True, "display_name": dn, "picture_url": pic, "record": rec}
            if resp.status_code == 404:
                with self._lock:
                    st = self._load()
                    if uid in st.get("followers", {}):
                        st["followers"][uid]["is_following"] = False
                        st["followers"][uid]["oa_verified"] = False
                        st["followers"][uid]["unfollowed_at"] = st["followers"][uid].get("unfollowed_at") or _now_iso()
                        self._save(st)
                return {"ok": True, "verified": False, "is_following": False, "reason": "not_following_admin_oa"}
            if resp.status_code == 400:
                return {"ok": False, "verified": False, "is_following": False, "reason": "invalid_line_uid"}
        except Exception as exc:
            logger.debug("[AdminCharter] Live OA profile fetch failed for %s: %s", uid, exc)

        if is_webhook_ev:
            rec = self.record_oa_event(
                uid,
                ev,
                display_name=fallback_display_name,
                picture_url=fallback_picture_url,
            )
            return {"ok": True, "verified": False, "is_following": True, "record": rec, "reason": "fetch_fallback"}
        return {"ok": False, "verified": False, "reason": "fetch_error"}

    async def refresh_followers(
        self,
        uids: Optional[Sequence[str]] = None,
        *,
        transport: Any = None,
        token: Optional[str] = None,
        probe_candidates: bool = True,
        prune_invalid: bool = True,
    ) -> Dict[str, Any]:
        """Verify live OA follow status via GET /v2/bot/profile/{uid} using ONLY a14s-admin token."""
        eff_token = self._admin_oa_token(token)
        if not eff_token or (not _is_usable_line_token(eff_token) and transport is None):
            return {"ok": False, "checked": 0, "following": 0, "unfollowed": 0, "pruned": 0, "discovered": 0, "errors": 0, "reason": "missing_admin_token"}
        if os.environ.get("PYTEST_CURRENT_TEST") and transport is None and token is None:
            return {"ok": False, "checked": 0, "following": 0, "unfollowed": 0, "pruned": 0, "discovered": 0, "errors": 0, "reason": "pytest_no_transport"}

        with self._lock:
            state = self._load()
            owner_uid = self._resolve_owner_uid(state)
            tracked_set = set(state.get("followers", {}).keys()) | set(state.get("assignments", {}).keys())
            target_uids: List[str] = []
            if uids is not None:
                for u in uids:
                    cu = str(u or "").strip()
                    if cu and cu not in target_uids:
                        target_uids.append(cu)
            else:
                base_list = self._collect_candidate_uids(state) if probe_candidates else list(tracked_set)
                for u in base_list:
                    cu = str(u or "").strip()
                    if cu and cu not in target_uids:
                        target_uids.append(cu)

        client_kwargs: Dict[str, Any] = {"timeout": 6.0}
        if transport is not None:
            client_kwargs["transport"] = transport

        checked = 0
        following = 0
        unfollowed = 0
        pruned = 0
        discovered = 0
        errors = 0
        updates: Dict[str, Dict[str, Any]] = {}
        invalid_uids: List[str] = []
        now = _now_iso()

        async with httpx.AsyncClient(**client_kwargs) as client:
            # Optional bulk follower discovery (works automatically if OA is Verified/Premium; 403 on Free/Unverified)
            if uids is None:
                try:
                    next_tok: Optional[str] = None
                    for _ in range(3):
                        params = {"limit": 300}
                        if next_tok:
                            params["start"] = next_tok
                        f_resp = await client.get(
                            _LINE_FOLLOWERS_IDS_URL,
                            params=params,
                            headers={"Authorization": f"Bearer {eff_token}"},
                        )
                        if f_resp.status_code != 200:
                            break
                        fdata = f_resp.json() or {}
                        for fid in (fdata.get("userIds") or []):
                            cfid = str(fid or "").strip()
                            if cfid and cfid not in target_uids:
                                target_uids.append(cfid)
                        next_tok = str(fdata.get("next") or "").strip() or None
                        if not next_tok:
                            break
                except Exception as exc:
                    logger.debug("[AdminCharter] Bulk followers/ids skipped: %s", exc)

            if not target_uids:
                return {"ok": True, "checked": 0, "following": 0, "unfollowed": 0, "pruned": 0, "discovered": 0, "errors": 0}

            for uid in target_uids:
                checked += 1
                try:
                    resp = await client.get(
                        _LINE_PROFILE_URL.format(uid=uid),
                        headers={"Authorization": f"Bearer {eff_token}"},
                    )
                    if resp.status_code == 200:
                        data = resp.json() or {}
                        dn = str(data.get("displayName") or "").strip()
                        pic = str(data.get("pictureUrl") or "").strip()
                        updates[uid] = {
                            "is_following": True,
                            "oa_verified": True,
                            "display_name": dn,
                            "picture_url": pic,
                            "unfollowed_at": None,
                        }
                        following += 1
                        if uid not in tracked_set:
                            discovered += 1
                    elif resp.status_code == 404:
                        if uid in tracked_set:
                            updates[uid] = {"is_following": False, "oa_verified": False, "unfollowed_at": now}
                            unfollowed += 1
                    elif resp.status_code == 400:
                        if prune_invalid and uid in tracked_set and uid != owner_uid:
                            invalid_uids.append(uid)
                        else:
                            errors += 1
                    else:
                        errors += 1
                except Exception as exc:
                    logger.debug("[AdminCharter] Profile refresh error for %s: %s", uid, exc)
                    errors += 1

        if updates or invalid_uids:
            with self._lock:
                state = self._load()
                owner_now = self._resolve_owner_uid(state)
                followers = state.setdefault("followers", {})
                assignments = state.setdefault("assignments", {})
                for uid, upd in updates.items():
                    prev = followers.get(uid) if isinstance(followers.get(uid), dict) else {}
                    is_fol = bool(upd["is_following"])
                    followers[uid] = {
                        "line_uid": uid,
                        "display_name": str(upd.get("display_name") or prev.get("display_name") or "").strip(),
                        "picture_url": str(upd.get("picture_url") or prev.get("picture_url") or "").strip(),
                        "is_following": is_fol,
                        "oa_verified": bool(upd.get("oa_verified", is_fol)),
                        "first_seen_at": prev.get("first_seen_at") or now,
                        "last_seen_at": now,
                        "unfollowed_at": None if is_fol else (prev.get("unfollowed_at") or now),
                        "source": "profile_check",
                    }
                    if is_fol and uid not in assignments:
                        self._ensure_assignment(state, uid, is_owner=bool(owner_now and uid == owner_now))
                for bad_uid in invalid_uids:
                    if bad_uid == owner_now:
                        continue
                    followers.pop(bad_uid, None)
                    assignments.pop(bad_uid, None)
                    pruned += 1
                self._save(state)

        return {
            "ok": True,
            "checked": checked,
            "following": following,
            "unfollowed": unfollowed,
            "pruned": pruned,
            "discovered": discovered,
            "errors": errors,
        }

    def update_nickname(
        self,
        line_uid: str,
        nickname: str,
        *,
        actor_uid: str,
        actor_name: str = "Owner",
    ) -> Dict[str, Any]:
        """Set or clear optional Owner-defined nickname/note on a Charter member."""
        uid = str(line_uid or "").strip()
        if not uid:
            raise ValueError("line_uid is required")
        clean_nick = str(nickname or "").strip()[:40]
        now = _now_iso()
        with self._lock:
            state = self.ensure_seeded()
            if uid not in state.get("followers", {}) and uid not in state.get("assignments", {}):
                raise ValueError("Member not found in Access Charter")
            owner_uid = self._resolve_owner_uid(state)
            asg = self._ensure_assignment(state, uid, is_owner=bool(owner_uid and uid == owner_uid))
            prev_nick = str(asg.get("nickname") or "")
            asg["nickname"] = clean_nick
            asg["updated_at"] = now
            self._append_audit(
                state,
                actor_uid=actor_uid,
                actor_name=actor_name,
                target_uid=uid,
                action="NICKNAME_UPDATED",
                details={"before": prev_nick, "after": clean_nick},
            )
            self._save(state)
        return {"ok": True, "line_uid": uid, "nickname": clean_nick}

    # ------------------------------------------------------------------
    # Contract Queries (Sync)
    # ------------------------------------------------------------------

    def is_revoked(self, line_uid: str) -> bool:
        uid = str(line_uid or "").strip()
        if not uid:
            return False
        state = self.ensure_seeded()
        asg = state.get("assignments", {}).get(uid)
        return isinstance(asg, dict) and str(asg.get("status") or "").upper() == "REVOKED"

    def is_session_valid(self, line_uid: str, issued_at_ts: int) -> bool:
        uid = str(line_uid or "").strip()
        if not uid:
            return False
        state = self.ensure_seeded()
        asg = state.get("assignments", {}).get(uid)
        if not isinstance(asg, dict):
            return True
        if str(asg.get("status") or "").upper() == "REVOKED":
            return False
        revoked_epoch = int(asg.get("revoked_epoch") or 0)
        if revoked_epoch > 0 and int(issued_at_ts or 0) < revoked_epoch:
            return False
        return True

    def get_authorized_rooms(self, line_uid: str) -> List[str]:
        uid = str(line_uid or "").strip()
        if not uid:
            return []
        state = self.ensure_seeded()
        asg = state.get("assignments", {}).get(uid)
        if not isinstance(asg, dict):
            owner_uid = self._resolve_owner_uid(state)
            if owner_uid and uid == owner_uid:
                return ["trade", "trust", "shop"]
            return []
        if str(asg.get("status") or "").upper() == "REVOKED":
            return []
        roles = _normalize_roles(asg.get("roles"))
        rooms: List[str] = []
        if roles["trade"] == "OWNER":
            rooms.append("trade")
        if roles["trust"] in ("OWNER", "TRUST_ADMIN"):
            rooms.append("trust")
        if roles["shop"] in ("OWNER", "SHOP_MANAGER", "SHOP_OPERATOR"):
            rooms.append("shop")
        return rooms

    def list_room_recipient_uids(self, room: str) -> List[str]:
        room_norm = str(room or "").strip().lower()
        if room_norm not in VALID_ROOMS:
            return []
        state = self.ensure_seeded()
        owner_uid = self._resolve_owner_uid(state)
        out: List[str] = []
        for uid, asg in (state.get("assignments") or {}).items():
            if not isinstance(asg, dict):
                continue
            if str(asg.get("status") or "").upper() != "ACTIVE":
                continue
            roles = _normalize_roles(asg.get("roles"), is_owner=bool(owner_uid and uid == owner_uid))
            if room_norm == "trade" and roles["trade"] == "OWNER":
                out.append(uid)
            elif room_norm == "trust" and roles["trust"] in ("OWNER", "TRUST_ADMIN"):
                out.append(uid)
            elif room_norm == "shop" and roles["shop"] in ("OWNER", "SHOP_MANAGER", "SHOP_OPERATOR"):
                out.append(uid)
        if owner_uid and owner_uid not in (state.get("assignments") or {}) and owner_uid not in out:
            if not os.environ.get("PYTEST_CURRENT_TEST") or not state.get("assignments"):
                out.insert(0, owner_uid)
        return out

    def list_shop_staff_uids(self) -> List[str]:
        """Return active non-owner Shop Manager & Shop Operator UIDs for Rich Menu isolation."""
        state = self.ensure_seeded()
        owner_uid = self._resolve_owner_uid(state)
        out: List[str] = []
        for uid, asg in (state.get("assignments") or {}).items():
            if not isinstance(asg, dict) or uid == owner_uid:
                continue
            if str(asg.get("status") or "").upper() != "ACTIVE":
                continue
            roles = _normalize_roles(asg.get("roles"))
            if roles["trade"] == "OWNER":
                continue
            if roles["shop"] in ("SHOP_MANAGER", "SHOP_OPERATOR"):
                out.append(uid)
        return out

    def get_revoked_uids_map(self) -> Dict[str, int]:
        state = self.ensure_seeded()
        out: Dict[str, int] = {}
        for uid, asg in (state.get("assignments") or {}).items():
            if not isinstance(asg, dict):
                continue
            rev_ep = int(asg.get("revoked_epoch") or 0)
            if str(asg.get("status") or "").upper() == "REVOKED" or rev_ep > 0:
                if rev_ep > 0:
                    out[uid] = rev_ep
                elif str(asg.get("status") or "").upper() == "REVOKED":
                    out[uid] = int(time.time())
        return out

    def get_member(self, line_uid: str) -> Optional[Dict[str, Any]]:
        uid = str(line_uid or "").strip()
        if not uid:
            return None
        for m in self.list_charter_members():
            if m["line_uid"] == uid:
                return m
        return None

    def list_charter_members(
        self,
        *,
        pwa_counter: Optional[Callable[[str], int]] = None,
        shop_notify_uids: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        """List ONLY @678clhio OA followers + Owner/assigned members (zero unlinked Trust investors)."""
        state = self.ensure_seeded()
        followers = state.get("followers") or {}
        assignments = state.get("assignments") or {}
        owner_uid = self._resolve_owner_uid(state)
        notify_set = {str(u).strip() for u in (shop_notify_uids or []) if str(u or "").strip()}

        all_uids = list(dict.fromkeys([*assignments.keys(), *followers.keys()]))
        if owner_uid and owner_uid not in all_uids and not os.environ.get("PYTEST_CURRENT_TEST"):
            all_uids.insert(0, owner_uid)

        members: List[Dict[str, Any]] = []
        for uid in all_uids:
            fol = followers.get(uid) if isinstance(followers.get(uid), dict) else {}
            asg = assignments.get(uid) if isinstance(assignments.get(uid), dict) else {}
            is_owner = bool(
                (owner_uid and uid == owner_uid)
                or (_normalize_roles(asg.get("roles")).get("trade") == "OWNER")
            )
            status_val = "REVOKED" if str(asg.get("status") or "").upper() == "REVOKED" else "ACTIVE"
            if is_owner:
                status_val = "ACTIVE"
            roles = _normalize_roles(asg.get("roles"), is_owner=is_owner)
            is_following = bool(fol.get("is_following", True if is_owner else False))
            if status_val == "REVOKED":
                oa_status = "revoked"
                rooms: List[str] = []
            else:
                oa_status = "following" if is_following else "unfollowed"
                rooms = []
                if roles["trade"] == "OWNER":
                    rooms.append("trade")
                if roles["trust"] in ("OWNER", "TRUST_ADMIN"):
                    rooms.append("trust")
                if roles["shop"] in ("OWNER", "SHOP_MANAGER", "SHOP_OPERATOR"):
                    rooms.append("shop")

            disp_name = str(fol.get("display_name") or "").strip() or (
                "Owner" if is_owner else f"Admin {uid[-6:]}"
            )
            nickname = str(asg.get("nickname") or "").strip()[:40]
            pic_url = str(fol.get("picture_url") or "").strip()
            oa_verified = bool(
                fol.get(
                    "oa_verified",
                    bool(pic_url or str(fol.get("source") or "") in ("profile_check", "oa_follow", "oa_message", "oa_postback", "oa_login")),
                )
            )
            section = "active" if (status_val == "ACTIVE" and is_following) else "archived"
            shop_role = roles["shop"]
            is_shop_mgr = status_val == "ACTIVE" and shop_role in ("OWNER", "SHOP_MANAGER")
            is_shop_op = status_val == "ACTIVE" and shop_role == "SHOP_OPERATOR"
            has_shop = is_shop_mgr or is_shop_op
            rec_notify = bool(has_shop and (uid in notify_set if shop_notify_uids is not None else True))

            pwa_cnt = 0
            if pwa_counter is not None:
                try:
                    pwa_cnt = max(0, int(pwa_counter(uid) or 0))
                except Exception:
                    pwa_cnt = 0

            members.append(
                {
                    "line_uid": uid,
                    "investor_id": "ADMIN_OWNER" if is_owner else f"CHARTER_{uid[-6:].upper()}",
                    "display_name": disp_name,
                    "line_display_name": disp_name,
                    "nickname": nickname,
                    "picture_url": pic_url,
                    "is_following": is_following,
                    "oa_verified": oa_verified,
                    "oa_status": oa_status,
                    "section": section,
                    "status": status_val,
                    "first_seen_at": fol.get("first_seen_at"),
                    "last_seen_at": fol.get("last_seen_at"),
                    "unfollowed_at": fol.get("unfollowed_at"),
                    "source": str(fol.get("source") or ("owner_seed" if is_owner else "charter")),
                    "role": "ADMIN_OWNER" if is_owner else shop_role,
                    "roles": roles,
                    "trade_role": roles["trade"],
                    "trust_role": roles["trust"],
                    "shop_role": shop_role,
                    "authorized_rooms": rooms,
                    "is_owner": is_owner,
                    "is_shop_manager": is_shop_mgr,
                    "is_shop_operator": is_shop_op,
                    "has_shop_access": has_shop,
                    "receives_shop_notify": rec_notify,
                    "is_primary_seller": False,
                    "is_trust_investor": False,
                    "member_type": "revoked" if status_val == "REVOKED" else ("owner" if is_owner else ("shop_staff" if has_shop else "oa_follower")),
                    "pwa_device_count": pwa_cnt,
                    "revoked_at": asg.get("revoked_at"),
                    "revoked_epoch": int(asg.get("revoked_epoch") or 0),
                    "revoked_by": asg.get("revoked_by") or "",
                    "revoke_reason": asg.get("revoke_reason") or "",
                    "session_version": int(asg.get("session_version") or 1),
                    "can_offboard": bool(not is_owner and status_val == "ACTIVE"),
                    "can_restore": bool(status_val == "REVOKED" and is_following),
                    "can_remove": bool(not is_owner),
                }
            )

        members.sort(
            key=lambda m: (
                0 if m["is_owner"] else (1 if m["status"] == "ACTIVE" and any(v != "NONE" for v in m["roles"].values()) else (2 if m["status"] == "ACTIVE" else 3)),
                (m["display_name"] or m["line_uid"]).lower(),
            )
        )
        return members

    def list_audit_logs(self, *, limit: int = 50) -> List[Dict[str, Any]]:
        state = self.ensure_seeded()
        logs = state.get("audit_logs") or []
        lim = max(1, min(int(limit or 50), 500))
        return list(reversed(logs[-lim:]))

    def register_offboard_hook(self, fn: Callable[[str], Any]) -> None:
        if fn not in self._offboard_hooks:
            self._offboard_hooks.append(fn)

    # ------------------------------------------------------------------
    # Downstream Sync (a14s-shop & a14s-trust)
    # ------------------------------------------------------------------

    def _build_downstream_sync_payload(
        self,
        state: Dict[str, Any],
        *,
        actor_uid: str,
        actor_name: str,
        remove_staff_uid: str = "",
        notify_uids_override: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        owner_uid = self._resolve_owner_uid(state)
        followers = state.get("followers") or {}
        assignments = state.get("assignments") or {}

        staff_roles: Dict[str, str] = {}
        shop_allowed: List[str] = []
        trust_admins: List[str] = []
        staff_list: List[Dict[str, Any]] = []
        revoked_uids: Dict[str, int] = {}

        if owner_uid:
            shop_allowed.append(owner_uid)
            trust_admins.append(owner_uid)
            staff_roles[owner_uid] = "OWNER"

        for uid, asg in assignments.items():
            if not isinstance(asg, dict):
                continue
            status_val = str(asg.get("status") or "").upper()
            rev_ep = int(asg.get("revoked_epoch") or 0)
            if status_val == "REVOKED" or rev_ep > 0:
                if rev_ep > 0:
                    revoked_uids[uid] = rev_ep
                elif status_val == "REVOKED":
                    revoked_uids[uid] = int(time.time())

            is_owner = bool(owner_uid and uid == owner_uid)
            roles = _normalize_roles(asg.get("roles"), is_owner=is_owner)
            if status_val != "ACTIVE":
                staff_roles[uid] = "NONE"
                continue

            if roles["trust"] in ("OWNER", "TRUST_ADMIN") and uid not in trust_admins:
                trust_admins.append(uid)

            shop_role = roles["shop"]
            staff_roles[uid] = shop_role
            if shop_role in ("OWNER", "SHOP_MANAGER", "SHOP_OPERATOR"):
                if uid not in shop_allowed:
                    shop_allowed.append(uid)
                fol = followers.get(uid) if isinstance(followers.get(uid), dict) else {}
                staff_list.append(
                    {
                        "line_uid": uid,
                        "display_name": str(fol.get("display_name") or "").strip() or uid,
                        "role": shop_role,
                        "can_manage_shop": True,
                        "notify_orders": True if notify_uids_override is None else (uid in notify_uids_override),
                        "is_trust_investor": False,
                        "source": "CHARTER",
                        "picture_url": str(fol.get("picture_url") or "").strip(),
                    }
                )

        if notify_uids_override is not None:
            shop_notify = [u for u in shop_allowed if u in set(notify_uids_override)]
        else:
            shop_notify = list(shop_allowed)

        payload: Dict[str, Any] = {
            "actor_line_uid": actor_uid,
            "actor_uid": actor_uid,
            "actor_name": actor_name,
            "staff_roles": staff_roles,
            "shop_allowed_admin_uids": shop_allowed,
            "shop_notify_uids": shop_notify,
            "revoked_uids": revoked_uids,
            "trust_admin_uids": trust_admins,
            "staff_list": staff_list,
        }
        if remove_staff_uid:
            payload["remove_staff_uid"] = remove_staff_uid
        return payload

    async def _sync_downstream(
        self,
        sync_payload: Dict[str, Any],
        *,
        shop_transport: Any = None,
        summary_th: str = "อัปเดตสิทธิ์จาก Admin Charter",
    ) -> Dict[str, Any]:
        shop_api_ok = False
        shop_db_ok = False
        trust_db_ok = False

        # 1) Try a14s-shop :8095 internal API
        should_call_api = (shop_transport is not None) or (not os.environ.get("PYTEST_CURRENT_TEST"))
        if should_call_api and self._shop_internal_url:
            api_body = {
                k: v
                for k, v in sync_payload.items()
                if k not in ("trust_admin_uids", "staff_list")
            }
            client_kwargs: Dict[str, Any] = {"timeout": 5.0}
            if shop_transport is not None:
                client_kwargs["transport"] = shop_transport
            try:
                async with httpx.AsyncClient(**client_kwargs) as client:
                    resp = await client.post(
                        f"{self._shop_internal_url}/api/internal/governance/settings",
                        headers=self._shop_internal_headers(),
                        json=api_body,
                    )
                if resp.status_code == 200:
                    shop_api_ok = True
            except Exception as exc:
                logger.debug("[AdminCharter] Shop :8095 governance sync fallback: %s", exc)

        # 2) SQLite fallback for a14s-shop
        if not shop_api_ok and self._can_use_db(self._shop_db_path):
            shop_db_ok = self._sync_shop_sqlite(sync_payload, summary_th=summary_th)

        # 3) SQLite sync for a14s-trust
        if self._can_use_db(self._trust_db_path):
            trust_db_ok = self._sync_trust_sqlite(sync_payload, summary_th=summary_th)

        return {
            "shop_api_synced": shop_api_ok,
            "shop_db_synced": shop_db_ok,
            "trust_db_synced": trust_db_ok,
        }

    def _sync_shop_sqlite(self, sync_payload: Dict[str, Any], *, summary_th: str) -> bool:
        now = _now_iso()
        conn = sqlite3.connect(str(self._shop_db_path), timeout=5.0)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS shop_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            pairs = {
                "shop_allowed_admin_uids_json": json.dumps(sync_payload["shop_allowed_admin_uids"], ensure_ascii=False),
                "shop_notify_uids_json": json.dumps(sync_payload["shop_notify_uids"], ensure_ascii=False),
                "revoked_uids_json": json.dumps(sync_payload["revoked_uids"], ensure_ascii=False),
            }
            for k, v in pairs.items():
                conn.execute(
                    "INSERT OR REPLACE INTO shop_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (k, v, now),
                )

            tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "shop_staff" in tables:
                remove_uid = str(sync_payload.get("remove_staff_uid") or "").strip()
                if remove_uid:
                    conn.execute("DELETE FROM shop_staff WHERE line_uid = ? AND role != 'OWNER'", (remove_uid,))

                staff_roles = sync_payload.get("staff_roles") or {}
                staff_by_uid = {s["line_uid"]: s for s in (sync_payload.get("staff_list") or [])}
                s_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(shop_staff)").fetchall()}
                has_pic = "picture_url" in s_cols

                for uid, role in staff_roles.items():
                    if role == "NONE":
                        conn.execute(
                            "UPDATE shop_staff SET can_manage_shop = 0, notify_orders = 0, updated_at = ? WHERE line_uid = ? AND role != 'OWNER'",
                            (now, uid),
                        )
                    elif uid in staff_by_uid:
                        st = staff_by_uid[uid]
                        eff_role = st["role"]
                        try:
                            if has_pic:
                                conn.execute(
                                    """
                                    INSERT OR REPLACE INTO shop_staff (
                                        line_uid, display_name, role, can_manage_shop, notify_orders,
                                        is_trust_investor, source, picture_url, updated_at
                                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                                    """,
                                    (
                                        uid,
                                        st["display_name"],
                                        eff_role,
                                        1 if st["can_manage_shop"] else 0,
                                        1 if st["notify_orders"] else 0,
                                        0,
                                        "MANUAL",
                                        st.get("picture_url") or "",
                                        now,
                                    ),
                                )
                            else:
                                conn.execute(
                                    """
                                    INSERT OR REPLACE INTO shop_staff (
                                        line_uid, display_name, role, can_manage_shop, notify_orders,
                                        is_trust_investor, source, updated_at
                                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                                    """,
                                    (
                                        uid,
                                        st["display_name"],
                                        eff_role,
                                        1 if st["can_manage_shop"] else 0,
                                        1 if st["notify_orders"] else 0,
                                        0,
                                        "MANUAL",
                                        now,
                                    ),
                                )
                        except sqlite3.IntegrityError:
                            # Pre-migration SQLite CHECK constraint fallback
                            conn.execute(
                                "UPDATE shop_staff SET can_manage_shop = ?, notify_orders = ?, updated_at = ? WHERE line_uid = ?",
                                (1 if st["can_manage_shop"] else 0, 1 if st["notify_orders"] else 0, now, uid),
                            )

            if "shop_audit_logs" in tables:
                a_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(shop_audit_logs)").fetchall()}
                if {"audit_id", "actor_line_uid", "actor_name", "actor_role", "action", "summary_th", "created_at"}.issubset(a_cols):
                    if "surface" in a_cols and "method_path" in a_cols and "ip_address" in a_cols:
                        conn.execute(
                            """
                            INSERT INTO shop_audit_logs (
                                audit_id, actor_line_uid, actor_name, actor_role, surface,
                                action, method_path, summary_th, ip_address, created_at
                            ) VALUES (?, ?, ?, 'OWNER', 'MINIAPP_GOVERNANCE', 'CHARTER_SYNC', 'admin_charter', ?, '', ?)
                            """,
                            (f"SAUD-{uuid.uuid4().hex[:12]}", sync_payload["actor_uid"], sync_payload["actor_name"], summary_th[:500], now),
                        )
            conn.execute("COMMIT")
            return True
        except Exception as exc:
            conn.execute("ROLLBACK")
            logger.warning("[AdminCharter] Shop SQLite sync failed: %s", exc)
            return False
        finally:
            conn.close()

    def _sync_trust_sqlite(self, sync_payload: Dict[str, Any], *, summary_th: str) -> bool:
        now = _now_iso()
        conn = sqlite3.connect(str(self._trust_db_path), timeout=5.0)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS system_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            pairs = {
                "revoked_uids_json": json.dumps(sync_payload["revoked_uids"], ensure_ascii=False),
                "trust_admin_uids_json": json.dumps(sync_payload["trust_admin_uids"], ensure_ascii=False),
                "shop_allowed_admin_uids_json": json.dumps(sync_payload["shop_allowed_admin_uids"], ensure_ascii=False),
                "shop_notify_uids_json": json.dumps(sync_payload["shop_notify_uids"], ensure_ascii=False),
            }
            for k, v in pairs.items():
                conn.execute(
                    "INSERT OR REPLACE INTO system_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (k, v, now),
                )

            tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "admin_audit_logs" in tables:
                conn.execute(
                    """
                    INSERT INTO admin_audit_logs (
                        audit_id, actor_line_uid, actor_name, actor_role, surface,
                        action, method_path, summary_th, ip_address, created_at
                    ) VALUES (?, ?, ?, 'OWNER', 'MINIAPP_GOVERNANCE', 'CHARTER_SYNC', 'admin_charter', ?, '', ?)
                    """,
                    (
                        f"AUD-{uuid.uuid4().hex[:12]}",
                        sync_payload["actor_uid"],
                        sync_payload["actor_name"],
                        summary_th[:500],
                        now,
                    ),
                )
            conn.execute("COMMIT")
            return True
        except Exception as exc:
            conn.execute("ROLLBACK")
            logger.warning("[AdminCharter] Trust SQLite sync failed: %s", exc)
            return False
        finally:
            conn.close()

    async def _link_member_rich_menu(self, uid: str, target_key: str) -> bool:
        try:
            from app.services.line_cli.rich_menu import LineRichMenuService, read_rich_menu_registry

            reg = read_rich_menu_registry(registry_path=self._registry_path)
            menu_id = str(reg.get(target_key) or "").strip()
            svc = LineRichMenuService()
            if menu_id:
                return bool(await svc.link_rich_menu_to_user(uid, menu_id))
            if target_key == "locked_default_id":
                return bool(await svc.unlink_rich_menu_from_user(uid))
            return False
        except Exception as exc:
            logger.debug("[AdminCharter] Rich Menu link (%s -> %s) skipped: %s", uid, target_key, exc)
            return False

    # ------------------------------------------------------------------
    # Role Updates, 5-Layer Safe Offboarding & Restore
    # ------------------------------------------------------------------

    async def set_member_roles(
        self,
        line_uid: str,
        *,
        trade: Optional[str] = None,
        trust: Optional[str] = None,
        shop: Optional[str] = None,
        actor_uid: str = "OWNER",
        actor_name: str = "Owner",
        display_name: Optional[str] = None,
        sync_targets: bool = True,
        shop_transport: Any = None,
    ) -> Dict[str, Any]:
        uid = str(line_uid or "").strip()
        if not uid or not _UID_RE.match(uid):
            raise ValueError("รูปแบบ LINE UID ไม่ถูกต้อง")

        with self._lock:
            state = self.ensure_seeded()
            owner_uid = self._resolve_owner_uid(state)
            is_owner = bool(owner_uid and uid == owner_uid)
            asg = self._ensure_assignment(state, uid, is_owner=is_owner)
            if asg["status"] == "REVOKED":
                raise ValueError("ผู้ใช้นี้ถูกถอดสิทธิ์อยู่ กรุณากดกู้คืนสิทธิ์ (Restore) ก่อนกำหนดบทบาท")

            cur_roles = dict(asg["roles"])
            next_roles = dict(cur_roles)

            if trade is not None:
                t_val = str(trade).strip().upper()
                if t_val not in VALID_TRADE_ROLES:
                    raise ValueError(f"Invalid trade role: {trade}")
                if is_owner and t_val != "OWNER":
                    raise ValueError("ไม่สามารถถอดสิทธิ์ Owner ของเจ้าของระบบได้")
                if not is_owner and t_val == "OWNER":
                    raise ValueError("สิทธิ์ Trade OWNER สงวนไว้สำหรับเจ้าของระบบเท่านั้น")
                next_roles["trade"] = t_val

            if trust is not None:
                tr_val = str(trust).strip().upper()
                if tr_val not in VALID_TRUST_ROLES:
                    raise ValueError(f"Invalid trust role: {trust}")
                if is_owner and tr_val != "OWNER":
                    raise ValueError("ไม่สามารถลดสิทธิ์ Trust ของเจ้าของระบบได้")
                if not is_owner and tr_val == "OWNER":
                    raise ValueError("สิทธิ์ Trust OWNER สงวนไว้สำหรับเจ้าของระบบเท่านั้น")
                next_roles["trust"] = tr_val

            if shop is not None:
                sh_val = str(shop).strip().upper()
                if sh_val not in VALID_SHOP_ROLES:
                    raise ValueError(f"Invalid shop role: {shop}")
                if is_owner and sh_val != "OWNER":
                    raise ValueError("ไม่สามารถลดสิทธิ์ Shop ของเจ้าของระบบได้")
                if not is_owner and sh_val == "OWNER":
                    raise ValueError("สิทธิ์ Shop OWNER สงวนไว้สำหรับเจ้าของระบบเท่านั้น")
                next_roles["shop"] = sh_val

            now = _now_iso()
            asg["roles"] = next_roles
            asg["updated_at"] = now

            if display_name is not None and str(display_name).strip():
                fol = state.setdefault("followers", {}).get(uid)
                if isinstance(fol, dict):
                    fol["display_name"] = str(display_name).strip()[:120]

            self._append_audit(
                state,
                actor_uid=actor_uid,
                actor_name=actor_name,
                target_uid=uid,
                action="ROLE_UPDATE",
                details={"before": cur_roles, "after": next_roles},
            )
            self._save(state)

            sync_payload = self._build_downstream_sync_payload(
                state,
                actor_uid=actor_uid,
                actor_name=actor_name,
            )

        sync_res = {}
        if sync_targets:
            sync_res = await self._sync_downstream(
                sync_payload,
                shop_transport=shop_transport,
                summary_th=f"กำหนดบทบาท {uid[-6:]}: Shop={next_roles['shop']}, Trust={next_roles['trust']}",
            )
            if not is_owner:
                if next_roles["shop"] in ("SHOP_MANAGER", "SHOP_OPERATOR"):
                    await self._link_member_rich_menu(uid, "sister_shop_id")
                else:
                    await self._link_member_rich_menu(uid, "locked_default_id")

        return {
            "ok": True,
            "line_uid": uid,
            "roles": next_roles,
            "sync": sync_res,
        }

    async def offboard_member(
        self,
        line_uid: str,
        actor_uid: str,
        actor_name: str,
        reason: str = "",
        *,
        shop_transport: Any = None,
        rich_menu_service: Any = None,
    ) -> Dict[str, Any]:
        """Execute 5-layer Safe Offboarding for an admin/staff UID."""
        uid = str(line_uid or "").strip()
        if not uid:
            raise ValueError("กรุณาระบุ LINE UID")

        with self._lock:
            state = self.ensure_seeded()
            owner_uid = self._resolve_owner_uid(state)
            if owner_uid and uid == owner_uid:
                raise ValueError("ไม่สามารถถอดสิทธิ์เจ้าของระบบ (Owner) ได้")

            asg = self._ensure_assignment(state, uid, is_owner=False)
            if asg.get("roles", {}).get("trade") == "OWNER":
                raise ValueError("ไม่สามารถถอดสิทธิ์เจ้าของระบบ (Owner) ได้")

            now = _now_iso()
            rev_epoch = int(time.time())
            prev_roles = dict(asg["roles"])

            # Layer 1: Clear all roles, mark REVOKED, bump session_version, set revoked_epoch
            asg["roles"] = {"trade": "NONE", "trust": "NONE", "shop": "NONE"}
            asg["status"] = "REVOKED"
            asg["revoked_at"] = now
            asg["revoked_epoch"] = rev_epoch
            asg["revoked_by"] = str(actor_uid or "OWNER").strip()
            asg["revoke_reason"] = str(reason or "").strip()[:300]
            asg["session_version"] = int(asg.get("session_version") or 1) + 1
            asg["updated_at"] = now

            self._append_audit(
                state,
                actor_uid=actor_uid,
                actor_name=actor_name,
                target_uid=uid,
                action="MEMBER_OFFBOARD",
                details={
                    "previous_roles": prev_roles,
                    "revoked_epoch": rev_epoch,
                    "reason": asg["revoke_reason"],
                },
            )
            self._save(state)
            sync_payload = self._build_downstream_sync_payload(
                state,
                actor_uid=actor_uid,
                actor_name=actor_name,
                remove_staff_uid=uid,
            )

        roles_cleared = True
        broadcast_excluded = True
        sessions_revoked = True

        # Layer 2: Link locked_default Rich Menu on @678clhio
        rich_menu_locked = False
        try:
            from app.services.line_cli.rich_menu import LineRichMenuService, read_rich_menu_registry

            reg = read_rich_menu_registry(registry_path=self._registry_path)
            locked_id = str(reg.get("locked_default_id") or "").strip()
            svc = rich_menu_service or LineRichMenuService()
            if locked_id:
                rich_menu_locked = bool(await svc.link_rich_menu_to_user(uid, locked_id))
            else:
                rich_menu_locked = bool(await svc.unlink_rich_menu_from_user(uid))
        except Exception as exc:
            logger.debug("[AdminCharter] Rich menu lock skipped for %s: %s", uid, exc)
            rich_menu_locked = False

        # Layer 3: Invoke all registered offboard hooks (purges PWA Web Push subscriptions)
        push_purged = False
        hooks = list(self._offboard_hooks)
        if hooks:
            hook_ok = True
            for fn in hooks:
                try:
                    res = fn(uid)
                    if inspect.isawaitable(res):
                        await res
                except Exception as exc:
                    logger.warning("[AdminCharter] Offboard hook %s failed for %s: %s", fn, uid, exc)
                    hook_ok = False
            push_purged = hook_ok

        # Layer 4: Sync cleared shop role + revoked_uids map to a14s-shop & a14s-trust
        sync_res = await self._sync_downstream(
            sync_payload,
            shop_transport=shop_transport,
            summary_th=f"ถอดสิทธิ์ (5-Layer Offboard) {uid[-6:]}: {reason or 'ไม่ระบุเหตุผล'}",
        )

        checklist = {
            "roles_cleared": roles_cleared,
            "rich_menu_locked": rich_menu_locked,
            "push_purged": push_purged,
            "sessions_revoked": sessions_revoked,
            "broadcast_excluded": broadcast_excluded,
        }
        return {
            "ok": True,
            "line_uid": uid,
            "status": "REVOKED",
            "revoked_epoch": rev_epoch,
            "checklist": checklist,
            "sync": sync_res,
        }

    async def restore_member(
        self,
        line_uid: str,
        actor_uid: str,
        actor_name: str,
        *,
        shop_transport: Any = None,
    ) -> Dict[str, Any]:
        """Restore a REVOKED member ONLY if still following @678clhio OA (roles stay NONE until assigned)."""
        uid = str(line_uid or "").strip()
        if not uid:
            raise ValueError("กรุณาระบุ LINE UID")

        with self._lock:
            state = self.ensure_seeded()
            fol = state.get("followers", {}).get(uid)
            if not isinstance(fol, dict) or not bool(fol.get("is_following")):
                raise ValueError(
                    "ไม่สามารถกู้คืนสิทธิ์ได้ เนื่องจากผู้ใช้นี้ไม่ได้ติดตาม LINE OA RichMeWell Admin (@678clhio) อยู่"
                )
            asg = self._ensure_assignment(state, uid, is_owner=False)
            now = _now_iso()
            asg["status"] = "ACTIVE"
            asg["roles"] = {"trade": "NONE", "trust": "NONE", "shop": "NONE"}
            asg["updated_at"] = now
            # Keep revoked_epoch so pre-offboard tokens (iat < revoked_epoch) remain invalid!
            self._append_audit(
                state,
                actor_uid=actor_uid,
                actor_name=actor_name,
                target_uid=uid,
                action="MEMBER_RESTORE",
                details={"revoked_epoch_cutoff": int(asg.get("revoked_epoch") or 0)},
            )
            self._save(state)
            sync_payload = self._build_downstream_sync_payload(
                state,
                actor_uid=actor_uid,
                actor_name=actor_name,
            )

        sync_res = await self._sync_downstream(
            sync_payload,
            shop_transport=shop_transport,
            summary_th=f"กู้คืนสถานะสมาชิก {uid[-6:]} (บทบาทเริ่มต้น NONE)",
        )
        return {
            "ok": True,
            "line_uid": uid,
            "status": "ACTIVE",
            "roles": {"trade": "NONE", "trust": "NONE", "shop": "NONE"},
            "sync": sync_res,
        }

    # ------------------------------------------------------------------
    # Owner Team Broadcast via Admin Pool (@678clhio -> @177ltsrq failover)
    # ------------------------------------------------------------------

    def preview_team_broadcast(
        self,
        *,
        audience: str = "all_admins",
        target_uids: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Compute exact recipient vs skipped counts without sending messages."""
        state = self.ensure_seeded()
        followers = state.get("followers") or {}
        assignments = state.get("assignments") or {}
        owner_uid = self._resolve_owner_uid(state)
        aud = str(audience or "all_admins").strip().lower()

        candidates: List[str] = []
        explicit_targets = [str(u).strip() for u in (target_uids or []) if str(u or "").strip()]

        if aud in ("custom", "selected"):
            candidates = list(dict.fromkeys(explicit_targets))
        else:
            all_known = list(dict.fromkeys(([owner_uid] if owner_uid else []) + list(assignments.keys()) + list(followers.keys())))
            if explicit_targets:
                candidates = list(dict.fromkeys(explicit_targets))
            else:
                for uid in all_known:
                    asg = assignments.get(uid) or {}
                    status_val = str(asg.get("status") or "ACTIVE").upper()
                    is_own = bool(owner_uid and uid == owner_uid)
                    roles = _normalize_roles(asg.get("roles"), is_owner=is_own)
                    if status_val == "REVOKED":
                        candidates.append(uid)
                        continue
                    if aud in ("all_admins", "all"):
                        if any(r != "NONE" for r in roles.values()):
                            candidates.append(uid)
                    elif aud in ("shop_team", "shop"):
                        if roles["shop"] in ("OWNER", "SHOP_MANAGER", "SHOP_OPERATOR"):
                            candidates.append(uid)
                    elif aud in ("trust_team", "trust"):
                        if roles["trust"] in ("OWNER", "TRUST_ADMIN"):
                            candidates.append(uid)

        recipients: List[str] = []
        skipped_revoked: List[str] = []
        skipped_unfollowed: List[str] = []
        skipped_no_role: List[str] = []

        for uid in candidates:
            asg = assignments.get(uid) or {}
            fol = followers.get(uid) or {}
            is_own = bool(owner_uid and uid == owner_uid)
            status_val = "ACTIVE" if is_own else str(asg.get("status") or "ACTIVE").upper()
            roles = _normalize_roles(asg.get("roles"), is_owner=is_own)
            is_following = bool(fol.get("is_following", True if is_own else False))

            if status_val == "REVOKED":
                skipped_revoked.append(uid)
                continue
            if not is_following:
                skipped_unfollowed.append(uid)
                continue
            if aud in ("shop_team", "shop") and roles["shop"] not in ("OWNER", "SHOP_MANAGER", "SHOP_OPERATOR"):
                skipped_no_role.append(uid)
                continue
            if aud in ("trust_team", "trust") and roles["trust"] not in ("OWNER", "TRUST_ADMIN"):
                skipped_no_role.append(uid)
                continue
            if aud in ("all_admins", "all") and not any(r != "NONE" for r in roles.values()):
                skipped_no_role.append(uid)
                continue
            recipients.append(uid)

        return {
            "audience": aud,
            "recipients": recipients,
            "recipient_count": len(recipients),
            "skipped_revoked": len(skipped_revoked),
            "skipped_unfollowed": len(skipped_unfollowed),
            "skipped_no_role": len(skipped_no_role),
        }

    def _resolve_admin_pool_tokens(self, *, allow_mock_for_transport: bool = False) -> List[Dict[str, str]]:
        out: List[Dict[str, str]] = []
        pri_tok = (getattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", None) or "").strip()
        bak_tok = (getattr(settings, "LINE_NOTIFY_CHANNEL_ACCESS_TOKEN", None) or "").strip()
        if _is_usable_line_token(pri_tok) or (allow_mock_for_transport and pri_tok):
            out.append({"name": "a14s_admin", "token": pri_tok})
        if _is_usable_line_token(bak_tok) or (allow_mock_for_transport and bak_tok):
            out.append({"name": "homelab_alerts", "token": bak_tok})
        return out

    async def send_team_broadcast(
        self,
        title: str,
        body: str,
        audience: str = "all_admins",
        target_uids: Optional[Sequence[str]] = None,
        cta_url: str = "",
        actor_uid: str = "OWNER",
        *,
        cta_preset: str = "",
        actor_name: str = "Owner",
        transport: Any = None,
    ) -> Dict[str, Any]:
        """Send 1:1 LINE OA Admin Pool message ONLY to selected ACTIVE + is_following admins."""
        clean_title = str(title or "").strip()
        clean_body = str(body or "").strip()
        if not clean_title or not clean_body:
            raise ValueError("กรุณาระบุหัวข้อและข้อความที่ต้องการส่ง")

        resolved_cta = str(cta_url or "").strip()
        if not resolved_cta and str(cta_preset or "").strip().lower() == "install_pwa":
            base_url = (getattr(settings, "ALERTS_PUBLIC_BASE_URL", None) or "https://alerts.a14s.dev").strip().rstrip("/")
            resolved_cta = f"{base_url}/?openExternalBrowser=1"

        preview = self.preview_team_broadcast(audience=audience, target_uids=target_uids)
        recipients = preview["recipients"]
        skipped_revoked = preview["skipped_revoked"]
        skipped_unfollowed = preview["skipped_unfollowed"]

        if not recipients:
            return {
                "ok": True,
                "sent_count": 0,
                "skipped_revoked": skipped_revoked,
                "skipped_unfollowed": skipped_unfollowed,
                "quota_used_delta": 0,
                "cta_url": resolved_cta,
                "deliveries": [],
            }

        flex_msg = _build_broadcast_flex(clean_title, clean_body, cta_url=resolved_cta)
        sim_mode = bool(getattr(settings, "LINE_SIMULATION_MODE", False)) and transport is None
        pool = self._resolve_admin_pool_tokens(allow_mock_for_transport=(transport is not None))

        deliveries: List[Dict[str, Any]] = []
        sent_count = 0
        quota_used_delta = 0

        if sim_mode or not pool:
            for uid in recipients:
                deliveries.append(
                    {
                        "line_uid": uid,
                        "ok": True,
                        "channel": "simulation",
                        "simulated": True,
                    }
                )
                sent_count += 1
        else:
            client_kwargs: Dict[str, Any] = {"timeout": 10.0}
            if transport is not None:
                client_kwargs["transport"] = transport
            async with httpx.AsyncClient(**client_kwargs) as client:
                for uid in recipients:
                    pushed = False
                    ch_used = ""
                    last_err = ""
                    for ch in pool:
                        try:
                            resp = await client.post(
                                _LINE_PUSH_URL,
                                headers={
                                    "Authorization": f"Bearer {ch['token']}",
                                    "Content-Type": "application/json",
                                },
                                json={"to": uid, "messages": [flex_msg]},
                            )
                            if 200 <= resp.status_code < 300:
                                pushed = True
                                ch_used = ch["name"]
                                quota_used_delta += 1
                                break
                            last_err = f"HTTP {resp.status_code}"
                        except Exception as exc:
                            last_err = str(exc)
                    if pushed:
                        sent_count += 1
                    deliveries.append(
                        {
                            "line_uid": uid,
                            "ok": pushed,
                            "channel": ch_used or None,
                            "error": "" if pushed else last_err,
                        }
                    )

        with self._lock:
            state = self.ensure_seeded()
            self._append_audit(
                state,
                actor_uid=actor_uid,
                actor_name=actor_name,
                target_uid=",".join(recipients),
                action="TEAM_BROADCAST",
                details={
                    "audience": preview["audience"],
                    "title": clean_title,
                    "cta_preset": str(cta_preset or "").strip(),
                    "cta_url": resolved_cta,
                    "sent_count": sent_count,
                    "skipped_revoked": skipped_revoked,
                    "skipped_unfollowed": skipped_unfollowed,
                    "quota_used_delta": quota_used_delta,
                },
            )
            self._save(state)

        return {
            "ok": sent_count > 0 or not recipients,
            "sent_count": sent_count,
            "skipped_revoked": skipped_revoked,
            "skipped_unfollowed": skipped_unfollowed,
            "quota_used_delta": quota_used_delta,
            "cta_url": resolved_cta,
            "deliveries": deliveries,
        }


# Singleton & Module-level Contract Exports
admin_charter = AdminCharterStore()


def get_authorized_rooms(line_uid: str) -> List[str]:
    return admin_charter.get_authorized_rooms(line_uid)


def is_session_valid(line_uid: str, issued_at_ts: int) -> bool:
    return admin_charter.is_session_valid(line_uid, issued_at_ts)


def is_revoked(line_uid: str) -> bool:
    return admin_charter.is_revoked(line_uid)


def list_room_recipient_uids(room: str) -> List[str]:
    return admin_charter.list_room_recipient_uids(room)


def register_offboard_hook(fn: Callable[[str], Any]) -> None:
    admin_charter.register_offboard_hook(fn)
