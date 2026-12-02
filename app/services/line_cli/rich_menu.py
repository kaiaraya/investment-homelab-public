"""
LINE Rich Menu Definitions and Management for InvestmentHomelab (2-Tab Clean Minimal 4-Slot).

Provides:
1. 2-Tab Switchable Rich Menu Specification (2500x1686):
   - Top Tab Bar (y=0..220): Main (homelab-tab-main) | More (homelab-tab-more)
   - Tab 1 (Main):
     - Row 1 (full-width hero, y=220..953): Manage Portfolio (+ latest EOD summary & View CTA) -> MiniApp
     - Row 2 Left (y=953..1686): Workflow -> Daily/Weekly Workflow
     - Row 2 Center (y=953..1686): Agentic -> Remote Antigravity
     - Row 2 Right (y=953..1686): Reserved empty slot
   - Tab 2 (More):
     - Same 4-slot clean layout kept empty for future expansion.
2. API management: create, upload image, rich menu alias upsert, set default, list, delete,
   plus post-EOD auto-render & re-upload (0 push message quota).
3. Deep Emerald Hero + Light Ice-Mint Bottom Sheet HTML generator (per `1795344472693.jpg`).
"""

from datetime import date
import html as _html
import json
import math
from pathlib import Path
from typing import Dict, Any, List, Optional
import os
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import httpx
import logging
from app.core.config import settings

logger = logging.getLogger(__name__)

RICH_MENU_WIDTH = 2500
RICH_MENU_HEIGHT = 1686
RICH_MENU_TAB_BAR_HEIGHT = 220
RICH_MENU_ALIAS_MAIN = "homelab-tab-main"
RICH_MENU_ALIAS_MORE = "homelab-tab-more"
RICH_MENU_ALIAS_SHOP = "homelab-tab-shop"
RICH_MENU_ALIAS_ACCESS = "homelab-tab-access"
DEFAULT_SHOP_STORE_NAME = "RichMeWell Shop"
DEFAULT_DAILY_MOBILE_URI = "https://home-lab.tail56b273.ts.net/daily.html"
DEFAULT_TRUST_ADMIN_URI = "https://home-lab.tail56b273.ts.net:8490/"
DEFAULT_TRUST_ROUTINE_URI = "https://home-lab.tail56b273.ts.net:8490/#routine"
DEFAULT_TRUST_ADMIN_GUIDE_URI = "https://home-lab.tail56b273.ts.net:8490/docs/admin-guide.pdf"
DEFAULT_TRUST_GOV_URI = "https://home-lab.tail56b273.ts.net:8490/#system"
DEFAULT_SHOP_ADMIN_URI = "https://home-lab.tail56b273.ts.net:8495/"
DEFAULT_SHOP_BROADCAST_URI = "https://home-lab.tail56b273.ts.net:8495/?tab=broadcast"
DEFAULT_SHOP_ORDERS_URI = "https://home-lab.tail56b273.ts.net:8495/?tab=orders"
DEFAULT_SHOP_SETTINGS_URI = "https://home-lab.tail56b273.ts.net:8495/?tab=settings"
DEFAULT_LINE_OA_CHAT_URI = "https://chat.line.biz/?openExternalBrowser=1"
DEFAULT_OWNER_UID = os.environ.get("TRUST_OWNER_ADMIN_UID", "").strip()
DEFAULT_SISTER_UID = os.environ.get("SHOP_SISTER_ADMIN_UID", "").strip()
DEFAULT_REGISTRY_PATH = Path("data/rich_menu_registry.json")
SHOP_ADMIN_INTERNAL_URL = os.environ.get("SHOP_ADMIN_INTERNAL_URL", "http://127.0.0.1:8095").rstrip("/")
_DEFAULT_SHOP_DB_PATH_CONST = Path("/home/araya-sawasdichai/Documents/antigravity/a14s-shop/data/a14s_shop.db")
_DEFAULT_TRUST_DB_PATH_CONST = Path("/home/araya-sawasdichai/Documents/antigravity/a14s-trust/data/a14s_trust.db")
SHOP_DB_DEFAULT_PATH = _DEFAULT_SHOP_DB_PATH_CONST
SHOP_ENV_DEFAULT_PATH = Path("/home/araya-sawasdichai/Documents/antigravity/a14s-shop/.env")
TRUST_DB_DEFAULT_PATH = _DEFAULT_TRUST_DB_PATH_CONST
_SHOP_INTERNAL_ALLOW_IN_PYTEST = False
_THAI_MONTHS_SHORT = (
    "",
    "ม.ค.",
    "ก.พ.",
    "มี.ค.",
    "เม.ย.",
    "พ.ค.",
    "มิ.ย.",
    "ก.ค.",
    "ส.ค.",
    "ก.ย.",
    "ต.ค.",
    "พ.ย.",
    "ธ.ค.",
)


def _with_external_browser(uri: str) -> str:
    """Append openExternalBrowser=1 cleanly without duplicating or dropping query params."""
    clean = (uri or "").strip()
    if not clean:
        return ""
    parts = urlsplit(clean)
    query_items = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "openExternalBrowser"]
    query_items.append(("openExternalBrowser", "1"))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query_items), parts.fragment))


def _antigravity_uri(antigravity_uri: Optional[str] = None) -> Optional[str]:
    """Resolve Remote Antigravity URL (local .env / explicit arg) forced into external browser."""
    if antigravity_uri is not None:
        clean = antigravity_uri.strip()
        return _with_external_browser(clean) if clean else None
    raw = (
        os.environ.get("HOMELAB_ANTIGRAVITY_URL", "").strip()
        or (getattr(settings, "HOMELAB_ANTIGRAVITY_URL", None) or "").strip()
    )
    return _with_external_browser(raw) if raw else None


def _miniapp_root_uri(liff_id: Optional[str] = None) -> str:
    lid = (liff_id if liff_id is not None else getattr(settings, "LIFF_ID", None) or "").strip()
    if lid:
        base = (getattr(settings, "MINIAPP_PUBLIC_BASE_URL", None) or "https://miniapp.line.me").rstrip("/")
        return f"{base}/{lid}"
    return "https://line.a14s.dev/miniapp/"


def _daily_mobile_uri(daily_uri: Optional[str] = None) -> str:
    """Resolve the Tailscale Mobile Daily Workflow URL from explicit arg, env, or default."""
    if daily_uri is not None and daily_uri.strip():
        return daily_uri.strip()
    return os.environ.get("HOMELAB_DAILY_MOBILE_URL", "").strip() or DEFAULT_DAILY_MOBILE_URI


def _trust_admin_uri(trust_admin_uri: Optional[str] = None) -> str:
    """Resolve Trust Admin Console URL forced into external browser for Tailscale access."""
    raw = (
        trust_admin_uri.strip()
        if trust_admin_uri is not None and trust_admin_uri.strip()
        else (os.environ.get("HOMELAB_TRUST_ADMIN_URL", "").strip() or DEFAULT_TRUST_ADMIN_URI)
    )
    return _with_external_browser(raw)


def _trust_routine_uri(trust_routine_uri: Optional[str] = None) -> str:
    """Resolve Trust Fund Routine URL forced into external browser (#routine anchor)."""
    raw = (
        trust_routine_uri.strip()
        if trust_routine_uri is not None and trust_routine_uri.strip()
        else (os.environ.get("HOMELAB_TRUST_ROUTINE_URL", "").strip() or DEFAULT_TRUST_ROUTINE_URI)
    )
    return _with_external_browser(raw)


def _trust_admin_guide_uri(trust_admin_guide_uri: Optional[str] = None) -> str:
    """Resolve Trust Admin Guide PDF URL forced into external browser for Tailscale PDF viewer."""
    raw = (
        trust_admin_guide_uri.strip()
        if trust_admin_guide_uri is not None and trust_admin_guide_uri.strip()
        else (os.environ.get("HOMELAB_TRUST_ADMIN_GUIDE_URL", "").strip() or DEFAULT_TRUST_ADMIN_GUIDE_URI)
    )
    return _with_external_browser(raw)


def _miniapp_tab_uri(
    liff_id: Optional[str] = None,
    tab: str = "governance",
    *,
    biz: Optional[str] = None,
) -> str:
    root = _miniapp_root_uri(liff_id=liff_id)
    sep = "&" if "?" in root else "?"
    uri = f"{root}{sep}tab={tab}"
    if biz:
        uri = f"{uri}&biz={biz}"
    return uri


def _shop_admin_uri(shop_admin_uri: Optional[str] = None, *, tab: Optional[str] = None) -> str:
    raw = (
        shop_admin_uri.strip()
        if shop_admin_uri is not None and shop_admin_uri.strip()
        else (os.environ.get("HOMELAB_SHOP_ADMIN_URL", "").strip() or DEFAULT_SHOP_ADMIN_URI)
    )
    if tab:
        parts = urlsplit(raw)
        q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "tab"]
        q.append(("tab", tab))
        raw = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), parts.fragment))
    return _with_external_browser(raw)


def _trust_section_uri(trust_admin_uri: Optional[str], section: str) -> str:
    """Resolve Trust Admin Console URL with both ?tab=<section> and #<section> (Android LINE safe)."""
    raw = (
        trust_admin_uri.strip()
        if trust_admin_uri is not None and trust_admin_uri.strip()
        else (os.environ.get("HOMELAB_TRUST_ADMIN_URL", "").strip() or DEFAULT_TRUST_ADMIN_URI)
    )
    parts = urlsplit(raw)
    q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "tab"]
    q.append(("tab", section))
    with_tab = urlunsplit((parts.scheme, parts.netloc, parts.path or "/", urlencode(q), section))
    return _with_external_browser(with_tab)


def _trust_members_uri(trust_admin_uri: Optional[str] = None) -> str:
    """Resolve Trust Admin Members section URL forced into external browser."""
    return _trust_section_uri(trust_admin_uri, "members")


def _trust_accounting_uri(trust_admin_uri: Optional[str] = None) -> str:
    """Resolve Trust Admin Accounting section URL forced into external browser."""
    return _trust_section_uri(trust_admin_uri, "accounting")


def _read_dotenv_key(env_path: Path, key: str) -> str:
    if not env_path.is_file():
        return ""
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k.startswith("export "):
                k = k[len("export "):].strip()
            if k == key:
                return v.strip().strip('"').strip("'")
    except OSError:
        return ""
    return ""


