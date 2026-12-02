"""Unit tests for permanent Long/Short account routing lock (Card 5)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from app.services import account_routing


def test_get_account_routing_locked_defaults_and_options(tmp_path: Path):
    routing_file = tmp_path / "account_routing.json"
    cfg = account_routing.get_account_routing(path=str(routing_file))

    assert cfg["locked"] is True
    assert (cfg["short_broker"], cfg["short_account"]) == ("kss", "margin")
    assert (cfg["long_broker"], cfg["long_account"]) == ("lib", "cash")

    short_opts = cfg["options"]["short"]
    long_opts = cfg["options"]["long"]
    assert len(short_opts) == 1
    assert short_opts[0]["value"] == "kss:margin"
    assert (short_opts[0]["broker"], short_opts[0]["account"]) == ("kss", "margin")

    assert len(long_opts) == 1
    assert long_opts[0]["value"] == "lib:cash"
    assert (long_opts[0]["broker"], long_opts[0]["account"]) == ("lib", "cash")


@pytest.mark.parametrize(
    "legacy_payload",
    [
        {
            "short_broker": "kss",
            "short_account": "margin",
            "long_broker": "kss",
            "long_account": "cash",
            "updated_at": "2026-11-01T09:00:00+00:00",
        },
        {
            "short_broker": "kss",
            "short_account": "margin",
            "long_broker": "kss",
            "long_account": "margin",
            "updated_at": "2026-11-01T09:05:00+00:00",
        },
        {
            "short_broker": "lib",
            "short_account": "cash",
            "long_broker": "kss",
            "long_account": "cash",
            "locked": False,
        },
    ],
)
def test_get_account_routing_coerces_legacy_file_without_crashing(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    legacy_payload: dict,
):
    routing_file = tmp_path / "account_routing.json"
    routing_file.write_text(json.dumps(legacy_payload), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="app.services.account_routing"):
        cfg = account_routing.get_account_routing(path=str(routing_file))

    assert cfg["locked"] is True
    assert (cfg["short_broker"], cfg["short_account"]) == ("kss", "margin")
    assert (cfg["long_broker"], cfg["long_account"]) == ("lib", "cash")
    assert any("coerced" in rec.message for rec in caplog.records)

    # default_route_for_side also respects coerced locked pairs
    assert account_routing.default_route_for_side("buy", path=str(routing_file)) == ("lib", "cash")
    assert account_routing.default_route_for_side("short", path=str(routing_file)) == ("kss", "margin")


def test_get_account_routing_malformed_json_falls_back_cleanly(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
):
    routing_file = tmp_path / "account_routing.json"
    routing_file.write_text("{not-valid-json", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="app.services.account_routing"):
        cfg = account_routing.get_account_routing(path=str(routing_file))

    assert cfg["locked"] is True
    assert (cfg["short_broker"], cfg["short_account"]) == ("kss", "margin")
    assert (cfg["long_broker"], cfg["long_account"]) == ("lib", "cash")
    assert any("Failed to load account_routing" in rec.message for rec in caplog.records)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"short_broker": "kss", "short_account": "margin", "long_broker": "kss", "long_account": "cash"},
        {"short_broker": "kss", "short_account": "margin", "long_broker": "kss", "long_account": "margin"},
        {"short_broker": "kss", "short_account": "margin", "long_broker": "lib", "long_account": "margin"},
        {"short_broker": "lib", "short_account": "cash", "long_broker": "lib", "long_account": "cash"},
        {"short_broker": "kss", "short_account": "cash", "long_broker": "lib", "long_account": "cash"},
    ],
)
def test_save_account_routing_rejects_non_locked_routes(tmp_path: Path, kwargs: dict):
    routing_file = tmp_path / "account_routing.json"
    with pytest.raises(ValueError, match="ระบบล็อกบัญชีถาวร"):
        account_routing.save_account_routing(path=str(routing_file), **kwargs)
    assert not routing_file.exists()


def test_save_account_routing_accepts_locked_routes_and_aliases(tmp_path: Path):
    routing_file = tmp_path / "account_routing.json"
    saved = account_routing.save_account_routing(
        short_broker="kss",
        short_account="margin",
        long_broker="lib",
        long_account="cash",
        path=str(routing_file),
    )
    assert saved["locked"] is True
    assert (saved["short_broker"], saved["short_account"]) == ("kss", "margin")
    assert (saved["long_broker"], saved["long_account"]) == ("lib", "cash")
    assert saved["updated_at"]
    assert routing_file.exists()

    # Aliases normalize to canonical locked routes
    saved_alias = account_routing.save_account_routing(
        short_broker="krungsri",
        short_account="margin",
        long_broker="liberator",
        long_account="cash",
        path=str(routing_file),
    )
    assert saved_alias["locked"] is True
    assert (saved_alias["short_broker"], saved_alias["short_account"]) == ("kss", "margin")
    assert (saved_alias["long_broker"], saved_alias["long_account"]) == ("lib", "cash")


@pytest.mark.parametrize(
    "side,expected",
    [
        ("buy", ("lib", "cash")),
        ("BUY", ("lib", "cash")),
        ("sell", ("lib", "cash")),
        ("SELL", ("lib", "cash")),
        ("short", ("kss", "margin")),
        ("SHORT", ("kss", "margin")),
        ("cover", ("kss", "margin")),
        ("COVER", ("kss", "margin")),
    ],
)
def test_enforce_locked_route_for_side_defaults(side: str, expected: tuple[str, str]):
    assert account_routing.enforce_locked_route_for_side(side) == expected
    assert account_routing.enforce_locked_route_for_side(side, broker=None, account=None) == expected
    assert account_routing.enforce_locked_route_for_side(side, broker="", account="") == expected


@pytest.mark.parametrize(
    "side,broker,account,expected",
    [
        ("buy", "lib", "cash", ("lib", "cash")),
        ("buy", "liberator", None, ("lib", "cash")),
        ("sell", None, "cash", ("lib", "cash")),
        ("sell", "LIB", "CASH", ("lib", "cash")),
        ("short", "kss", "margin", ("kss", "margin")),
        ("short", "krungsri", None, ("kss", "margin")),
        ("cover", "trademan", "margin", ("kss", "margin")),
        ("cover", None, "margin", ("kss", "margin")),
    ],
)
def test_enforce_locked_route_for_side_valid_overrides(
    side: str,
    broker: str | None,
    account: str | None,
    expected: tuple[str, str],
):
    assert account_routing.enforce_locked_route_for_side(side, broker=broker, account=account) == expected


@pytest.mark.parametrize(
    "side,broker,account",
    [
        ("buy", "kss", "cash"),
        ("buy", "kss", "margin"),
        ("buy", "kss", None),
        ("buy", None, "margin"),
        ("sell", "kss", "cash"),
        ("sell", "lib", "margin"),
        ("short", "lib", "cash"),
        ("short", "kss", "cash"),
        ("short", "lib", None),
        ("short", None, "cash"),
        ("cover", "lib", "cash"),
        ("cover", "kss", "cash"),
    ],
)
def test_enforce_locked_route_for_side_rejects_mismatched_routes(
    side: str,
    broker: str | None,
    account: str | None,
):
    with pytest.raises(
        ValueError,
        match=r"ระบบล็อกบัญชีถาวร: ฝั่ง Long \(ซื้อ/ขาย\) ใช้ Liberator Cash และฝั่ง Short \(Cover\) ใช้ Krungsri Margin เท่านั้น",
    ):
        account_routing.enforce_locked_route_for_side(side, broker=broker, account=account)


def test_enforce_locked_route_for_side_rejects_unknown_inputs():
    with pytest.raises(ValueError):
        account_routing.enforce_locked_route_for_side("hold")
    with pytest.raises(ValueError):
        account_routing.enforce_locked_route_for_side("buy", broker="settrade")
    with pytest.raises(ValueError):
        account_routing.enforce_locked_route_for_side("short", account="credit")
