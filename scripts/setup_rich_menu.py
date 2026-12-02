#!/usr/bin/env python3
"""
scripts/setup_rich_menu.py — Per-User Rich Menu Generator & Setup for RichMeWell Admin (@678clhio).

Creates, renders, uploads, and links:
- Owner: 4-Tab Switchable Rich Menu (Trade | Trust | Shop | Chapter — โควต้า LINE 4 OA)
- Shop Managers (Sister & non-investor Shop Staff): Shop-Only single Rich Menu (Manage <store>, Broadcast, Orders, ตอบแชทลูกค้า)
- Default: Locked Private System Rich Menu for unauthorized friends
"""

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from app.services.line_cli.rich_menu import (
    DEFAULT_REGISTRY_PATH,
    LineRichMenuService,
    RICH_MENU_ALIAS_ACCESS,
    RICH_MENU_ALIAS_MAIN,
    RICH_MENU_ALIAS_MORE,
    RICH_MENU_ALIAS_SHOP,
    RICH_MENU_HEIGHT,
    RICH_MENU_WIDTH,
    _render_rich_menu_jpeg,
    get_homelab_rich_menu_spec,
    resolve_admin_uids_for_rich_menu,
    resolve_shop_store_name,
    sync_per_user_admin_rich_menus,
)


async def main() -> int:
    parser = argparse.ArgumentParser(description="Generate and link Per-User Rich Menus for RichMeWell Admin")
    parser.add_argument("--render-only", action="store_true", help="Only render images locally")
    parser.add_argument("--dry-run", action="store_true", help="Print schema summary without calling LINE API")
    parser.add_argument("--layout", choices=("4tab", "3tab"), default="4tab", help="Owner Rich Menu tab layout (default 4tab)")
    parser.add_argument("--output-dir", type=str, default=None, help="Directory for rendered JPEG previews (default data/)")
    parser.add_argument("--list", action="store_true", help="List existing rich menus and exit")
    parser.add_argument("--delete-id", type=str, default=None, help="Delete one rich menu by id and exit")
    parser.add_argument("--replace-all", action="store_true", help="Delete previous menus after activating new ones")
    parser.add_argument("--quality", type=int, default=85, help="JPEG quality (default 85)")
    args = parser.parse_args()

    service = LineRichMenuService()
    if args.list:
        menus = await service.list_rich_menus()
        if not menus:
            print("📭 No rich menus on this OA.")
        for m in menus:
            print(f"  {m.get('richMenuId')}  name={m.get('name')!r}  size={m.get('size')}")
        return 0

    if args.delete_id:
        ok = await service.delete_rich_menu(args.delete_id)
        print(("✅ deleted " if ok else "❌ delete failed ") + args.delete_id)
        return 0 if ok else 1

    out_dir = Path(args.output_dir) if args.output_dir else (ROOT_DIR / "data")
    layout = args.layout

    if args.render_only or args.dry_run:
        store_name = resolve_shop_store_name()
        specs = {
            "owner_trade": get_homelab_rich_menu_spec(tab="main", layout=layout, store_name=store_name),
            "owner_trust": get_homelab_rich_menu_spec(tab="more", layout=layout, store_name=store_name),
            "owner_shop": get_homelab_rich_menu_spec(tab="shop", layout=layout, store_name=store_name),
        }
        render_items = [
            ("main", "rich_menu_owner_trade_2500x1686.jpg"),
            ("more", "rich_menu_owner_trust_2500x1686.jpg"),
            ("shop", "rich_menu_owner_shop_2500x1686.jpg"),
        ]
        if layout == "4tab":
            specs["owner_chapter"] = get_homelab_rich_menu_spec(tab="access", layout=layout, store_name=store_name)
            render_items.append(("access", "rich_menu_owner_access_2500x1686.jpg"))
        specs["sister_shop"] = get_homelab_rich_menu_spec(tab="sister_shop", layout=layout, store_name=store_name)
        specs["locked_default"] = get_homelab_rich_menu_spec(tab="locked_default", layout=layout, store_name=store_name)
        render_items.extend(
            [
                ("sister_shop", "rich_menu_sister_shop_2500x1686.jpg"),
                ("locked_default", "rich_menu_locked_default_2500x1686.jpg"),
            ]
        )
        for key, filename in render_items:
            p = out_dir / filename
            await _render_rich_menu_jpeg(p, tab=key, quality=args.quality, layout=layout, store_name=store_name)
            print(f"✅ Rendered {p} ({p.stat().st_size:,} bytes)")
        if args.dry_run:
            uids = resolve_admin_uids_for_rich_menu()
            dumped = json.dumps(
                {"layout": layout, "store_name": store_name, "uids": uids, "specs": specs},
                ensure_ascii=False,
                indent=2,
            )[:4000]
            dumped = re.sub(r"(/r/)([^/?&\"']+)", r"\1<redacted>", dumped)
            print(dumped)
        return 0

    res = await sync_per_user_admin_rich_menus(
        service=service,
        replace_all=bool(args.replace_all),
        quality=args.quality,
        output_dir=out_dir,
        registry_path=ROOT_DIR / DEFAULT_REGISTRY_PATH,
        layout=layout,
    )
    if not res.get("refreshed"):
        print(f"❌ Per-user Rich Menu setup failed: {res}")
        return 1

    mids = res["menu_ids"]
    print(f"🎉 RichMeWell Admin Per-User Rich Menus ({layout}) activated successfully!")
    print(f"   Owner Trade  : {mids['main']} (alias: {RICH_MENU_ALIAS_MAIN}, linked={res['owner_linked']} -> {res['owner_uid']})")
    print(f"   Owner Trust  : {mids['more']} (alias: {RICH_MENU_ALIAS_MORE})")
    print(f"   Owner Shop   : {mids['shop']} (alias: {RICH_MENU_ALIAS_SHOP})")
    if mids.get("access"):
        print(f"   Owner Chapter: {mids['access']} (alias: {RICH_MENU_ALIAS_ACCESS})")
    print(f"   Shop Manager : {mids['sister_shop']} (linked={res.get('linked_manager_uids', [])})")
    print(f"   Default Lock : {mids['locked_default']}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