def _fetch_shop_governance_state_sync(
    *,
    timeout: float = 1.5,
    transport: Any = None,
) -> Optional[Dict[str, Any]]:
    """Fetch Shop governance state from a14s-shop loopback internal API (:8095)."""
    in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
    if in_pytest and transport is None and not _SHOP_INTERNAL_ALLOW_IN_PYTEST:
        return None
    base_url = (SHOP_ADMIN_INTERNAL_URL or "").strip().rstrip("/")
    if not base_url:
        return None
    bearer = _read_dotenv_key(SHOP_ENV_DEFAULT_PATH, "ADMIN_BEARER_TOKEN")
    headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
    client_kwargs: Dict[str, Any] = {"timeout": timeout}
    if transport is not None:
        client_kwargs["transport"] = transport
    try:
        with httpx.Client(**client_kwargs) as client:
            resp = client.get(f"{base_url}/api/internal/governance/state", headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and isinstance(data.get("governance"), dict):
                    return data
    except Exception as exc:
        logger.debug("Fallback from a14s-shop internal governance API: %s", exc)
    return None


def _can_use_default_shop_db(trust_db_path: Optional[Path]) -> bool:
    """Avoid reading real production a14s_shop.db when a test explicitly points at a temp trust_db_path."""
    if trust_db_path is not None:
        return False
    if os.environ.get("PYTEST_CURRENT_TEST"):
        if TRUST_DB_DEFAULT_PATH != _DEFAULT_TRUST_DB_PATH_CONST and SHOP_DB_DEFAULT_PATH == _DEFAULT_SHOP_DB_PATH_CONST:
            return False
    return True


def _read_store_name_from_sqlite(db_file: Path, *, table: str) -> str:
    if not db_file.is_file():
        return ""
    try:
        import sqlite3

        conn = sqlite3.connect(str(db_file), timeout=5.0)
        try:
            row = conn.execute(
                f"SELECT value FROM {table} WHERE key = 'shop_store_name' LIMIT 1"
            ).fetchone()
            if row and str(row[0] or "").strip():
                return str(row[0]).strip()
        finally:
            conn.close()
    except Exception as exc:
        logger.debug("Fallback reading shop_store_name from %s (%s): %s", db_file, table, exc)
    return ""


def resolve_shop_store_name(
    trust_db_path: Optional[Path] = None,
    *,
    shop_db_path: Optional[Path] = None,
    transport: Any = None,
) -> str:
    """Read dynamic shop store name from a14s-shop (:8095 -> a14s_shop.db) with fallback to a14s_trust.db."""
    if shop_db_path is None and trust_db_path is None:
        state = _fetch_shop_governance_state_sync(transport=transport)
        if state:
            name = str((state.get("governance") or {}).get("shop_store_name") or "").strip()
            if name:
                return name

    if shop_db_path is not None:
        name = _read_store_name_from_sqlite(Path(shop_db_path), table="shop_settings")
        if name:
            return name
    elif _can_use_default_shop_db(trust_db_path):
        name = _read_store_name_from_sqlite(SHOP_DB_DEFAULT_PATH, table="shop_settings")
        if name:
            return name

    db_file = Path(trust_db_path) if trust_db_path else TRUST_DB_DEFAULT_PATH
    name = _read_store_name_from_sqlite(db_file, table="system_settings")
    if name:
        return name
    return DEFAULT_SHOP_STORE_NAME


def _safe_rich_menu_label(prefix: str, name: str, max_len: int = 20) -> str:
    """Enforce LINE Messaging API action.label <= max_len (default 20 chars)."""
    clean_name = (name or "").strip() or DEFAULT_SHOP_STORE_NAME
    combined = f"{prefix}{clean_name}".strip()
    if len(combined) <= max_len:
        return combined
    if len(clean_name) <= max_len:
        return clean_name
    return clean_name[: max(1, max_len - 1)].rstrip() + "…"


def _safe_chat_bar_text(name: str, max_len: int = 14) -> str:
    """Enforce LINE Messaging API chatBarText <= max_len (default 14 chars)."""
    clean = (name or "").strip() or DEFAULT_SHOP_STORE_NAME
    if len(clean) <= max_len:
        return clean
    return clean[: max(1, max_len - 1)].rstrip() + "…"


def _trust_gov_uri(trust_gov_uri: Optional[str] = None) -> str:
    raw = (
        trust_gov_uri.strip()
        if trust_gov_uri is not None and trust_gov_uri.strip()
        else DEFAULT_TRUST_GOV_URI
    )
    return _with_external_browser(raw)


def get_homelab_rich_menu_spec(
    liff_id: Optional[str] = None,
    daily_uri: Optional[str] = None,
    antigravity_uri: Optional[str] = None,
    tab: str = "main",
    trust_admin_uri: Optional[str] = None,
    trust_routine_uri: Optional[str] = None,
    trust_admin_guide_uri: Optional[str] = None,
    *,
    layout: str = "2tab",
    shop_admin_uri: Optional[str] = None,
    store_name: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Returns the LINE Rich Menu JSON schema (2500x1686).

    - Default `layout="2tab"` preserves the 2-Tab 4-Slot launcher for unit test compatibility.
    - `layout="3tab"` preserves the legacy Owner 3-Tab (`Trade | Trust | Shop`) suite.
    - `layout="4tab"` generates the Round 24 Owner 4-Tab (`Trade | Trust | Shop | Chapter`) suite.
    - `tab="sister_shop"` generates the Shop-Only single-screen launcher for Shop Managers.
    - `tab="locked_default"` generates a locked fallback menu for unauthorized friends.
    """
    raw_tab = str(tab or "main").strip().lower()
    raw_layout = str(layout or "2tab").strip().lower()
    tab_h = RICH_MENU_TAB_BAR_HEIGHT
    w1 = 833
    w2 = 834
    w3 = RICH_MENU_WIDTH - w1 - w2

    if raw_tab == "locked_default":
        return {
            "size": {"width": RICH_MENU_WIDTH, "height": RICH_MENU_HEIGHT},
            "selected": False,
            "name": "RichMeWell Admin Private System (Default)",
            "chatBarText": "RichMeWell",
            "areas": [
                {
                    "bounds": {"x": 0, "y": 0, "width": RICH_MENU_WIDTH, "height": RICH_MENU_HEIGHT},
                    "action": {
                        "type": "postback",
                        "label": "Private System",
                        "data": "richmenu=locked_default",
                    },
                }
            ],
        }

    if raw_tab == "sister_shop":
        full_row_h = RICH_MENU_HEIGHT // 2
        row2_y = full_row_h
        row2_h = RICH_MENU_HEIGHT - row2_y
        if raw_layout == "3tab" and store_name is None:
            sister_chat_bar = "RichMeWell"
            sister_hero_label = "Manage RichMeWell"
            tile1_label = "Broadcast"
            tile2_label = "Orders"
            tile3_label = "ตอบแชทลูกค้า"
            tile3_uri = DEFAULT_LINE_OA_CHAT_URI
        else:
            resolved_store = (
                store_name.strip()
                if store_name is not None and store_name.strip()
                else resolve_shop_store_name()
            )
            sister_chat_bar = _safe_chat_bar_text(resolved_store, 14)
            sister_hero_label = _safe_rich_menu_label("", resolved_store, 20)
            tile1_label = "บรอดแคสต์"
            tile2_label = "ออเดอร์ & สลิป"
            tile3_label = "ตั้งค่าร้าน & QR"
            tile3_uri = _shop_admin_uri(shop_admin_uri, tab="settings")
        return {
            "size": {"width": RICH_MENU_WIDTH, "height": RICH_MENU_HEIGHT},
            "selected": True,
            "name": "RichMeWell Admin Shop-Only (Sister)",
            "chatBarText": sister_chat_bar,
            "areas": [
                {
                    "bounds": {"x": 0, "y": 0, "width": RICH_MENU_WIDTH, "height": full_row_h},
                    "action": {
                        "type": "uri",
                        "label": sister_hero_label,
                        "uri": _shop_admin_uri(shop_admin_uri),
                    },
                },
                {
                    "bounds": {"x": 0, "y": row2_y, "width": w1, "height": row2_h},
                    "action": {
                        "type": "uri",
                        "label": tile1_label,
                        "uri": _shop_admin_uri(shop_admin_uri, tab="broadcast"),
                    },
                },
                {
                    "bounds": {"x": w1, "y": row2_y, "width": w2, "height": row2_h},
                    "action": {
                        "type": "uri",
                        "label": tile2_label,
                        "uri": _shop_admin_uri(shop_admin_uri, tab="orders"),
                    },
                },
                {
                    "bounds": {"x": w1 + w2, "y": row2_y, "width": w3, "height": row2_h},
                    "action": {
                        "type": "uri",
                        "label": tile3_label,
                        "uri": tile3_uri,
                    },
                },
            ],
        }

    if raw_layout == "4tab":
        clean_tab = raw_tab if raw_tab in ("main", "more", "shop", "access") else "main"
        resolved_store = (
            store_name.strip()
            if store_name is not None and store_name.strip()
            else resolve_shop_store_name()
        )
        row_h = (RICH_MENU_HEIGHT - tab_h) // 2
        row2_y = tab_h + row_h
        row2_h = RICH_MENU_HEIGHT - row2_y
        q_w = RICH_MENU_WIDTH // 4  # 625px exact x 4 = 2500px
        half_w = RICH_MENU_WIDTH // 2  # 1250px exact x 2 = 2500px
        areas_4t: List[Dict[str, Any]] = [
            {
                "bounds": {"x": 0, "y": 0, "width": q_w, "height": tab_h},
                "action": {
                    "type": "richmenuswitch",
                    "richMenuAliasId": RICH_MENU_ALIAS_MAIN,
                    "data": "richmenu=tab-main",
                },
            },
            {
                "bounds": {"x": q_w, "y": 0, "width": q_w, "height": tab_h},
                "action": {
                    "type": "richmenuswitch",
                    "richMenuAliasId": RICH_MENU_ALIAS_MORE,
                    "data": "richmenu=tab-more",
                },
            },
            {
                "bounds": {"x": q_w * 2, "y": 0, "width": q_w, "height": tab_h},
                "action": {
                    "type": "richmenuswitch",
                    "richMenuAliasId": RICH_MENU_ALIAS_SHOP,
                    "data": "richmenu=tab-shop",
                },
            },
            {
                "bounds": {"x": q_w * 3, "y": 0, "width": RICH_MENU_WIDTH - (q_w * 3), "height": tab_h},
                "action": {
                    "type": "richmenuswitch",
                    "richMenuAliasId": RICH_MENU_ALIAS_ACCESS,
                    "data": "richmenu=tab-access",
                },
            },
        ]
        if clean_tab == "main":
            areas_4t.extend(
                [
                    {
                        "bounds": {"x": 0, "y": tab_h, "width": RICH_MENU_WIDTH, "height": row_h},
                        "action": {
                            "type": "uri",
                            "label": "Manage Portfolio",
                            "uri": _miniapp_root_uri(liff_id=liff_id),
                        },
                    },
                    {
                        "bounds": {"x": 0, "y": row2_y, "width": half_w, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "Workflow",
                            "uri": _daily_mobile_uri(daily_uri=daily_uri),
                        },
                    },
                    {
                        "bounds": {"x": half_w, "y": row2_y, "width": RICH_MENU_WIDTH - half_w, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "Scheduled",
                            "uri": _miniapp_tab_uri(liff_id=liff_id, tab="nego"),
                        },
                    },
                ]
            )
            menu_title = "RichMeWell Admin Owner Tab 1 (Trade)"
        elif clean_tab == "more":
            areas_4t.extend(
                [
                    {
                        "bounds": {"x": 0, "y": tab_h, "width": RICH_MENU_WIDTH, "height": row_h},
                        "action": {
                            "type": "uri",
                            "label": "Manage Trust Fund",
                            "uri": _trust_admin_uri(trust_admin_uri),
                        },
                    },
                    {
                        "bounds": {"x": 0, "y": row2_y, "width": half_w, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "งานสมาชิก",
                            "uri": _trust_members_uri(trust_admin_uri),
                        },
                    },
                    {
                        "bounds": {"x": half_w, "y": row2_y, "width": RICH_MENU_WIDTH - half_w, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "งานบัญชี",
                            "uri": _trust_accounting_uri(trust_admin_uri),
                        },
                    },
                ]
            )
            menu_title = "RichMeWell Admin Owner Tab 2 (Trust)"
        elif clean_tab == "shop":
            areas_4t.extend(
                [
                    {
                        "bounds": {"x": 0, "y": tab_h, "width": RICH_MENU_WIDTH, "height": row_h},
                        "action": {
                            "type": "uri",
                            "label": _safe_rich_menu_label("Manage ", resolved_store, 20),
                            "uri": _shop_admin_uri(shop_admin_uri),
                        },
                    },
                    {
                        "bounds": {"x": 0, "y": row2_y, "width": w1, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "Broadcast",
                            "uri": _shop_admin_uri(shop_admin_uri, tab="broadcast"),
                        },
                    },
                    {
                        "bounds": {"x": w1, "y": row2_y, "width": w2, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "Orders",
                            "uri": _shop_admin_uri(shop_admin_uri, tab="orders"),
                        },
                    },
                    {
                        "bounds": {"x": w1 + w2, "y": row2_y, "width": w3, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "ตั้งค่าร้าน & QR",
                            "uri": _shop_admin_uri(shop_admin_uri, tab="settings"),
                        },
                    },
                ]
            )
            menu_title = "RichMeWell Admin Owner Tab 3 (Shop)"
        else:
            areas_4t.extend(
                [
                    {
                        "bounds": {"x": 0, "y": tab_h, "width": RICH_MENU_WIDTH, "height": row_h},
                        "action": {
                            "type": "uri",
                            "label": "Chapter",
                            "uri": _miniapp_tab_uri(liff_id=liff_id, tab="governance"),
                        },
                    },
                    {
                        "bounds": {"x": 0, "y": row2_y, "width": w1, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": _safe_rich_menu_label("จัดการ ", resolved_store, 20),
                            "uri": _miniapp_tab_uri(liff_id=liff_id, tab="governance", biz="shop"),
                        },
                    },
                    {
                        "bounds": {"x": w1, "y": row2_y, "width": w2, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "โควต้า LINE 4 OA",
                            "uri": _miniapp_tab_uri(liff_id=liff_id, tab="governance", biz="overview"),
                        },
                    },
                ]
            )
            agy_uri = _antigravity_uri(antigravity_uri=antigravity_uri)
            if agy_uri:
                areas_4t.append(
                    {
                        "bounds": {"x": w1 + w2, "y": row2_y, "width": w3, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "Agentic",
                            "uri": agy_uri,
                        },
                    }
                )
            menu_title = "RichMeWell Admin Owner Tab 4 (Chapter)"

        return {
            "size": {"width": RICH_MENU_WIDTH, "height": RICH_MENU_HEIGHT},
            "selected": True,
            "name": menu_title,
            "chatBarText": "RichMeWell",
            "areas": areas_4t,
        }

    clean_layout = "3tab" if raw_layout == "3tab" else "2tab"
    if clean_layout == "3tab":
        clean_tab = raw_tab if raw_tab in ("main", "more", "shop") else "main"
        row_h = (RICH_MENU_HEIGHT - tab_h) // 2
        row2_y = tab_h + row_h
        row2_h = RICH_MENU_HEIGHT - row2_y
        areas_3t: List[Dict[str, Any]] = [
            {
                "bounds": {"x": 0, "y": 0, "width": w1, "height": tab_h},
                "action": {
                    "type": "richmenuswitch",
                    "richMenuAliasId": RICH_MENU_ALIAS_MAIN,
                    "data": "richmenu=tab-main",
                },
            },
            {
                "bounds": {"x": w1, "y": 0, "width": w2, "height": tab_h},
                "action": {
                    "type": "richmenuswitch",
                    "richMenuAliasId": RICH_MENU_ALIAS_MORE,
                    "data": "richmenu=tab-more",
                },
            },
            {
                "bounds": {"x": w1 + w2, "y": 0, "width": w3, "height": tab_h},
                "action": {
                    "type": "richmenuswitch",
                    "richMenuAliasId": RICH_MENU_ALIAS_SHOP,
                    "data": "richmenu=tab-shop",
                },
            },
        ]
        if clean_tab == "main":
            areas_3t.extend(
                [
                    {
                        "bounds": {"x": 0, "y": tab_h, "width": RICH_MENU_WIDTH, "height": row_h},
                        "action": {
                            "type": "uri",
                            "label": "Manage Portfolio",
                            "uri": _miniapp_root_uri(liff_id=liff_id),
                        },
                    },
                    {
                        "bounds": {"x": 0, "y": row2_y, "width": w1, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "Workflow",
                            "uri": _daily_mobile_uri(daily_uri=daily_uri),
                        },
                    },
                ]
            )
            agy_uri = _antigravity_uri(antigravity_uri=antigravity_uri)
            if agy_uri:
                areas_3t.append(
                    {
                        "bounds": {"x": w1, "y": row2_y, "width": w2, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "Agentic",
                            "uri": agy_uri,
                        },
                    }
                )
            areas_3t.append(
                {
                    "bounds": {"x": w1 + w2, "y": row2_y, "width": w3, "height": row2_h},
                    "action": {
                        "type": "uri",
                        "label": "Settings & สิทธิ์",
                        "uri": _miniapp_tab_uri(liff_id=liff_id, tab="governance"),
                    },
                }
            )
            menu_title = "RichMeWell Admin Owner Tab 1 (Trade)"
        elif clean_tab == "more":
            areas_3t.extend(
                [
                    {
                        "bounds": {"x": 0, "y": tab_h, "width": RICH_MENU_WIDTH, "height": row_h},
                        "action": {
                            "type": "uri",
                            "label": "Manage Trust Fund",
                            "uri": _trust_admin_uri(trust_admin_uri),
                        },
                    },
                    {
                        "bounds": {"x": 0, "y": row2_y, "width": w1, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "Fund Routine",
                            "uri": _trust_routine_uri(trust_routine_uri),
                        },
                    },
                    {
                        "bounds": {"x": w1, "y": row2_y, "width": w2, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "Admin Guide",
                            "uri": _trust_admin_guide_uri(trust_admin_guide_uri),
                        },
                    },
                    {
                        "bounds": {"x": w1 + w2, "y": row2_y, "width": w3, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "Governance",
                            "uri": _trust_gov_uri(),
                        },
                    },
                ]
            )
            menu_title = "RichMeWell Admin Owner Tab 2 (Trust)"
        else:
            areas_3t.extend(
                [
                    {
                        "bounds": {"x": 0, "y": tab_h, "width": RICH_MENU_WIDTH, "height": row_h},
                        "action": {
                            "type": "uri",
                            "label": "Manage RichMeWell",
                            "uri": _shop_admin_uri(shop_admin_uri),
                        },
                    },
                    {
                        "bounds": {"x": 0, "y": row2_y, "width": w1, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "Broadcast",
                            "uri": _shop_admin_uri(shop_admin_uri, tab="broadcast"),
                        },
                    },
                    {
                        "bounds": {"x": w1, "y": row2_y, "width": w2, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "Orders",
                            "uri": _shop_admin_uri(shop_admin_uri, tab="orders"),
                        },
                    },
                    {
                        "bounds": {"x": w1 + w2, "y": row2_y, "width": w3, "height": row2_h},
                        "action": {
                            "type": "uri",
                            "label": "ตอบแชทลูกค้า",
                            "uri": DEFAULT_LINE_OA_CHAT_URI,
                        },
                    },
                ]
            )
            menu_title = "RichMeWell Admin Owner Tab 3 (Shop)"

        return {
            "size": {"width": RICH_MENU_WIDTH, "height": RICH_MENU_HEIGHT},
            "selected": True,
            "name": menu_title,
            "chatBarText": "RichMeWell",
            "areas": areas_3t,
        }

    clean_tab = "more" if raw_tab == "more" else "main"
    half_w = RICH_MENU_WIDTH // 2
    row_h = (RICH_MENU_HEIGHT - tab_h) // 2
    row2_y = tab_h + row_h
    row2_h = RICH_MENU_HEIGHT - row2_y

    areas: List[Dict[str, Any]] = [
        {
            "bounds": {"x": 0, "y": 0, "width": half_w, "height": tab_h},
            "action": {
                "type": "richmenuswitch",
                "richMenuAliasId": RICH_MENU_ALIAS_MAIN,
                "data": "richmenu=tab-main",
            },
        },
        {
            "bounds": {"x": half_w, "y": 0, "width": RICH_MENU_WIDTH - half_w, "height": tab_h},
            "action": {
                "type": "richmenuswitch",
                "richMenuAliasId": RICH_MENU_ALIAS_MORE,
                "data": "richmenu=tab-more",
            },
        },
    ]

    if clean_tab == "main":
        areas.extend(
            [
                {
                    "bounds": {"x": 0, "y": tab_h, "width": RICH_MENU_WIDTH, "height": row_h},
                    "action": {
                        "type": "uri",
                        "label": "Manage Portfolio",
                        "uri": _miniapp_root_uri(liff_id=liff_id),
                    },
                },
                {
                    "bounds": {"x": 0, "y": row2_y, "width": w1, "height": row2_h},
                    "action": {
                        "type": "uri",
                        "label": "Workflow",
                        "uri": _daily_mobile_uri(daily_uri=daily_uri),
                    },
                },
            ]
        )
        agy_uri = _antigravity_uri(antigravity_uri=antigravity_uri)
        if agy_uri:
            areas.append(
                {
                    "bounds": {"x": w1, "y": row2_y, "width": w2, "height": row2_h},
                    "action": {
                        "type": "uri",
                        "label": "Agentic",
                        "uri": agy_uri,
                    },
                }
            )
    else:
        areas.extend(
            [
                {
                    "bounds": {"x": 0, "y": tab_h, "width": RICH_MENU_WIDTH, "height": row_h},
                    "action": {
                        "type": "uri",
                        "label": "Manage Trust Fund",
                        "uri": _trust_admin_uri(trust_admin_uri),
                    },
                },
                {
                    "bounds": {"x": 0, "y": row2_y, "width": w1, "height": row2_h},
                    "action": {
                        "type": "uri",
                        "label": "Fund Routine",
                        "uri": _trust_routine_uri(trust_routine_uri),
                    },
                },
                {
                    "bounds": {"x": w1, "y": row2_y, "width": w2, "height": row2_h},
                    "action": {
                        "type": "uri",
                        "label": "Admin Guide",
                        "uri": _trust_admin_guide_uri(trust_admin_guide_uri),
                    },
                },
            ]
        )

    menu_name = (
        "InvestmentHomelab Tab 1 (Main)"
        if clean_tab == "main"
        else "InvestmentHomelab Tab 2 (More)"
    )
    return {
        "size": {
            "width": RICH_MENU_WIDTH,
            "height": RICH_MENU_HEIGHT,
        },
        "selected": True,
        "name": menu_name,
        "chatBarText": "เปิด HomeApp",
        "areas": areas,
    }


def _format_thai_short_date(date_str: Optional[str]) -> str:
    """Format an ISO YYYY-MM-DD date as compact Thai short date (e.g. '20 พ.ย.')."""
    raw = str(date_str or "").strip()[:10]
    if not raw:
        return ""
    try:
        d = date.fromisoformat(raw)
        return f"{d.day} {_THAI_MONTHS_SHORT[d.month]}"
    except ValueError:
        return raw


def _parse_pos_float(val: Any) -> Optional[float]:
    try:
        num = float(val)
        return num if math.isfinite(num) and num > 0 else None
    except (TypeError, ValueError):
        return None


def get_latest_eod_hero_summary(eod_summary: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Load the latest verified EOD Net Equity + daily delta + Thai date for the Rich Menu Hero card.

    Order of precedence:
    1. Explicit ``eod_summary`` override dict (used in tests or direct EOD hook calls).
    2. ``net_equity_history`` sorted entries (latest vs previous day for % delta).
    3. ``data/portfolio_equity_snapshot.json`` fallback (single point, no daily delta).
    """
    if isinstance(eod_summary, dict):
        if eod_summary.get("has_data") is False:
            return {
                "has_data": False,
                "net_equity": None,
                "formatted_equity": None,
                "delta_thb": None,
                "delta_pct": None,
                "delta_label": "",
                "delta_sign": "none",
                "date": None,
                "date_label": "",
                "badge_text": "",
            }
        eq_val = _parse_pos_float(eod_summary.get("net_equity"))
        if eq_val is not None:
            prev_val = _parse_pos_float(eod_summary.get("prev_net_equity"))
            delta_thb = eod_summary.get("delta_thb")
            delta_pct = eod_summary.get("delta_pct")
            if delta_pct is None and prev_val is not None:
                delta_thb = round(eq_val - prev_val, 2)
                delta_pct = round(((eq_val - prev_val) / prev_val) * 100.0, 2)
            date_iso = str(eod_summary.get("date") or "").strip()[:10]
            return _build_eod_hero_payload(eq_val, date_iso, delta_thb, delta_pct)

    # Prefer verified Zero-Diff Fund NAV / TWR daily delta from a14s-trust when available
    # so investor deposits/withdrawals never inflate the Rich Menu % delta badge.
    try:
        from app.services.net_equity_history import net_equity_history

        hist_nav = net_equity_history.get_history(limit=30)
        fund_rows = hist_nav.get("fund_nav_history") or []
        if fund_rows:
            latest_f = fund_rows[-1]
            eq_val = _parse_pos_float(latest_f.get("total_fund_thb"))
            if eq_val is not None:
                latest_date = str(latest_f.get("date") or "").strip()[:10]
                d_pct = latest_f.get("daily_return_pct")
                d_thb = latest_f.get("daily_gain_thb") if d_pct is not None else None
                return _build_eod_hero_payload(
                    eq_val,
                    latest_date,
                    float(d_thb) if d_thb is not None else None,
                    float(d_pct) if d_pct is not None else None,
                )
    except Exception as exc:
        logger.warning("[RichMenu] Unable to read fund_nav_history: %s", exc)

    points: List[tuple[str, float]] = []
    try:
        from app.services.net_equity_history import net_equity_history

        hist = net_equity_history.get_history(limit=30)
        for row in hist.get("entries") or []:
            if not isinstance(row, dict):
                continue
            d_str = str(row.get("date") or "").strip()[:10]
            eq_val = _parse_pos_float(row.get("total_net_equity"))
            if d_str and eq_val is not None:
                points.append((d_str, eq_val))
        points.sort(key=lambda item: item[0])
    except Exception as exc:
        logger.warning("[RichMenu] Unable to read net_equity_history: %s", exc)

    if points:
        latest_date, latest_eq = points[-1]
        delta_thb = None
        delta_pct = None
        if len(points) >= 2:
            prev_eq = points[-2][1]
            if prev_eq > 0:
                delta_thb = round(latest_eq - prev_eq, 2)
                delta_pct = round(((latest_eq - prev_eq) / prev_eq) * 100.0, 2)
        return _build_eod_hero_payload(latest_eq, latest_date, delta_thb, delta_pct)

    try:
        snap_path = Path(
            getattr(settings, "NET_EQUITY_HISTORY_JSON_PATH", "data/net_equity_history.json")
        ).parent / "portfolio_equity_snapshot.json"
        if snap_path.exists():
            snap = json.loads(snap_path.read_text(encoding="utf-8"))
            eq_val = _parse_pos_float(snap.get("total_net_equity"))
            if eq_val is not None:
                as_of = str(snap.get("as_of") or "").strip()[:10]
                return _build_eod_hero_payload(eq_val, as_of, None, None)
    except Exception as exc:
        logger.warning("[RichMenu] Unable to read portfolio_equity_snapshot.json: %s", exc)

    return {
        "has_data": False,
        "net_equity": None,
        "formatted_equity": None,
        "delta_thb": None,
        "delta_pct": None,
        "delta_label": "",
        "delta_sign": "none",
        "date": None,
        "date_label": "",
        "badge_text": "",
    }


def _build_eod_hero_payload(
    latest_eq: float,
    latest_date: str,
    delta_thb: Optional[float],
    delta_pct: Optional[float],
) -> Dict[str, Any]:
    formatted_equity = f"฿{latest_eq:,.0f}"
    delta_sign = "none"
    delta_label = ""
    if delta_pct is not None:
        pct_num = round(float(delta_pct), 2)
        if pct_num > 0:
            delta_sign = "up"
            delta_label = f"+{pct_num:.2f}%"
        elif pct_num < 0:
            delta_sign = "down"
            delta_label = f"{pct_num:.2f}%"
        else:
            delta_sign = "flat"
            delta_label = "0.00%"

    date_label = _format_thai_short_date(latest_date)
    parts = [f"EOD {formatted_equity}"]
    if delta_label:
        parts.append(delta_label)
    if date_label:
        parts.append(date_label)
    return {
        "has_data": True,
        "net_equity": round(latest_eq, 2),
        "formatted_equity": formatted_equity,
        "delta_thb": round(float(delta_thb), 2) if delta_thb is not None else None,
        "delta_pct": round(float(delta_pct), 2) if delta_pct is not None else None,
        "delta_label": delta_label,
        "delta_sign": delta_sign,
        "date": latest_date or None,
        "date_label": date_label,
        "badge_text": " · ".join(parts),
    }


def _build_trust_hero_payload(
    total_fund_thb: float,
    pending_total: int,
    as_of: str,
) -> Dict[str, Any]:
    formatted_total = f"฿{total_fund_thb:,.0f}"
    pending_cnt = max(0, int(pending_total or 0))
    pending_label = f"ค้าง {pending_cnt} งาน" if pending_cnt > 0 else "ปกติ · 0 ค้าง"
    date_label = _format_thai_short_date(as_of)
    parts = [f"FUND {formatted_total}", pending_label]
    if date_label:
        parts.append(date_label)
    return {
        "has_data": True,
        "total_fund_thb": round(total_fund_thb, 2),
        "formatted_total": formatted_total,
        "pending_total": pending_cnt,
        "pending_label": pending_label,
        "has_pending": pending_cnt > 0,
        "date": as_of or None,
        "date_label": date_label,
        "badge_text": " · ".join(parts),
    }


def get_latest_trust_hero_summary(trust_summary: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Load non-sensitive Trust Fund summary for Rich Menu Tab 2 Hero pill (no fake fallback)."""
    empty = {
        "has_data": False,
        "total_fund_thb": None,
        "formatted_total": None,
        "pending_total": 0,
        "pending_label": "",
        "has_pending": False,
        "date": None,
        "date_label": "",
        "badge_text": "",
    }
    if isinstance(trust_summary, dict):
        if trust_summary.get("has_data") is False:
            return empty
        tot_val = _parse_pos_float(trust_summary.get("total_fund_thb"))
        if tot_val is not None:
            return _build_trust_hero_payload(
                tot_val,
                int(trust_summary.get("pending_total") or 0),
                str(trust_summary.get("as_of") or "").strip()[:10],
            )

    try:
        summary_path = Path(
            getattr(settings, "TRUST_FUND_SUMMARY_JSON_PATH", "")
            or (
                Path(getattr(settings, "NET_EQUITY_HISTORY_JSON_PATH", "data/net_equity_history.json")).parent
                / "trust_fund_summary.json"
            )
        )
        if summary_path.is_file():
            raw = json.loads(summary_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("has_data") is not False:
                tot_val = _parse_pos_float(raw.get("total_fund_thb"))
                if tot_val is not None:
                    return _build_trust_hero_payload(
                        tot_val,
                        int(raw.get("pending_total") or 0),
                        str(raw.get("as_of") or "").strip()[:10],
                    )
    except Exception as exc:
        logger.warning("[RichMenu] Unable to read trust_fund_summary.json: %s", exc)

    return empty


def _get_rich_menu_html_4tab(
    *,
    antigravity_enabled: Optional[bool] = None,
    tab: str = "main",
    eod_summary: Optional[Dict[str, Any]] = None,
    trust_summary: Optional[Dict[str, Any]] = None,
    store_name: Optional[str] = None,
) -> str:
    """
    Warm Ivory (#F7F5F0) & Forest (#1B4332) 4-Tab Rich Menu HTML (2500x1686) for Playwright rendering.
    Tabs: Trade | Trust | Shop | Chapter (plus Shop-Only & Locked Default variants).
    """
    raw_tab = str(tab or "main").strip().lower()
    clean_tab = raw_tab if raw_tab in ("main", "more", "shop", "access", "sister_shop", "locked_default") else "main"
    show_agy = True if antigravity_enabled is None else bool(antigravity_enabled)
    resolved_store = (
        store_name.strip()
        if store_name is not None and store_name.strip()
        else resolve_shop_store_name()
    )
    esc_store = _html.escape(resolved_store)
    eod_info = get_latest_eod_hero_summary(eod_summary=eod_summary) if clean_tab == "main" else {"has_data": False}
    trust_info = get_latest_trust_hero_summary(trust_summary=trust_summary) if clean_tab == "more" else {"has_data": False}

    svg_arrow = (
        '<svg width="44" height="44" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M7 17L17 7M17 7H9M17 7V15" stroke="#1B4332" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>'
        "</svg>"
    )
    svg_hero_trade = (
        '<svg width="156" height="156" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<polygon points="32,10 51,21 51,43 32,54 13,43 13,21" stroke="#F7F5F0" stroke-width="4.2" fill="none"/>'
        '<path d="M32 10V32M32 32L51 21M32 32L13 21" stroke="#A7F3D0" stroke-width="3.4"/>'
        '<circle cx="32" cy="32" r="5.2" fill="#D4A853"/>'
        "</svg>"
    )
    svg_hero_trust = (
        '<svg width="156" height="156" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M32 49V27" stroke="#F7F5F0" stroke-width="4.4" stroke-linecap="round"/>'
        '<path d="M32 32C20 32 14.5 24.5 14.5 16C23.5 16 31 21.5 32 32Z" fill="#A7F3D0"/>'
        '<path d="M32 29C43 29 49.5 22.5 49.5 14C40.5 14 33 19.5 32 29Z" fill="#D4A853"/>'
        '<path d="M21 49H43" stroke="#F7F5F0" stroke-width="4" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_hero_shop = (
        '<svg width="156" height="156" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M16 23H48L45 52H19L16 23Z" stroke="#F7F5F0" stroke-width="4.4" stroke-linejoin="round" fill="rgba(167,243,208,0.16)"/>'
        '<path d="M24 23V18C24 13.5 27.5 10 32 10C36.5 10 40 13.5 40 18V23" stroke="#A7F3D0" stroke-width="4.4" stroke-linecap="round"/>'
        '<path d="M25 36L30 41L40 31" stroke="#D4A853" stroke-width="4.6" stroke-linecap="round" stroke-linejoin="round"/>'
        "</svg>"
    )
    svg_hero_access = (
        '<svg width="156" height="156" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M32 9L50 17V32C50 43.5 41.8 52 32 55C22.2 52 14 43.5 14 32V17L32 9Z" stroke="#F7F5F0" stroke-width="4.4" stroke-linejoin="round" fill="rgba(167,243,208,0.16)"/>'
        '<circle cx="32" cy="28" r="6" stroke="#A7F3D0" stroke-width="4"/>'
        '<path d="M22 43C24.5 38.5 28 36.5 32 36.5C36 36.5 39.5 38.5 42 43" stroke="#D4A853" stroke-width="4.2" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_lock_4t = (
        '<svg width="196" height="196" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="14" y="28" width="36" height="26" rx="8" stroke="#F7F5F0" stroke-width="4.4" fill="rgba(167,243,208,0.14)"/>'
        '<path d="M22 28V20C22 14.5 26.5 10 32 10C37.5 10 42 14.5 42 20V28" stroke="#D4A853" stroke-width="4.4" stroke-linecap="round"/>'
        '<circle cx="32" cy="40" r="4" fill="#A7F3D0"/>'
        "</svg>"
    )

    svg_workflow_4t = (
        '<svg width="136" height="136" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<line x1="25" y1="18" x2="37" y2="18" stroke="#1B4332" stroke-width="4.8" stroke-linecap="round"/>'
        '<line x1="27" y1="46" x2="39" y2="46" stroke="#1B4332" stroke-width="4.8" stroke-linecap="round"/>'
        '<line x1="18" y1="25" x2="18" y2="37" stroke="#1B4332" stroke-width="4.8" stroke-linecap="round"/>'
        '<line x1="46" y1="27" x2="46" y2="39" stroke="#1B4332" stroke-width="4.8" stroke-linecap="round"/>'
        '<circle cx="18" cy="18" r="7.5" fill="#1B4332"/>'
        '<circle cx="46" cy="18" r="7.5" stroke="#1B4332" stroke-width="4.8" fill="#FFFFFF"/>'
        '<circle cx="18" cy="46" r="7.5" stroke="#1B4332" stroke-width="4.8" fill="#FFFFFF"/>'
        '<circle cx="46" cy="46" r="7.5" fill="#1B4332"/>'
        "</svg>"
    )
    svg_scheduled_4t = (
        '<svg width="136" height="136" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<circle cx="32" cy="34" r="20" stroke="#1B4332" stroke-width="4.8" fill="#FFFFFF"/>'
        '<path d="M32 23V34L40 39" stroke="#1B4332" stroke-width="4.8" stroke-linecap="round" stroke-linejoin="round"/>'
        '<line x1="24" y1="9" x2="40" y2="9" stroke="#1B4332" stroke-width="4.8" stroke-linecap="round"/>'
        '<line x1="32" y1="9" x2="32" y2="14" stroke="#1B4332" stroke-width="4.8" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_agentic_4t = (
        '<svg width="136" height="136" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="8" y="12" width="48" height="40" rx="11" fill="#1B4332"/>'
        '<path d="M19 25L28 32L19 39" stroke="#F7F5F0" stroke-width="4.8" stroke-linecap="round" stroke-linejoin="round"/>'
        '<line x1="32" y1="39" x2="45" y2="39" stroke="#A7F3D0" stroke-width="4.8" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_members_4t = (
        '<svg width="136" height="136" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<circle cx="24" cy="22" r="8.5" stroke="#1B4332" stroke-width="4.6" fill="#FFFFFF"/>'
        '<path d="M10 49C10 40.5 16.3 35.5 24 35.5C31.7 35.5 38 40.5 38 49" stroke="#1B4332" stroke-width="4.6" stroke-linecap="round" fill="#FFFFFF"/>'
        '<circle cx="43" cy="24" r="6.5" stroke="#1B4332" stroke-width="4.4" fill="#E8F0EC"/>'
        '<path d="M40 36.5C46.5 37.2 53 41.2 53 49" stroke="#1B4332" stroke-width="4.4" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_accounting_4t = (
        '<svg width="136" height="136" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="13" y="10" width="38" height="44" rx="8" stroke="#1B4332" stroke-width="4.6" fill="#FFFFFF"/>'
        '<line x1="22" y1="21" x2="42" y2="21" stroke="#1B4332" stroke-width="4.4" stroke-linecap="round"/>'
        '<line x1="22" y1="31" x2="34" y2="31" stroke="#1B4332" stroke-width="4.4" stroke-linecap="round"/>'
        '<path d="M22 42H31M36 42L40 46L46 37" stroke="#1B4332" stroke-width="4.4" stroke-linecap="round" stroke-linejoin="round"/>'
        "</svg>"
    )
    svg_broadcast_4t = (
        '<svg width="136" height="136" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M14 27L42 15V47L14 35V27Z" stroke="#1B4332" stroke-width="4.8" stroke-linejoin="round" fill="#FFFFFF"/>'
        '<path d="M22 38L26 50H32L29 40" stroke="#1B4332" stroke-width="4.6" stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M48 24C51 27 51 35 48 38" stroke="#1B4332" stroke-width="4.6" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_orders_4t = (
        '<svg width="136" height="136" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="12" y="18" width="40" height="34" rx="8" stroke="#1B4332" stroke-width="4.8" fill="#FFFFFF"/>'
        '<path d="M12 28H52" stroke="#1B4332" stroke-width="4.8"/>'
        '<path d="M25 18V12H39V18" stroke="#1B4332" stroke-width="4.8" stroke-linejoin="round"/>'
        '<path d="M24 40H40" stroke="#1B4332" stroke-width="4.8" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_chat_4t = (
        '<svg width="136" height="136" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M12 16C12 12.7 14.7 10 18 10H46C49.3 10 52 12.7 52 16V38C52 41.3 49.3 44 46 44H25L14 53V44H18C14.7 44 12 41.3 12 38V16Z" stroke="#1B4332" stroke-width="4.8" stroke-linejoin="round" fill="#FFFFFF"/>'
        '<circle cx="24" cy="27" r="3.4" fill="#1B4332"/>'
        '<circle cx="32" cy="27" r="3.4" fill="#1B4332"/>'
        '<circle cx="40" cy="27" r="3.4" fill="#1B4332"/>'
        "</svg>"
    )
    svg_settings_qr_4t = (
        '<svg width="136" height="136" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="11" y="11" width="16" height="16" rx="3" stroke="#1B4332" stroke-width="4.6" fill="#FFFFFF"/>'
        '<rect x="37" y="11" width="16" height="16" rx="3" stroke="#1B4332" stroke-width="4.6" fill="#FFFFFF"/>'
        '<rect x="11" y="37" width="16" height="16" rx="3" stroke="#1B4332" stroke-width="4.6" fill="#FFFFFF"/>'
        '<rect x="17" y="17" width="4" height="4" fill="#1B4332"/>'
        '<rect x="43" y="17" width="4" height="4" fill="#1B4332"/>'
        '<rect x="17" y="43" width="4" height="4" fill="#1B4332"/>'
        '<path d="M37 37H44V44H37V37ZM47 37H53V43H47V37ZM37 47H43V53H37V47ZM47 47H53V53H47V47Z" fill="#1B4332"/>'
        "</svg>"
    )
    svg_shop_team_4t = (
        '<svg width="136" height="136" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M12 24L17 13H47L52 24" stroke="#1B4332" stroke-width="4.6" stroke-linejoin="round"/>'
        '<path d="M12 24H52V30C52 33.5 49 36 45.5 36C42 36 39 33.5 39 30C39 33.5 35.8 36 32 36C28.2 36 25 33.5 25 30C25 33.5 22 36 18.5 36C15 36 12 33.5 12 30V24Z" stroke="#1B4332" stroke-width="4.4" fill="#FFFFFF" stroke-linejoin="round"/>'
        '<path d="M17 36V52H47V36" stroke="#1B4332" stroke-width="4.6" stroke-linejoin="round"/>'
        '<rect x="27" y="42" width="10" height="10" rx="2" fill="#1B4332"/>'
        "</svg>"
    )
    svg_quota_4oa_4t = (
        '<svg width="136" height="136" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="8" y="34" width="9" height="18" rx="3.5" fill="#1B4332"/>'
        '<rect x="21" y="25" width="9" height="27" rx="3.5" fill="#1B4332"/>'
        '<rect x="34" y="18" width="9" height="34" rx="3.5" fill="#1B4332"/>'
        '<rect x="47" y="11" width="9" height="41" rx="3.5" fill="#1B4332"/>'
        '<line x1="6" y1="54" x2="58" y2="54" stroke="#1B4332" stroke-width="3.6" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_empty_4t = (
        '<svg width="96" height="96" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<line x1="32" y1="16" x2="32" y2="48" stroke="#A8A29E" stroke-width="4.2" stroke-linecap="round"/>'
        '<line x1="16" y1="32" x2="48" y2="32" stroke="#A8A29E" stroke-width="4.2" stroke-linecap="round"/>'
        "</svg>"
    )

    if clean_tab == "locked_default":
        return f"""<!DOCTYPE html>
<html lang="th"><head><meta charset="UTF-8"><style>
*{{box-sizing:border-box;margin:0;padding:0;font-family:"Noto Sans Thai","IBM Plex Sans Thai","Inter",sans-serif;}}
body{{width:{RICH_MENU_WIDTH}px;height:{RICH_MENU_HEIGHT}px;background:linear-gradient(135deg,#143326 0%,#1B4332 55%,#23533F 100%);color:#F7F5F0;display:flex;align-items:center;justify-content:center;flex-direction:column;gap:42px;}}
.pill{{background:#F7F5F0;color:#1B4332;font-size:46px;font-weight:800;padding:16px 46px;border-radius:999px;letter-spacing:0.4px;}}
.title{{font-size:108px;font-weight:800;letter-spacing:-1.5px;color:#FFFFFF;}}
.sub{{font-size:54px;color:#D8E4DE;font-weight:600;}}
</style></head><body>{svg_lock_4t}<div class="pill">RichMeWell Admin · Private System</div><div class="title">เฉพาะผู้ได้รับอนุญาต</div><div class="sub">สำหรับเจ้าของระบบและผู้ดูแลร้านค้าเท่านั้น</div></body></html>"""

    # Tab Bar (4 equal columns aligned directly with x=0..625..1250..1875..2500)
    if clean_tab == "sister_shop":
        tab_bar_html = ""
    else:
        tab_bar_html = f"""  <div class="tab-bar-wrap">
    <div class="tab-track is-4tab">
      <div class="tab-pill {'is-active' if clean_tab == 'main' else 'is-inactive'}">Trade</div>
      <div class="tab-pill {'is-active' if clean_tab == 'more' else 'is-inactive'}">Trust</div>
      <div class="tab-pill {'is-active' if clean_tab == 'shop' else 'is-inactive'}">Shop</div>
      <div class="tab-pill {'is-active' if clean_tab == 'access' else 'is-inactive'}">Chapter</div>
    </div>
  </div>"""

    if clean_tab == "main":
        if eod_info.get("has_data"):
            delta_cls = f"is-{eod_info.get('delta_sign', 'none')}"
            delta_html = f'<span class="pill-delta {delta_cls}">· {eod_info["delta_label"]}</span>' if eod_info.get("delta_label") else ""
            date_html = f'<span class="pill-date">· {eod_info["date_label"]}</span>' if eod_info.get("date_label") else ""
            badge_html = f"""        <div class="hero-badge">
          <span class="pill-kicker">EOD</span>
          <span class="pill-val">{eod_info["formatted_equity"]}</span>
          {delta_html}
          {date_html}
        </div>"""
        else:
            badge_html = '<div class="hero-badge"><span class="pill-kicker">TRADE</span><span class="pill-val">พอร์ตหุ้น · คำสั่งซื้อขาย · โบรกเกอร์</span></div>'
        row1_html = f"""  <div class="hero-zone">
    <div class="slot-hero">
      <div class="hero-left">
        <div class="hero-orb">{svg_hero_trade}</div>
        <div class="hero-copy">
          <div class="label-hero">Manage<br>Portfolio</div>
{badge_html}
        </div>
      </div>
      <div class="hero-cta-pill"><span>View</span>{svg_arrow}</div>
    </div>
  </div>"""
        row2_html = f"""  <div class="bottom-sheet">
    <div class="bottom-grid is-2col">
      <div class="slot-card">
        <div class="icon-badge">{svg_workflow_4t}</div>
        <div class="tile-copy">
          <div class="label-tile">Workflow</div>
          <div class="sub-tile">แผนเทรดรายวัน &amp; สัปดาห์</div>
        </div>
      </div>
      <div class="slot-card">
        <div class="icon-badge">{svg_scheduled_4t}</div>
        <div class="tile-copy">
          <div class="label-tile">Scheduled</div>
          <div class="sub-tile">ตารางงานอัตโนมัติ</div>
        </div>
      </div>
    </div>
  </div>"""
    elif clean_tab == "more":
        if trust_info.get("has_data"):
            pending_cls = "is-down" if trust_info.get("has_pending") else "is-up"
            trust_date_html = f'<span class="pill-date">· {trust_info["date_label"]}</span>' if trust_info.get("date_label") else ""
            badge_html = f"""        <div class="hero-badge">
          <span class="pill-kicker">FUND</span>
          <span class="pill-val">{trust_info["formatted_total"]}</span>
          <span class="pill-delta {pending_cls}">· {trust_info["pending_label"]}</span>
          {trust_date_html}
        </div>"""
        else:
            badge_html = '<div class="hero-badge"><span class="pill-kicker">TRUST</span><span class="pill-val">บัญชีกองทุน · NAV · Zero-Diff</span></div>'
        row1_html = f"""  <div class="hero-zone">
    <div class="slot-hero">
      <div class="hero-left">
        <div class="hero-orb">{svg_hero_trust}</div>
        <div class="hero-copy">
          <div class="label-hero">Manage<br>Trust Fund</div>
{badge_html}
        </div>
      </div>
      <div class="hero-cta-pill"><span>Open</span>{svg_arrow}</div>
    </div>
  </div>"""
        row2_html = f"""  <div class="bottom-sheet">
    <div class="bottom-grid is-2col">
      <div class="slot-card">
        <div class="icon-badge">{svg_members_4t}</div>
        <div class="tile-copy">
          <div class="label-tile">งานสมาชิก</div>
          <div class="sub-tile">รายชื่อ · อนุมัติสิทธิ์</div>
        </div>
      </div>
      <div class="slot-card">
        <div class="icon-badge">{svg_accounting_4t}</div>
        <div class="tile-copy">
          <div class="label-tile">งานบัญชี</div>
          <div class="sub-tile">ฝาก-ถอน · โอนเงิน · NAV</div>
        </div>
      </div>
    </div>
  </div>"""
    elif clean_tab == "sister_shop":
        long_cls = " is-xlong" if len(resolved_store) > 24 else (" is-long" if len(resolved_store) > 15 else "")
        row1_html = f"""  <div class="hero-zone is-tall">
    <div class="slot-hero">
      <div class="hero-left">
        <div class="hero-orb">{svg_hero_shop}</div>
        <div class="hero-copy">
          <div class="label-hero{long_cls}">{esc_store}</div>
          <div class="hero-badge"><span class="pill-kicker">SHOP</span><span class="pill-val">สินค้า · ตรวจสลิป · จัดส่งพัสดุ</span></div>
        </div>
      </div>
      <div class="hero-cta-pill"><span>Open</span>{svg_arrow}</div>
    </div>
  </div>"""
        row2_html = f"""  <div class="bottom-sheet is-tall">
    <div class="bottom-grid is-3col">
      <div class="slot-card">
        <div class="icon-badge">{svg_broadcast_4t}</div>
        <div class="tile-copy">
          <div class="label-tile is-3col">บรอดแคสต์</div>
          <div class="sub-tile">ส่งการ์ดสินค้า LINE</div>
        </div>
      </div>
      <div class="slot-card">
        <div class="icon-badge">{svg_orders_4t}</div>
        <div class="tile-copy">
          <div class="label-tile is-3col">ออเดอร์ &amp; สลิป</div>
          <div class="sub-tile">ตรวจสลิป &amp; แจ้งพัสดุ</div>
        </div>
      </div>
      <div class="slot-card is-accent">
        <div class="icon-badge is-white">{svg_settings_qr_4t}</div>
        <div class="tile-copy">
          <div class="label-tile is-3col">ตั้งค่าร้าน &amp; QR</div>
          <div class="sub-tile">QR รับเงิน &amp; คำสั่งแชท</div>
        </div>
      </div>
    </div>
  </div>"""
    elif clean_tab == "shop":
        long_cls = " is-xlong" if len(resolved_store) > 24 else (" is-long" if len(resolved_store) > 15 else "")
        row1_html = f"""  <div class="hero-zone">
    <div class="slot-hero">
      <div class="hero-left">
        <div class="hero-orb">{svg_hero_shop}</div>
        <div class="hero-copy">
          <div class="label-hero{long_cls}">Manage<br>{esc_store}</div>
          <div class="hero-badge"><span class="pill-kicker">SHOP</span><span class="pill-val">สินค้า · ตรวจสลิป · จัดส่งพัสดุ</span></div>
        </div>
      </div>
      <div class="hero-cta-pill"><span>Open</span>{svg_arrow}</div>
    </div>
  </div>"""
        row2_html = f"""  <div class="bottom-sheet">
    <div class="bottom-grid is-3col">
      <div class="slot-card">
        <div class="icon-badge">{svg_broadcast_4t}</div>
        <div class="tile-copy">
          <div class="label-tile is-3col">Broadcast</div>
          <div class="sub-tile">ส่งการ์ดสินค้า LINE</div>
        </div>
      </div>
      <div class="slot-card">
        <div class="icon-badge">{svg_orders_4t}</div>
        <div class="tile-copy">
          <div class="label-tile is-3col">Orders</div>
          <div class="sub-tile">ตรวจสลิป &amp; แจ้งพัสดุ</div>
        </div>
      </div>
      <div class="slot-card is-accent">
        <div class="icon-badge is-white">{svg_settings_qr_4t}</div>
        <div class="tile-copy">
          <div class="label-tile is-3col">ตั้งค่าร้าน &amp; QR</div>
          <div class="sub-tile">QR รับเงิน &amp; คำสั่งแชท</div>
        </div>
      </div>
    </div>
  </div>"""
    else:  # clean_tab == "access" (Chapter)
        col3_html = (
            f"""      <div class="slot-card is-accent">
        <div class="icon-badge is-white">{svg_agentic_4t}</div>
        <div class="tile-copy">
          <div class="label-tile is-3col">Agentic</div>
          <div class="sub-tile">เฉพาะ Owner</div>
        </div>
      </div>"""
            if show_agy
            else f"""      <div class="slot-card slot-empty">{svg_empty_4t}</div>"""
        )
        row1_html = f"""  <div class="hero-zone">
    <div class="slot-hero">
      <div class="hero-left">
        <div class="hero-orb">{svg_hero_access}</div>
        <div class="hero-copy">
          <div class="label-hero">Chapter</div>
          <div class="hero-badge"><span class="pill-val">Trade · Trust · {esc_store} · 4 OA</span></div>
        </div>
      </div>
      <div class="hero-cta-pill"><span>Open</span>{svg_arrow}</div>
    </div>
  </div>"""
        row2_html = f"""  <div class="bottom-sheet">
    <div class="bottom-grid is-3col">
      <div class="slot-card">
        <div class="icon-badge">{svg_shop_team_4t}</div>
        <div class="tile-copy">
          <div class="label-tile is-3col">จัดการร้านค้า</div>
          <div class="sub-tile">{esc_store}</div>
        </div>
      </div>
      <div class="slot-card">
        <div class="icon-badge">{svg_quota_4oa_4t}</div>
        <div class="tile-copy">
          <div class="label-tile is-3col">โควต้า LINE 4 OA</div>
          <div class="sub-tile">4 ช่องทางหลัก</div>
        </div>
      </div>
{col3_html}
    </div>
  </div>"""

    return f"""<!DOCTYPE html>
<html lang="th">
<head>
  <meta charset="UTF-8">
  <style>
    * {{
      box-sizing: border-box;
      margin: 0;
      padding: 0;
      font-family: "Noto Sans Thai", "IBM Plex Sans Thai", "Sarabun", "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}
    body {{
      width: {RICH_MENU_WIDTH}px;
      height: {RICH_MENU_HEIGHT}px;
      background-color: #1B4332;
      background-image:
        radial-gradient(circle at 86% 12%, rgba(45, 106, 79, 0.52) 0%, rgba(27, 67, 50, 0) 56%),
        linear-gradient(135deg, #143326 0%, #1B4332 52%, #23533F 100%);
      color: #FFFFFF;
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }}
    .tab-bar-wrap {{
      width: {RICH_MENU_WIDTH}px;
      height: {RICH_MENU_TAB_BAR_HEIGHT}px;
      display: flex;
      align-items: flex-end;
      justify-content: center;
      padding: 36px 56px 14px 56px;
      flex-shrink: 0;
    }}
    .tab-track.is-4tab {{
      width: 2388px;
      height: 152px;
      background-color: #122E22;
      border: 3px solid rgba(247, 245, 240, 0.22);
      border-radius: 999px;
      padding: 12px;
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 12px;
    }}
    .tab-pill {{
      display: flex;
      align-items: center;
      justify-content: center;
      border-radius: 999px;
      font-size: 56px;
      font-weight: 700;
      letter-spacing: 0.2px;
    }}
    .tab-pill.is-active {{
      background-color: #F7F5F0;
      color: #1B4332;
      box-shadow: 0 8px 28px rgba(0, 0, 0, 0.24);
    }}
    .tab-pill.is-inactive {{
      background-color: transparent;
      color: #D8E4DE;
      font-weight: 600;
    }}
    .hero-zone {{
      width: {RICH_MENU_WIDTH}px;
      height: {(RICH_MENU_HEIGHT - RICH_MENU_TAB_BAR_HEIGHT) // 2}px;
      padding: 0 92px;
      display: flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
    }}
    .hero-zone.is-tall {{
      height: {RICH_MENU_HEIGHT // 2}px;
    }}
    .slot-hero {{
      width: 100%;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 44px;
    }}
    .hero-left {{
      display: flex;
      align-items: center;
      gap: 52px;
      min-width: 0;
    }}
    .hero-orb {{
      width: 274px;
      height: 274px;
      border-radius: 50%;
      background-color: #214E3B;
      background-image: radial-gradient(circle at 30% 26%, #347057 0%, #214E3B 54%, #143326 100%);
      border: 3px solid rgba(247, 245, 240, 0.24);
      box-shadow: inset 0 10px 22px rgba(255, 255, 255, 0.14), 0 22px 44px rgba(0, 0, 0, 0.28);
      display: flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
    }}
    .hero-copy {{
      display: flex;
      flex-direction: column;
      align-items: flex-start;
      gap: 28px;
      min-width: 0;
    }}
    .label-hero {{
      font-size: 122px;
      font-weight: 800;
      letter-spacing: -2px;
      line-height: 1.05;
      color: #FFFFFF;
    }}
    .label-hero.is-thai {{
      font-size: 104px;
      line-height: 1.14;
      letter-spacing: -1px;
    }}
    .label-hero.is-long {{
      font-size: 98px;
      line-height: 1.12;
      letter-spacing: -1px;
    }}
    .label-hero.is-xlong {{
      font-size: 82px;
      line-height: 1.15;
      letter-spacing: -0.6px;
    }}
    .hero-badge {{
      display: inline-flex;
      align-items: center;
      gap: 18px;
      background-color: #122E22;
      border: 2px solid rgba(247, 245, 240, 0.26);
      border-radius: 999px;
      padding: 18px 40px;
      font-variant-numeric: tabular-nums;
      max-width: 1520px;
      overflow: hidden;
    }}
    .pill-kicker {{
      font-size: 46px;
      font-weight: 800;
      letter-spacing: 0.8px;
      color: #A7F3D0;
      flex-shrink: 0;
    }}
    .pill-val {{
      font-size: 50px;
      font-weight: 700;
      color: #F7F5F0;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .pill-delta {{
      font-size: 50px;
      font-weight: 700;
      color: #D8E4DE;
      flex-shrink: 0;
    }}
    .pill-delta.is-up {{ color: #86EFAC; }}
    .pill-delta.is-down {{ color: #FCA5A5; }}
    .pill-date {{
      font-size: 46px;
      font-weight: 600;
      color: #CBD9D2;
      flex-shrink: 0;
    }}
    .hero-cta-pill {{
      background-color: #F7F5F0;
      color: #1B4332;
      border-radius: 999px;
      padding: 32px 62px;
      display: inline-flex;
      align-items: center;
      gap: 18px;
      font-size: 56px;
      font-weight: 800;
      letter-spacing: -0.4px;
      box-shadow: 0 14px 32px rgba(0, 0, 0, 0.22);
      flex-shrink: 0;
    }}
    .bottom-sheet {{
      width: {RICH_MENU_WIDTH}px;
      height: {RICH_MENU_HEIGHT - RICH_MENU_TAB_BAR_HEIGHT - ((RICH_MENU_HEIGHT - RICH_MENU_TAB_BAR_HEIGHT) // 2)}px;
      background-color: #F7F5F0;
      border-radius: 68px 68px 0 0;
      padding: 52px 56px;
      display: flex;
      flex-direction: column;
      justify-content: center;
      flex-shrink: 0;
    }}
    .bottom-sheet.is-tall {{
      height: {RICH_MENU_HEIGHT - (RICH_MENU_HEIGHT // 2)}px;
    }}
    .bottom-grid {{
      display: grid;
      gap: 40px;
      width: 100%;
      height: 100%;
    }}
    .bottom-grid.is-2col {{
      grid-template-columns: repeat(2, 1fr);
    }}
    .bottom-grid.is-3col {{
      grid-template-columns: repeat(3, 1fr);
      gap: 32px;
    }}
    .slot-card {{
      background-color: #FFFFFF;
      border: 3px solid #E6E2D8;
      border-radius: 44px;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      text-align: center;
      gap: 28px;
      padding: 36px 32px;
      box-shadow: 0 12px 28px rgba(28, 25, 23, 0.05);
      min-width: 0;
    }}
    .slot-card.is-accent {{
      background-color: #E8F0EC;
      border-color: #B7D2C5;
    }}
    .slot-card.slot-empty {{
      background-color: #EFECE6;
      border-style: dashed;
    }}
    .icon-badge {{
      width: 214px;
      height: 214px;
      border-radius: 48px;
      background-color: #E8F0EC;
      display: flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
    }}
    .icon-badge.is-white {{
      background-color: #FFFFFF;
      border: 2px solid #D4E4DC;
    }}
    .tile-copy {{
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 10px;
      max-width: 100%;
    }}
    .label-tile {{
      font-size: 62px;
      font-weight: 800;
      letter-spacing: -0.5px;
      line-height: 1.15;
      color: #1C1917;
    }}
    .label-tile.is-3col {{
      font-size: 56px;
    }}
    .sub-tile {{
      font-size: 38px;
      font-weight: 600;
      color: #57534E;
      line-height: 1.2;
      max-width: 100%;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }}
  </style>
</head>
<body>
{tab_bar_html}
{row1_html}
{row2_html}
</body>
</html>"""


def get_rich_menu_html(
    antigravity_enabled: Optional[bool] = None,
    tab: str = "main",
    eod_summary: Optional[Dict[str, Any]] = None,
    trust_summary: Optional[Dict[str, Any]] = None,
    *,
    layout: str = "2tab",
    store_name: Optional[str] = None,
) -> str:
    """
    Returns Rich Menu HTML (2500x1686) for Playwright rendering.
    - `layout="4tab"` uses the Warm Ivory (#F7F5F0) & Forest (#1B4332) 4-Tab theme.
    - `layout="2tab"` and `"3tab"` preserve legacy templates for backward-compatible unit tests.
    """
    raw_tab = str(tab or "main").strip().lower()
    raw_layout = str(layout or "2tab").strip().lower()
    if raw_layout == "4tab":
        return _get_rich_menu_html_4tab(
            antigravity_enabled=antigravity_enabled,
            tab=raw_tab,
            eod_summary=eod_summary,
            trust_summary=trust_summary,
            store_name=store_name,
        )

    clean_layout = "3tab" if raw_layout == "3tab" else "2tab"
    if raw_tab in ("sister_shop", "locked_default", "shop"):
        clean_tab = raw_tab
    else:
        clean_tab = "more" if raw_tab == "more" else "main"
    show_agy = True if antigravity_enabled is None else bool(antigravity_enabled)
    eod_info = get_latest_eod_hero_summary(eod_summary=eod_summary) if clean_tab == "main" else {"has_data": False}
    trust_info = get_latest_trust_hero_summary(trust_summary=trust_summary) if clean_tab == "more" else {"has_data": False}

    svg_hero_trend = (
        '<svg width="164" height="164" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<polygon points="32,10 51,21 51,43 32,54 13,43 13,21" stroke="#FFFFFF" stroke-width="4.2" fill="none"/>'
        '<path d="M32 10V32M32 32L51 21M32 32L13 21" stroke="#6EE7B7" stroke-width="3.4"/>'
        '<circle cx="32" cy="32" r="5.2" fill="#E5B95C"/>'
        "</svg>"
    )
    svg_view_arrow = (
        '<svg width="46" height="46" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M7 17L17 7M17 7H9M17 7V15" stroke="#072E23" stroke-width="2.7" stroke-linecap="round" stroke-linejoin="round"/>'
        "</svg>"
    )
    svg_workflow = (
        '<svg width="184" height="184" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<line x1="25" y1="18" x2="37" y2="18" stroke="#072E23" stroke-width="4.8" stroke-linecap="round"/>'
        '<line x1="27" y1="46" x2="39" y2="46" stroke="#072E23" stroke-width="4.8" stroke-linecap="round"/>'
        '<line x1="18" y1="25" x2="18" y2="37" stroke="#072E23" stroke-width="4.8" stroke-linecap="round"/>'
        '<line x1="46" y1="27" x2="46" y2="39" stroke="#072E23" stroke-width="4.8" stroke-linecap="round"/>'
        '<circle cx="18" cy="18" r="7.5" fill="#072E23"/>'
        '<circle cx="46" cy="18" r="7.5" stroke="#072E23" stroke-width="4.8" fill="#E5F5EE"/>'
        '<circle cx="18" cy="46" r="7.5" stroke="#072E23" stroke-width="4.8" fill="#E5F5EE"/>'
        '<circle cx="46" cy="46" r="7.5" fill="#072E23"/>'
        "</svg>"
    )
    svg_agentic = (
        '<svg width="184" height="184" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="8" y="12" width="48" height="40" rx="11" fill="#072E23"/>'
        '<path d="M19 25L28 32L19 39" stroke="#E5F5EE" stroke-width="4.8" stroke-linecap="round" stroke-linejoin="round"/>'
        '<line x1="32" y1="39" x2="45" y2="39" stroke="#E5F5EE" stroke-width="4.8" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_empty = (
        '<svg width="108" height="108" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<line x1="32" y1="16" x2="32" y2="48" stroke="#173B30" stroke-width="4.2" stroke-linecap="round"/>'
        '<line x1="16" y1="32" x2="48" y2="32" stroke="#173B30" stroke-width="4.2" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_empty_hero = (
        '<svg width="116" height="116" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<line x1="32" y1="16" x2="32" y2="48" stroke="#C2DED4" stroke-width="4.2" stroke-linecap="round"/>'
        '<line x1="16" y1="32" x2="48" y2="32" stroke="#C2DED4" stroke-width="4.2" stroke-linecap="round"/>'
        "</svg>"
    )

    if eod_info.get("has_data"):
        delta_cls = f"is-{eod_info.get('delta_sign', 'none')}"
        delta_html = (
            f'<span class="eod-pill-delta {delta_cls}">· {eod_info["delta_label"]}</span>'
            if eod_info.get("delta_label")
            else ""
        )
        date_html = (
            f'<span class="eod-pill-date">· {eod_info["date_label"]}</span>'
            if eod_info.get("date_label")
            else ""
        )
        eod_badge_html = f"""        <div class="hero-eod-badge">
          <span class="eod-pill-kicker">EOD</span>
          <span class="eod-pill-eq">{eod_info["formatted_equity"]}</span>
          {delta_html}
          {date_html}
        </div>"""
    else:
        eod_badge_html = ""

    svg_settings_shield = (
        '<svg width="184" height="184" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M32 10L50 18V33C50 44 41.5 52.5 32 55C22.5 52.5 14 44 14 33V18L32 10Z" stroke="#072E23" stroke-width="4.8" fill="#E5F5EE" stroke-linejoin="round"/>'
        '<circle cx="32" cy="31" r="6" stroke="#072E23" stroke-width="4.4"/>'
        '<path d="M32 21V24M32 38V41M22 31H25M39 31H42" stroke="#072E23" stroke-width="4.2" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_shop_bag = (
        '<svg width="164" height="164" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M16 23H48L45 52H19L16 23Z" stroke="#FFFFFF" stroke-width="4.4" stroke-linejoin="round" fill="rgba(110,231,183,0.18)"/>'
        '<path d="M24 23V18C24 13.5 27.5 10 32 10C36.5 10 40 13.5 40 18V23" stroke="#6EE7B7" stroke-width="4.4" stroke-linecap="round"/>'
        '<path d="M25 36L30 41L40 31" stroke="#E5B95C" stroke-width="4.6" stroke-linecap="round" stroke-linejoin="round"/>'
        "</svg>"
    )
    svg_broadcast = (
        '<svg width="184" height="184" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M14 27L42 15V47L14 35V27Z" stroke="#072E23" stroke-width="4.8" stroke-linejoin="round" fill="#E5F5EE"/>'
        '<path d="M22 38L26 50H32L29 40" stroke="#072E23" stroke-width="4.6" stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M48 24C51 27 51 35 48 38" stroke="#072E23" stroke-width="4.6" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_orders_box = (
        '<svg width="184" height="184" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="12" y="18" width="40" height="34" rx="8" stroke="#072E23" stroke-width="4.8" fill="#E5F5EE"/>'
        '<path d="M12 28H52" stroke="#072E23" stroke-width="4.8"/>'
        '<path d="M25 18V12H39V18" stroke="#072E23" stroke-width="4.8" stroke-linejoin="round"/>'
        '<path d="M24 40H40" stroke="#072E23" stroke-width="4.8" stroke-linecap="round"/>'
        "</svg>"
    )
    svg_oa_chat = (
        '<svg width="184" height="184" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M12 16C12 12.7 14.7 10 18 10H46C49.3 10 52 12.7 52 16V38C52 41.3 49.3 44 46 44H25L14 53V44H18C14.7 44 12 41.3 12 38V16Z" stroke="#072E23" stroke-width="4.8" stroke-linejoin="round" fill="#E5F5EE"/>'
        '<circle cx="24" cy="27" r="3.4" fill="#072E23"/>'
        '<circle cx="32" cy="27" r="3.4" fill="#072E23"/>'
        '<circle cx="40" cy="27" r="3.4" fill="#072E23"/>'
        "</svg>"
    )
    svg_lock = (
        '<svg width="200" height="200" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="14" y="28" width="36" height="26" rx="8" stroke="#6EE7B7" stroke-width="4.5" fill="rgba(16,66,53,0.7)"/>'
        '<path d="M22 28V20C22 14.5 26.5 10 32 10C37.5 10 42 14.5 42 20V28" stroke="#E5B95C" stroke-width="4.5" stroke-linecap="round"/>'
        '<circle cx="32" cy="40" r="4" fill="#FFFFFF"/>'
        "</svg>"
    )

    if clean_tab == "locked_default":
        return f"""<!DOCTYPE html>
<html lang="th"><head><meta charset="UTF-8"><style>
*{{box-sizing:border-box;margin:0;padding:0;font-family:"Noto Sans Thai","Inter",sans-serif;}}
body{{width:{RICH_MENU_WIDTH}px;height:{RICH_MENU_HEIGHT}px;background-color:#032D22;background-image:linear-gradient(135deg,#032D22 0%,#0D4F3E 100%);color:#fff;display:flex;align-items:center;justify-content:center;flex-direction:column;gap:44px;}}
.title{{font-size:112px;font-weight:800;letter-spacing:-1px;}}
.sub{{font-size:58px;color:#C2DED4;font-weight:600;}}
</style></head><body>{svg_lock}<div class="title">RichMeWell Admin · Private System</div><div class="sub">สำหรับเจ้าของระบบและผู้จัดการร้านที่ได้รับอนุญาตเท่านั้น</div></body></html>"""

    if clean_tab in ("shop", "sister_shop"):
        row1_html = f"""  <div class="hero-zone{' is-tall' if clean_tab == 'sister_shop' else ''}">
    <div class="slot-hero">
      <div class="hero-left">
        <div class="hero-orb">{svg_shop_bag}</div>
        <div class="hero-copy">
          <div class="label-hero">Manage<br>RichMeWell Shop</div>
          <div class="hero-eod-badge"><span class="eod-pill-kicker">SHOP</span><span class="eod-pill-eq">แคตตาล็อก · ออเดอร์ · ส่งพัสดุ</span></div>
        </div>
      </div>
      <div class="hero-cta-pill">
        <span>Open</span>
        {svg_view_arrow}
      </div>
    </div>
  </div>"""
        row2_html = f"""  <div class="bottom-sheet{' is-tall' if clean_tab == 'sister_shop' else ''}">
    <div class="bottom-grid">
      <div class="slot-card">
        <div class="icon-wrap">{svg_broadcast}</div>
        <div class="label-tile">Broadcast</div>
      </div>
      <div class="slot-card">
        <div class="icon-wrap">{svg_orders_box}</div>
        <div class="label-tile">Orders</div>
      </div>
      <div class="slot-card" style="background-color:#D8F3E5;">
        <div class="icon-wrap">{svg_oa_chat}</div>
        <div class="label-tile">ตอบแชทลูกค้า</div>
      </div>
    </div>
  </div>"""
    elif clean_tab == "main":
        row1_html = f"""  <div class="hero-zone">
    <div class="slot-hero">
      <div class="hero-left">
        <div class="hero-orb">{svg_hero_trend}</div>
        <div class="hero-copy">
          <div class="label-hero">Manage<br>Portfolio</div>
{eod_badge_html}
        </div>
      </div>
      <div class="hero-cta-pill">
        <span>View</span>
        {svg_view_arrow}
      </div>
    </div>
  </div>"""
        col2_html = (
            f"""      <div class="slot-card">
        <div class="icon-wrap">{svg_agentic}</div>
        <div class="label-tile">Agentic</div>
      </div>"""
            if show_agy
            else f"""      <div class="slot-card slot-empty">{svg_empty}</div>"""
        )
        col3_html = (
            f"""      <div class="slot-card" style="background-color:#D8F3E5;">
        <div class="icon-wrap">{svg_settings_shield}</div>
        <div class="label-tile">Settings &amp; สิทธิ์</div>
      </div>"""
            if clean_layout == "3tab"
            else f"""      <div class="slot-card slot-empty">{svg_empty}</div>"""
        )
        row2_html = f"""  <div class="bottom-sheet">
    <div class="bottom-grid">
      <div class="slot-card">
        <div class="icon-wrap">{svg_workflow}</div>
        <div class="label-tile">Workflow</div>
      </div>
{col2_html}
{col3_html}
    </div>
  </div>"""
    else:
        svg_hero_trust = (
            '<svg width="164" height="164" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
            '<path d="M32 49V27" stroke="#D8F3DC" stroke-width="4.4" stroke-linecap="round"/>'
            '<path d="M32 32C20 32 14.5 24.5 14.5 16C23.5 16 31 21.5 32 32Z" fill="#6EE7B7"/>'
            '<path d="M32 29C43 29 49.5 22.5 49.5 14C40.5 14 33 19.5 32 29Z" fill="#E5B95C"/>'
            '<path d="M21 49H43" stroke="#D8F3DC" stroke-width="4" stroke-linecap="round"/>'
            "</svg>"
        )
        svg_routine = (
            '<svg width="184" height="184" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
            '<rect x="12" y="14" width="40" height="38" rx="9" stroke="#072E23" stroke-width="4.8" fill="#E5F5EE"/>'
            '<line x1="22" y1="9" x2="22" y2="18" stroke="#072E23" stroke-width="4.8" stroke-linecap="round"/>'
            '<line x1="42" y1="9" x2="42" y2="18" stroke="#072E23" stroke-width="4.8" stroke-linecap="round"/>'
            '<path d="M22 33L28.5 39.5L42 26" stroke="#072E23" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>'
            "</svg>"
        )
        if trust_info.get("has_data"):
            pending_cls = "is-down" if trust_info.get("has_pending") else "is-up"
            trust_date_html = (
                f'<span class="eod-pill-date">· {trust_info["date_label"]}</span>'
                if trust_info.get("date_label")
                else ""
            )
            trust_badge_html = f"""        <div class="hero-eod-badge">
          <span class="eod-pill-kicker">FUND</span>
          <span class="eod-pill-eq">{trust_info["formatted_total"]}</span>
          <span class="eod-pill-delta {pending_cls}">· {trust_info["pending_label"]}</span>
          {trust_date_html}
        </div>"""
        else:
            trust_badge_html = ""
        row1_html = f"""  <div class="hero-zone">
    <div class="slot-hero">
      <div class="hero-left">
        <div class="hero-orb">{svg_hero_trust}</div>
        <div class="hero-copy">
          <div class="label-hero">Manage<br>Trust Fund</div>
{trust_badge_html}
        </div>
      </div>
      <div class="hero-cta-pill">
        <span>Open</span>
        {svg_view_arrow}
      </div>
    </div>
  </div>"""
        svg_admin_guide = (
            '<svg width="184" height="184" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">'
            '<path d="M16 11H40L50 21V53H16V11Z" stroke="#072E23" stroke-width="4.8" stroke-linejoin="round" fill="#E5F5EE"/>'
            '<path d="M40 11V21H50" stroke="#072E23" stroke-width="4.8" stroke-linejoin="round"/>'
            '<line x1="24" y1="31" x2="42" y2="31" stroke="#072E23" stroke-width="4.6" stroke-linecap="round"/>'
            '<line x1="24" y1="40" x2="38" y2="40" stroke="#072E23" stroke-width="4.6" stroke-linecap="round"/>'
            "</svg>"
        )
        trust_col3_html = (
            f"""      <div class="slot-card" style="background-color:#D8F3E5;">
        <div class="icon-wrap">{svg_settings_shield}</div>
        <div class="label-tile">Governance</div>
      </div>"""
            if clean_layout == "3tab"
            else f"""      <div class="slot-card slot-empty">{svg_empty}</div>"""
        )
        row2_html = f"""  <div class="bottom-sheet">
    <div class="bottom-grid">
      <div class="slot-card">
        <div class="icon-wrap">{svg_routine}</div>
        <div class="label-tile">Fund Routine</div>
      </div>
      <div class="slot-card">
        <div class="icon-wrap">{svg_admin_guide}</div>
        <div class="label-tile">Admin Guide</div>
      </div>
{trust_col3_html}
    </div>
  </div>"""

    if clean_tab == "sister_shop":
        tab_bar_html = ""
    elif clean_layout == "3tab":
        tab_bar_html = f"""  <div class="tab-bar-wrap">
    <div class="tab-track is-3tab">
      <div class="tab-pill {'is-active' if clean_tab == 'main' else 'is-inactive'}">Trade</div>
      <div class="tab-pill {'is-active' if clean_tab == 'more' else 'is-inactive'}">Trust</div>
      <div class="tab-pill {'is-active' if clean_tab == 'shop' else 'is-inactive'}">Shop</div>
    </div>
  </div>"""
    else:
        tab_bar_html = (
            """  <div class="tab-bar-wrap">
    <div class="tab-track">
      <div class="tab-pill is-active">Main</div>
      <div class="tab-pill is-inactive">More</div>
    </div>
  </div>"""
            if clean_tab == "main"
            else """  <div class="tab-bar-wrap">
    <div class="tab-track">
      <div class="tab-pill is-inactive">Main</div>
      <div class="tab-pill is-active">More</div>
    </div>
  </div>"""
        )

    return f"""<!DOCTYPE html>
<html lang="th">
<head>
  <meta charset="UTF-8">
  <style>
    * {{
      box-sizing: border-box;
      margin: 0;
      padding: 0;
      font-family: "Noto Sans Thai", "IBM Plex Sans Thai", "Sarabun", "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}
    body {{
      width: {RICH_MENU_WIDTH}px;
      height: {RICH_MENU_HEIGHT}px;
      background-color: #032D22;
      background-image:
        radial-gradient(circle at 90% 10%, rgba(56, 184, 148, 0.54) 0%, rgba(46, 165, 134, 0.22) 26%, rgba(10, 70, 54, 0) 56%),
        linear-gradient(135deg, #032D22 0%, #073A2C 45%, #0D4F3E 100%);
      color: #FFFFFF;
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }}

    .tab-bar-wrap {{
      width: {RICH_MENU_WIDTH}px;
      height: {RICH_MENU_TAB_BAR_HEIGHT}px;
      display: flex;
      align-items: flex-end;
      justify-content: center;
      padding: 46px 60px 10px 60px;
      flex-shrink: 0;
    }}
    .tab-track {{
      width: 920px;
      height: 144px;
      background-color: #104235;
      border: 3px solid rgba(255, 255, 255, 0.20);
      border-radius: 999px;
      padding: 12px;
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
    }}
    .tab-track.is-3tab {{
      width: 1320px;
      grid-template-columns: 1fr 1fr 1fr;
    }}
    .hero-zone.is-tall {{
      height: {RICH_MENU_HEIGHT // 2}px;
    }}
    .bottom-sheet.is-tall {{
      height: {RICH_MENU_HEIGHT - (RICH_MENU_HEIGHT // 2)}px;
    }}
    .tab-pill {{
      display: flex;
      align-items: center;
      justify-content: center;
      border-radius: 999px;
      font-size: 56px;
      font-weight: 700;
      letter-spacing: 0.2px;
    }}
    .tab-pill.is-active {{
      background-color: #ECFAF4;
      color: #072E23;
      box-shadow: 0 0 36px rgba(130, 245, 200, 0.42);
    }}
    .tab-pill.is-inactive {{
      background-color: #104235;
      color: #C2DED4;
      font-weight: 600;
    }}

    .hero-zone {{
      width: {RICH_MENU_WIDTH}px;
      height: {(RICH_MENU_HEIGHT - RICH_MENU_TAB_BAR_HEIGHT) // 2}px;
      padding: 0 96px;
      display: flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
    }}

    .slot-hero {{
      width: 100%;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 48px;
    }}

    .hero-left {{
      display: flex;
      align-items: center;
      gap: 54px;
      min-width: 0;
    }}

    .hero-orb {{
      width: 288px;
      height: 288px;
      border-radius: 50%;
      background-color: #1C5E4B;
      background-image: radial-gradient(circle at 30% 26%, #459D84 0%, #256E59 42%, #134436 82%, #0B3328 100%);
      border: 3px solid rgba(255, 255, 255, 0.24);
      box-shadow: inset 0 10px 24px rgba(255, 255, 255, 0.20), 0 24px 48px rgba(0, 0, 0, 0.34);
      display: flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
    }}

    .hero-copy {{
      display: flex;
      flex-direction: column;
      align-items: flex-start;
      gap: 32px;
    }}

    .label-hero {{
      font-size: 128px;
      font-weight: 800;
      letter-spacing: -2px;
      line-height: 1.03;
      color: #FFFFFF;
    }}

    .hero-eod-badge {{
      display: inline-flex;
      align-items: center;
      gap: 20px;
      background-color: #062D22;
      border: 2px solid rgba(130, 245, 200, 0.36);
      border-radius: 999px;
      padding: 20px 44px;
      box-shadow: 0 10px 26px rgba(0, 0, 0, 0.24);
    }}
    .eod-pill-kicker {{
      font-size: 52px;
      font-weight: 800;
      letter-spacing: 0.8px;
      color: #6EE7B7;
    }}
    .eod-pill-eq {{
      font-size: 60px;
      font-weight: 800;
      color: #FFFFFF;
    }}
    .eod-pill-delta {{
      font-size: 56px;
      font-weight: 700;
      color: #D0EAE0;
    }}
    .eod-pill-delta.is-up {{
      color: #6EE7B7;
    }}
    .eod-pill-delta.is-down {{
      color: #FCA5A5;
    }}
    .eod-pill-date {{
      font-size: 52px;
      font-weight: 600;
      color: #C2DED4;
    }}

    .hero-cta-pill {{
      background-color: #E8FBF3;
      color: #072E23;
      border-radius: 999px;
      padding: 34px 74px;
      display: inline-flex;
      align-items: center;
      gap: 20px;
      font-size: 62px;
      font-weight: 700;
      letter-spacing: -0.5px;
      box-shadow: 0 0 46px rgba(130, 245, 200, 0.42), 0 14px 32px rgba(0, 0, 0, 0.20);
      flex-shrink: 0;
    }}

    .slot-hero-empty {{
      width: 100%;
      height: 520px;
      border-radius: 52px;
      background-color: #0D4234;
      border: 3px solid rgba(194, 222, 212, 0.24);
      display: flex;
      align-items: center;
      justify-content: center;
    }}

    .bottom-sheet {{
      width: {RICH_MENU_WIDTH}px;
      height: {RICH_MENU_HEIGHT - RICH_MENU_TAB_BAR_HEIGHT - ((RICH_MENU_HEIGHT - RICH_MENU_TAB_BAR_HEIGHT) // 2)}px;
      background-color: #F4FAF8;
      border-radius: 72px 72px 0 0;
      padding: 52px 48px;
      display: flex;
      flex-direction: column;
      justify-content: center;
      flex-shrink: 0;
    }}

    .bottom-grid {{
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 36px;
      width: 100%;
      height: 100%;
    }}

    .slot-card {{
      background-color: #E5F5EE;
      border-radius: 44px;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      text-align: center;
      gap: 28px;
      padding: 32px;
    }}

    .slot-empty {{
      background-color: #DCE2DF;
    }}

    .icon-wrap {{
      display: flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
    }}

    .label-tile {{
      font-size: 62px;
      font-weight: 600;
      letter-spacing: -0.4px;
      line-height: 1.15;
      color: #072E23;
    }}
  </style>
</head>
<body>
{tab_bar_html}
{row1_html}
{row2_html}
</body>
</html>"""


class LineRichMenuService:
    """
    Manages creation, image uploading, and default assignment of LINE Rich Menu.
    """

    def __init__(self, token: Optional[str] = None):
        self.token = token or settings.LINE_CHANNEL_ACCESS_TOKEN
        self.is_simulation = settings.LINE_SIMULATION_MODE or not self.token or self.token == "mock_line_channel_token"

    async def list_rich_menus(self) -> List[Dict[str, Any]]:
        """Lists all active rich menus from LINE API."""
        if self.is_simulation:
            logger.info("[LINE RichMenu] Simulating list_rich_menus")
            return []

        url = "https://api.line.me/v2/bot/richmenu/list"
        headers = {"Authorization": f"Bearer {self.token}"}
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 200:
                return resp.json().get("richmenus", [])
            logger.error(f"[LINE RichMenu] List failed ({resp.status_code}): {resp.text}")
            return []

    async def create_rich_menu(self, spec: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """Creates a rich menu resource in LINE and returns its richMenuId."""
        payload = spec or get_homelab_rich_menu_spec()

        if self.is_simulation:
            logger.info(f"[LINE RichMenu] Simulating create_rich_menu: {payload.get('name')}")
            return "richmenu-simulated-id-homelab"

        url = "https://api.line.me/v2/bot/richmenu"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json"
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code in (200, 201):
                menu_id = resp.json().get("richMenuId")
                logger.info(f"[LINE RichMenu] Created richMenuId: {menu_id}")
                return menu_id
            logger.error(f"[LINE RichMenu] Creation failed ({resp.status_code}): {resp.text}")
            return None

    async def upload_rich_menu_image(self, rich_menu_id: str, image_bytes: bytes, content_type: str = "image/png") -> bool:
        """Uploads PNG/JPEG image data to a created richMenuId."""
        if self.is_simulation:
            logger.info(f"[LINE RichMenu] Simulating upload_rich_menu_image for {rich_menu_id} ({len(image_bytes)} bytes)")
            return True

        url = f"https://api-data.line.me/v2/bot/richmenu/{rich_menu_id}/content"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": content_type
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, content=image_bytes)
            if resp.status_code == 200:
                logger.info(f"[LINE RichMenu] Successfully uploaded image for {rich_menu_id}")
                return True
            logger.error(f"[LINE RichMenu] Image upload failed ({resp.status_code}): {resp.text}")
            return False

    async def set_default_rich_menu(self, rich_menu_id: str) -> bool:
        """Links the rich menu as default for all users."""
        if self.is_simulation:
            logger.info(f"[LINE RichMenu] Simulating set_default_rich_menu: {rich_menu_id}")
            return True

        url = f"https://api.line.me/v2/bot/user/all/richmenu/{rich_menu_id}"
        headers = {"Authorization": f"Bearer {self.token}"}
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, headers=headers)
            if resp.status_code == 200:
                logger.info(f"[LINE RichMenu] Set default rich menu to {rich_menu_id}")
                return True
            logger.error(f"[LINE RichMenu] Set default failed ({resp.status_code}): {resp.text}")
            return False

    async def link_rich_menu_to_user(self, user_id: str, rich_menu_id: str) -> bool:
        """Links a specific rich menu directly to an individual LINE userId (per-user RBAC)."""
        clean_uid = str(user_id or "").strip()
        if not clean_uid or not rich_menu_id:
            return False
        if self.is_simulation:
            logger.info(f"[LINE RichMenu] Simulating link_rich_menu_to_user: {clean_uid} -> {rich_menu_id}")
            return True

        url = f"https://api.line.me/v2/bot/user/{clean_uid}/richmenu/{rich_menu_id}"
        headers = {"Authorization": f"Bearer {self.token}"}
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, headers=headers)
            if resp.status_code == 200:
                logger.info(f"[LINE RichMenu] Linked {rich_menu_id} -> user {clean_uid}")
                return True
            logger.warning(
                "[LINE RichMenu] Link user %s -> %s returned (%s): %s",
                clean_uid,
                rich_menu_id,
                resp.status_code,
                resp.text,
            )
            return False

    async def unlink_rich_menu_from_user(self, user_id: str) -> bool:
        """Unlinks any per-user rich menu from a LINE userId so they fall back to locked default."""
        clean_uid = str(user_id or "").strip()
        if not clean_uid:
            return False
        if self.is_simulation:
            logger.info(f"[LINE RichMenu] Simulating unlink_rich_menu_from_user: {clean_uid}")
            return True

        url = f"https://api.line.me/v2/bot/user/{clean_uid}/richmenu"
        headers = {"Authorization": f"Bearer {self.token}"}
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.delete(url, headers=headers)
            if resp.status_code in (200, 404):
                logger.info(f"[LINE RichMenu] Unlinked rich menu for user {clean_uid} (status={resp.status_code})")
                return True
            logger.warning(
                "[LINE RichMenu] Unlink user %s returned (%s): %s",
                clean_uid,
                resp.status_code,
                resp.text,
            )
            return False

    async def delete_rich_menu(self, rich_menu_id: str) -> bool:
        """Deletes a rich menu from LINE API."""
        if self.is_simulation:
            logger.info(f"[LINE RichMenu] Simulating delete_rich_menu: {rich_menu_id}")
            return True

        url = f"https://api.line.me/v2/bot/richmenu/{rich_menu_id}"
        headers = {"Authorization": f"Bearer {self.token}"}
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.delete(url, headers=headers)
            return resp.status_code == 200

    async def list_rich_menu_aliases(self) -> List[Dict[str, Any]]:
        """Lists existing rich menu aliases from LINE API."""
        if self.is_simulation:
            logger.info("[LINE RichMenu] Simulating list_rich_menu_aliases")
            return []

        url = "https://api.line.me/v2/bot/richmenu/alias/list"
        headers = {"Authorization": f"Bearer {self.token}"}
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 200:
                return resp.json().get("aliases", [])
            logger.error(f"[LINE RichMenu] Alias list failed ({resp.status_code}): {resp.text}")
            return []

    async def upsert_rich_menu_alias(self, alias_id: str, rich_menu_id: str) -> bool:
        """Creates or updates a LINE Rich Menu Alias (`richMenuAliasId` -> `richMenuId`)."""
        if self.is_simulation:
            logger.info(f"[LINE RichMenu] Simulating upsert_rich_menu_alias {alias_id} -> {rich_menu_id}")
            return True

        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            update_url = f"https://api.line.me/v2/bot/richmenu/alias/{alias_id}"
            resp = await client.post(update_url, headers=headers, json={"richMenuId": rich_menu_id})
            if resp.status_code == 200:
                logger.info(f"[LINE RichMenu] Updated alias {alias_id} -> {rich_menu_id}")
                return True
            if resp.status_code == 404:
                create_url = "https://api.line.me/v2/bot/richmenu/alias"
                c_resp = await client.post(
                    create_url,
                    headers=headers,
                    json={"richMenuAliasId": alias_id, "richMenuId": rich_menu_id},
                )
                if c_resp.status_code in (200, 201):
                    logger.info(f"[LINE RichMenu] Created alias {alias_id} -> {rich_menu_id}")
                    return True
                logger.error(f"[LINE RichMenu] Alias create failed ({c_resp.status_code}): {c_resp.text}")
                return False
            logger.error(f"[LINE RichMenu] Alias update failed ({resp.status_code}): {resp.text}")
            return False


async def _render_rich_menu_jpeg(
    output_path: Path,
    *,
    tab: str = "main",
    quality: int = 85,
    eod_summary: Optional[Dict[str, Any]] = None,
    trust_summary: Optional[Dict[str, Any]] = None,
    layout: str = "2tab",
    store_name: Optional[str] = None,
    antigravity_enabled: Optional[bool] = None,
) -> Path:
    """Render Rich Menu HTML template into a compressed JPEG <= 1 MB via Playwright."""
    from playwright.async_api import async_playwright

    html_content = get_rich_menu_html(
        antigravity_enabled=antigravity_enabled,
        tab=tab,
        eod_summary=eod_summary,
        trust_summary=trust_summary,
        layout=layout,
        store_name=store_name,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    launch_kwargs: Dict[str, Any] = {"headless": True}
    if os.path.exists("/usr/bin/google-chrome"):
        launch_kwargs["executable_path"] = "/usr/bin/google-chrome"

    async with async_playwright() as p:
        browser = await p.chromium.launch(**launch_kwargs)
        context = await browser.new_context(
            viewport={"width": RICH_MENU_WIDTH, "height": RICH_MENU_HEIGHT},
            device_scale_factor=1.0,
        )
        page = await context.new_page()
        await page.set_content(html_content, wait_until="networkidle")
        await page.screenshot(
            path=str(output_path),
            type="jpeg",
            quality=quality,
            clip={"x": 0, "y": 0, "width": RICH_MENU_WIDTH, "height": RICH_MENU_HEIGHT},
        )
        await browser.close()
    return output_path


async def render_rich_menu_image(
    output_path: Path,
    *,
    tab: str = "main",
    quality: int = 85,
    eod_summary: Optional[Dict[str, Any]] = None,
    trust_summary: Optional[Dict[str, Any]] = None,
    layout: str = "4tab",
    store_name: Optional[str] = None,
    antigravity_enabled: Optional[bool] = None,
) -> Path:
    """Public helper to render a Rich Menu image (defaulting to the 4-tab Warm Ivory & Forest layout)."""
    return await _render_rich_menu_jpeg(
        output_path,
        tab=tab,
        quality=quality,
        eod_summary=eod_summary,
        trust_summary=trust_summary,
        layout=layout,
        store_name=store_name,
        antigravity_enabled=antigravity_enabled,
    )


def _parse_uids_from_settings_kv(
    kv: Dict[str, str],
    *,
    default_owner: str,
    default_sister: str,
    staff_manager_uids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    owner_uid = kv.get("trust_owner_admin_uid") or default_owner
    sister_uid = default_sister
    shop_manager_uids: List[str] = [sister_uid] if (sister_uid and sister_uid != owner_uid) else []

    parsed_allowed: Optional[List[str]] = None
    if "shop_allowed_admin_uids_json" in kv:
        try:
            parsed = json.loads(kv["shop_allowed_admin_uids_json"])
            if isinstance(parsed, list):
                parsed_allowed = [str(x).strip() for x in parsed if str(x or "").strip()]
        except Exception:
            parsed_allowed = None

    if parsed_allowed is not None:
        shop_manager_uids = []
        for u in parsed_allowed:
            if u and u != owner_uid and u not in shop_manager_uids:
                shop_manager_uids.append(u)
        raw_sister = kv.get("shop_sister_admin_uid", "").strip() if "shop_sister_admin_uid" in kv else ""
        if raw_sister and raw_sister in shop_manager_uids:
            sister_uid = raw_sister
        else:
            sister_uid = shop_manager_uids[0] if shop_manager_uids else ""
    elif staff_manager_uids is not None:
        shop_manager_uids = []
        for u in staff_manager_uids:
            if u and u != owner_uid and u not in shop_manager_uids:
                shop_manager_uids.append(u)
        raw_sister = kv.get("shop_sister_admin_uid", "").strip() if "shop_sister_admin_uid" in kv else ""
        if raw_sister and raw_sister in shop_manager_uids:
            sister_uid = raw_sister
        else:
            sister_uid = shop_manager_uids[0] if shop_manager_uids else ""
    else:
        if "shop_sister_admin_uid" in kv:
            sister_uid = kv["shop_sister_admin_uid"]
        shop_manager_uids = [sister_uid] if (sister_uid and sister_uid != owner_uid) else []

    return {
        "owner_uid": owner_uid,
        "sister_uid": sister_uid,
        "shop_manager_uids": shop_manager_uids,
    }


def _read_uids_from_shop_sqlite(
    db_file: Path,
    *,
    default_owner: str,
    default_sister: str,
) -> Optional[Dict[str, Any]]:
    if not db_file.is_file():
        return None
    try:
        import sqlite3

        conn = sqlite3.connect(str(db_file), timeout=5.0)
        try:
            tables = {
                str(r[0])
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "shop_settings" not in tables and "shop_staff" not in tables:
                return None

            kv: Dict[str, str] = {}
            if "shop_settings" in tables:
                rows = conn.execute(
                    """
                    SELECT key, value FROM shop_settings
                    WHERE key IN ('trust_owner_admin_uid', 'shop_sister_admin_uid', 'shop_allowed_admin_uids_json')
                    """
                ).fetchall()
                kv = {str(k): str(v or "").strip() for k, v in rows}

            staff_managers: Optional[List[str]] = None
            staff_owner = ""
            if "shop_staff" in tables:
                s_rows = conn.execute(
                    "SELECT line_uid, role, can_manage_shop FROM shop_staff ORDER BY rowid ASC"
                ).fetchall()
                if s_rows:
                    staff_managers = []
                    for s_uid, s_role, can_mgr in s_rows:
                        cu = str(s_uid or "").strip()
                        if not cu:
                            continue
                        if str(s_role or "").strip().upper() == "OWNER" and not staff_owner:
                            staff_owner = cu
                        elif int(can_mgr or 0) == 1:
                            staff_managers.append(cu)

            if not kv and staff_managers is None:
                return None
            eff_default_owner = kv.get("trust_owner_admin_uid") or staff_owner or default_owner
            return _parse_uids_from_settings_kv(
                kv,
                default_owner=eff_default_owner,
                default_sister=default_sister,
                staff_manager_uids=staff_managers,
            )
        finally:
            conn.close()
    except Exception as exc:
        logger.debug("Fallback reading governance UIDs from Shop DB (%s): %s", db_file, exc)
        return None


def resolve_admin_uids_for_rich_menu(
    trust_db_path: Optional[Path] = None,
    *,
    shop_db_path: Optional[Path] = None,
    transport: Any = None,
) -> Dict[str, Any]:
    """Read Owner, primary Shop Manager & all Shop Manager LINE UIDs from a14s-shop (:8095 -> a14s_shop.db) with fallback to a14s_trust.db."""
    owner_uid = (
        (getattr(settings, "LINE_ADMIN_USER_ID", None) or "").strip()
        or os.environ.get("TRUST_OWNER_ADMIN_UID", "").strip()
        or DEFAULT_OWNER_UID
    )
    sister_uid = os.environ.get("SHOP_SISTER_ADMIN_UID", "").strip() or DEFAULT_SISTER_UID
    shop_manager_uids: List[str] = [sister_uid] if (sister_uid and sister_uid != owner_uid) else []

    if shop_db_path is None and trust_db_path is None:
        state = _fetch_shop_governance_state_sync(transport=transport)
        if state:
            gov = state.get("governance") or {}
            eff_owner = str(gov.get("trust_owner_admin_uid") or "").strip() or owner_uid
            raw_mgrs = gov.get("shop_manager_uids")
            if isinstance(raw_mgrs, list):
                eff_mgrs = []
                for u in raw_mgrs:
                    cu = str(u or "").strip()
                    if cu and cu != eff_owner and cu not in eff_mgrs:
                        eff_mgrs.append(cu)
            else:
                eff_mgrs = []
                for u in (gov.get("shop_allowed_admin_uids") or []):
                    cu = str(u or "").strip()
                    if cu and cu != eff_owner and cu not in eff_mgrs:
                        eff_mgrs.append(cu)
            raw_sis = str(gov.get("shop_sister_admin_uid") or "").strip()
            eff_sis = raw_sis if raw_sis in eff_mgrs else (eff_mgrs[0] if eff_mgrs else "")
            return {
                "owner_uid": eff_owner,
                "sister_uid": eff_sis,
                "shop_manager_uids": eff_mgrs,
            }

    if shop_db_path is not None:
        from_shop = _read_uids_from_shop_sqlite(
            Path(shop_db_path),
            default_owner=owner_uid,
            default_sister=sister_uid,
        )
        if from_shop is not None:
            return from_shop
    elif _can_use_default_shop_db(trust_db_path):
        from_shop = _read_uids_from_shop_sqlite(
            SHOP_DB_DEFAULT_PATH,
            default_owner=owner_uid,
            default_sister=sister_uid,
        )
        if from_shop is not None:
            return from_shop

    db_file = Path(trust_db_path) if trust_db_path else TRUST_DB_DEFAULT_PATH
    if db_file.is_file():
        try:
            import sqlite3

            conn = sqlite3.connect(str(db_file), timeout=5.0)
            try:
                rows = conn.execute(
                    """
                    SELECT key, value FROM system_settings
                    WHERE key IN ('trust_owner_admin_uid', 'shop_sister_admin_uid', 'shop_allowed_admin_uids_json')
                    """
                ).fetchall()
                kv = {str(k): str(v or "").strip() for k, v in rows}
                return _parse_uids_from_settings_kv(
                    kv,
                    default_owner=owner_uid,
                    default_sister=sister_uid,
                )
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("Fallback reading governance UIDs from Trust DB: %s", exc)
    return {
        "owner_uid": owner_uid,
        "sister_uid": sister_uid,
        "shop_manager_uids": shop_manager_uids,
    }


def read_rich_menu_registry(registry_path: Optional[Path] = None) -> Dict[str, Any]:
    path = Path(registry_path) if registry_path else DEFAULT_REGISTRY_PATH
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_LEGACY_ADMIN_RICH_MENU_NAMES = frozenset(
    {
        "a14s-admin Private System (Default)",
        "a14s-admin Shop-Only (Sister)",
        "a14s-admin Owner Tab 1 (Trade)",
        "a14s-admin Owner Tab 2 (Trust)",
        "a14s-admin Owner Tab 3 (Shop)",
        "a14s-admin Owner Tab 4 (Chapter)",
    }
)


async def sync_per_user_admin_rich_menus(
    service: Optional[LineRichMenuService] = None,
    *,
    replace_all: bool = True,
    quality: int = 85,
    eod_summary: Optional[Dict[str, Any]] = None,
    output_dir: Optional[Path] = None,
    registry_path: Optional[Path] = None,
    trust_db_path: Optional[Path] = None,
    shop_db_path: Optional[Path] = None,
    owner_uid: Optional[str] = None,
    sister_uid: Optional[str] = None,
    shop_manager_uids: Optional[List[str]] = None,
    store_name: Optional[str] = None,
    layout: str = "4tab",
    render_fn: Any = None,
) -> Dict[str, Any]:
    """Create & link Per-User Rich Menus for RichMeWell Admin: Owner (4 tabs Trade|Trust|Shop|Chapter), Shop Managers (Shop-Only), Default (Locked)."""
    svc = service or LineRichMenuService()
    if svc.is_simulation:
        return {"refreshed": False, "reason": "simulation_mode"}

    eff_layout = "3tab" if str(layout or "4tab").strip().lower() == "3tab" else "4tab"
    base_dir = Path(output_dir) if output_dir else Path("data")
    reg_file = Path(registry_path) if registry_path else DEFAULT_REGISTRY_PATH
    prev_reg = read_rich_menu_registry(registry_path=reg_file)

    uids = resolve_admin_uids_for_rich_menu(trust_db_path=trust_db_path, shop_db_path=shop_db_path)
    eff_owner = (owner_uid if owner_uid is not None else uids["owner_uid"]).strip()
    eff_store_name = (
        store_name.strip()
        if store_name is not None and store_name.strip()
        else resolve_shop_store_name(trust_db_path=trust_db_path, shop_db_path=shop_db_path)
    )

    eff_managers: List[str] = []
    if shop_manager_uids is not None:
        for u in shop_manager_uids:
            cu = str(u or "").strip()
            if cu and cu != eff_owner and cu not in eff_managers:
                eff_managers.append(cu)
        cand_sis = sister_uid.strip() if sister_uid is not None else ""
        if cand_sis and cand_sis in eff_managers:
            eff_sister = cand_sis
        else:
            eff_sister = eff_managers[0] if eff_managers else ""
    elif sister_uid is not None:
        eff_sister = sister_uid.strip()
        if eff_sister and eff_sister != eff_owner:
            eff_managers.append(eff_sister)
    else:
        for u in uids.get("shop_manager_uids") or []:
            cu = str(u or "").strip()
            if cu and cu != eff_owner and cu not in eff_managers:
                eff_managers.append(cu)
        eff_sister = str(uids.get("sister_uid") or "").strip()
        if eff_sister not in eff_managers:
            eff_sister = eff_managers[0] if eff_managers else ""

    renderer = render_fn or _render_rich_menu_jpeg
    spec_main = get_homelab_rich_menu_spec(tab="main", layout=eff_layout, store_name=eff_store_name)
    spec_more = get_homelab_rich_menu_spec(tab="more", layout=eff_layout, store_name=eff_store_name)
    spec_shop = get_homelab_rich_menu_spec(tab="shop", layout=eff_layout, store_name=eff_store_name)
    spec_sister = get_homelab_rich_menu_spec(tab="sister_shop", layout=eff_layout, store_name=eff_store_name)
    spec_locked = get_homelab_rich_menu_spec(tab="locked_default", layout=eff_layout, store_name=eff_store_name)

    items_to_build: List[tuple[str, str, Dict[str, Any], Optional[str]]] = [
        ("main", "rich_menu_owner_trade_2500x1686.jpg", spec_main, RICH_MENU_ALIAS_MAIN),
        ("more", "rich_menu_owner_trust_2500x1686.jpg", spec_more, RICH_MENU_ALIAS_MORE),
        ("shop", "rich_menu_owner_shop_2500x1686.jpg", spec_shop, RICH_MENU_ALIAS_SHOP),
    ]
    target_names = {
        spec_main.get("name"),
        spec_more.get("name"),
        spec_shop.get("name"),
        spec_sister.get("name"),
        spec_locked.get("name"),
        *_LEGACY_ADMIN_RICH_MENU_NAMES,
    }
    if eff_layout == "4tab":
        spec_access = get_homelab_rich_menu_spec(tab="access", layout=eff_layout, store_name=eff_store_name)
        target_names.add(spec_access.get("name"))
        items_to_build.append(
            ("access", "rich_menu_owner_access_2500x1686.jpg", spec_access, RICH_MENU_ALIAS_ACCESS)
        )
    items_to_build.extend(
        [
            ("sister_shop", "rich_menu_sister_shop_2500x1686.jpg", spec_sister, None),
            ("locked_default", "rich_menu_locked_default_2500x1686.jpg", spec_locked, None),
        ]
    )

    existing_before = await svc.list_rich_menus()
    created_ids: Dict[str, str] = {}

    for tab_key, filename, spec, alias_id in items_to_build:
        img_path = base_dir / filename
        try:
            await renderer(
                img_path,
                tab=tab_key,
                quality=quality,
                eod_summary=eod_summary,
                layout=eff_layout,
                store_name=eff_store_name,
            )
        except TypeError:
            try:
                await renderer(img_path, tab=tab_key, quality=quality, eod_summary=eod_summary, layout=eff_layout)
            except TypeError:
                await renderer(img_path, tab=tab_key, quality=quality, eod_summary=eod_summary)
        menu_id = await svc.create_rich_menu(spec)
        if not menu_id:
            return {"refreshed": False, "reason": f"create_failed_{tab_key}"}
        if not await svc.upload_rich_menu_image(menu_id, img_path.read_bytes(), content_type="image/jpeg"):
            return {"refreshed": False, "reason": f"upload_failed_{tab_key}"}
        if alias_id:
            if not await svc.upsert_rich_menu_alias(alias_id, menu_id):
                return {"refreshed": False, "reason": f"alias_failed_{tab_key}"}
        created_ids[tab_key] = menu_id

    if not await svc.set_default_rich_menu(created_ids["locked_default"]):
        return {"refreshed": False, "reason": "set_default_failed", "menu_ids": created_ids}

    owner_linked = bool(eff_owner and await svc.link_rich_menu_to_user(eff_owner, created_ids["main"]))
    linked_managers: List[str] = []
    for m_uid in eff_managers:
        if await svc.link_rich_menu_to_user(m_uid, created_ids["sister_shop"]):
            linked_managers.append(m_uid)
    sister_linked = bool(
        (eff_sister and eff_sister in linked_managers)
        or (not eff_sister and len(linked_managers) > 0)
    )

    # Unlink any previously-linked Shop Manager UID that has been unchecked/revoked
    prev_managers: List[str] = []
    raw_prev_list = prev_reg.get("shop_manager_uids")
    if isinstance(raw_prev_list, list):
        for u in raw_prev_list:
            cu = str(u or "").strip()
            if cu and cu not in prev_managers:
                prev_managers.append(cu)
    legacy_prev_sister = str(prev_reg.get("sister_uid") or "").strip()
    if legacy_prev_sister and legacy_prev_sister not in prev_managers:
        prev_managers.append(legacy_prev_sister)

    active_uids = set(eff_managers)
    if eff_owner:
        active_uids.add(eff_owner)
    unlinked_managers: List[str] = []
    for old_uid in prev_managers:
        if old_uid and old_uid not in active_uids:
            if await svc.unlink_rich_menu_from_user(old_uid):
                unlinked_managers.append(old_uid)

    new_id_set = set(created_ids.values())
    deleted_ids: List[str] = []
    for old_menu in existing_before:
        old_id = str(old_menu.get("richMenuId") or "")
        if not old_id or old_id in new_id_set:
            continue
        if replace_all or old_menu.get("name") in target_names:
            if await svc.delete_rich_menu(old_id):
                deleted_ids.append(old_id)

    registry_payload = {
        "layout": eff_layout,
        "shop_store_name": eff_store_name,
        "owner_uid": eff_owner,
        "sister_uid": eff_sister,
        "shop_manager_uids": eff_managers,
        "owner_main_id": created_ids["main"],
        "owner_more_id": created_ids["more"],
        "owner_shop_id": created_ids["shop"],
        "owner_access_id": created_ids.get("access", ""),
        "sister_shop_id": created_ids["sister_shop"],
        "locked_default_id": created_ids["locked_default"],
        "owner_linked": owner_linked,
        "sister_linked": sister_linked,
        "linked_manager_uids": linked_managers,
        "unlinked_manager_uids": unlinked_managers,
    }
    reg_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_reg = reg_file.with_suffix(f"{reg_file.suffix}.tmp.{os.getpid()}")
    tmp_reg.write_text(json.dumps(registry_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_reg, reg_file)

    hero_meta = get_latest_eod_hero_summary(eod_summary=eod_summary)
    return {
        "refreshed": True,
        "layout": eff_layout,
        "shop_store_name": eff_store_name,
        "menu_ids": created_ids,
        "deleted_ids": deleted_ids,
        "owner_uid": eff_owner,
        "owner_linked": owner_linked,
        "sister_uid": eff_sister,
        "sister_linked": sister_linked,
        "shop_manager_uids": eff_managers,
        "linked_manager_uids": linked_managers,
        "unlinked_manager_uids": unlinked_managers,
        "registry_path": str(reg_file),
        "badge_text": hero_meta.get("badge_text", ""),
    }


async def refresh_rich_menu_after_eod(
    service: Optional[LineRichMenuService] = None,
    *,
    replace_all: bool = True,
    quality: int = 85,
    eod_summary: Optional[Dict[str, Any]] = None,
    output_dir: Optional[Path] = None,
    render_fn: Any = None,
    layout: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Re-render Rich Menu images with the latest EOD Net Equity and upload to LINE OA.

    Zero LINE Push Message quota is used (Rich Menu image upload, alias, and user linking are free Management APIs).
    Preserves 2-tab mode when called by legacy unit tests unless `layout="4tab"`/`"3tab"` or live registry exists.
    """
    svc = service or LineRichMenuService()
    if svc.is_simulation or (service is None and bool(os.environ.get("PYTEST_CURRENT_TEST"))):
        logger.info("[LINE RichMenu] Skipping post-EOD auto-refresh in simulation/test mode")
        return {"refreshed": False, "reason": "simulation_mode"}

    eff_layout = layout
    if eff_layout is None:
        if service is None and render_fn is None and DEFAULT_REGISTRY_PATH.is_file():
            reg = read_rich_menu_registry()
            eff_layout = str(reg.get("layout") or "4tab").strip().lower()
        else:
            eff_layout = "2tab"

    if eff_layout in ("3tab", "4tab"):
        return await sync_per_user_admin_rich_menus(
            service=svc,
            replace_all=replace_all,
            quality=quality,
            eod_summary=eod_summary,
            output_dir=output_dir,
            layout=eff_layout,
            render_fn=render_fn,
        )

    base_dir = Path(output_dir) if output_dir else Path("data")
    renderer = render_fn or _render_rich_menu_jpeg
    spec_main = get_homelab_rich_menu_spec(tab="main")
    spec_more = get_homelab_rich_menu_spec(tab="more")
    target_names = {spec_main.get("name"), spec_more.get("name")}
    existing_before = await svc.list_rich_menus()

    created_ids: Dict[str, str] = {}
    for tab_key, filename, spec, alias_id in (
        ("main", "rich_menu_tab1_2500x1686.jpg", spec_main, RICH_MENU_ALIAS_MAIN),
        ("more", "rich_menu_tab2_2500x1686.jpg", spec_more, RICH_MENU_ALIAS_MORE),
    ):
        img_path = base_dir / filename
        await renderer(img_path, tab=tab_key, quality=quality, eod_summary=eod_summary)
        menu_id = await svc.create_rich_menu(spec)
        if not menu_id:
            return {"refreshed": False, "reason": f"create_failed_{tab_key}"}
        uploaded = await svc.upload_rich_menu_image(menu_id, img_path.read_bytes(), content_type="image/jpeg")
        if not uploaded:
            return {"refreshed": False, "reason": f"upload_failed_{tab_key}"}
        aliased = await svc.upsert_rich_menu_alias(alias_id, menu_id)
        if not aliased:
            return {"refreshed": False, "reason": f"alias_failed_{tab_key}"}
        created_ids[tab_key] = menu_id

    set_def = await svc.set_default_rich_menu(created_ids["main"])
    if not set_def:
        return {"refreshed": False, "reason": "set_default_failed", "menu_ids": created_ids}

    new_id_set = set(created_ids.values())
    deleted_ids: List[str] = []
    for old_menu in existing_before:
        old_id = str(old_menu.get("richMenuId") or "")
        if not old_id or old_id in new_id_set:
            continue
        if replace_all or old_menu.get("name") in target_names:
            if await svc.delete_rich_menu(old_id):
                deleted_ids.append(old_id)

    hero_meta = get_latest_eod_hero_summary(eod_summary=eod_summary)
    logger.info(
        "[LINE RichMenu] Post-EOD refresh complete: main=%s more=%s deleted=%d badge=%r",
        created_ids["main"],
        created_ids["more"],
        len(deleted_ids),
        hero_meta.get("badge_text"),
    )
    return {
        "refreshed": True,
        "menu_ids": created_ids,
        "deleted_ids": deleted_ids,
        "badge_text": hero_meta.get("badge_text", ""),
    }
