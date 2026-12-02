"""Cryptographic & protocol tests for pure-Python RFC 8291 (aes128gcm) & RFC 8292 (VAPID)."""

from __future__ import annotations

import json
import os
import stat

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
import pytest

from app.core.config import settings
from app.services import web_push


def _make_ua_subscription_keys() -> tuple[ec.EllipticCurvePrivateKey, str, str]:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_bytes = priv.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    auth_bytes = os.urandom(16)
    return priv, web_push.b64url_encode(pub_bytes), web_push.b64url_encode(auth_bytes)


def test_load_or_create_vapid_keys_persists_0600_and_respects_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", None)
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", None)
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)

    keys_file = tmp_path / "nested" / "vapid_keys.json"
    first = web_push.load_or_create_vapid_keys(keys_file)
    assert first["source"] == "generated"
    assert len(web_push.b64url_decode(first["public_key"])) == 65
    assert len(web_push.b64url_decode(first["private_key"])) == 32
    assert stat.S_IMODE(keys_file.stat().st_mode) == 0o600

    second = web_push.load_or_create_vapid_keys(keys_file)
    assert second["source"] == "file"
    assert second["public_key"] == first["public_key"]
    assert second["private_key"] == first["private_key"]

    override = web_push.generate_vapid_keypair()
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", override["public_key"])
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", override["private_key"])
    loaded_env = web_push.load_or_create_vapid_keys(keys_file)
    assert loaded_env["source"] == "env"
    assert loaded_env["public_key"] == override["public_key"]
    assert loaded_env["private_key"] == override["private_key"]


def test_load_or_create_vapid_keys_supports_pem_input(tmp_path, monkeypatch):
    priv = ec.generate_private_key(ec.SECP256R1())
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("utf-8")
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")

    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", pub_pem)
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", priv_pem)
    loaded = web_push.load_or_create_vapid_keys(tmp_path / "unused.json")
    assert loaded["source"] == "env"
    assert len(web_push.b64url_decode(loaded["public_key"])) == 65
    assert len(web_push.b64url_decode(loaded["private_key"])) == 32


def test_aes128gcm_round_trip_unicode_empty_and_multirecord():
    ua_priv, p256dh_b64, auth_b64 = _make_ua_subscription_keys()

    # 1. Realistic Thai + JSON payload
    payload = json.dumps(
        {
            "room": "trade",
            "severity": "critical",
            "title": "คำสั่ง Matched PTT",
            "body": "BUY PTT 1,000 @ 34.50 บาท",
        },
        ensure_ascii=False,
    ).encode("utf-8")
    enc = web_push.encrypt_payload_aes128gcm(payload, p256dh_b64, auth_b64)
    assert enc[20] == 65  # idlen == 65 uncompressed P-256 ephemeral key
    assert int.from_bytes(enc[16:20], "big") == 4096
    assert web_push.decrypt_payload_aes128gcm(enc, ua_priv, auth_b64) == payload

    # 2. Empty payload still produces valid final 0x02 record
    enc_empty = web_push.encrypt_payload_aes128gcm(b"", p256dh_b64, auth_b64)
    assert web_push.decrypt_payload_aes128gcm(enc_empty, ua_priv, auth_b64) == b""

    # 3. Multi-record payload spanning several RFC 8188 chunks
    big_payload = (b"RichMeWell-WebPush-Record-" * 420)[:9500]
    enc_big = web_push.encrypt_payload_aes128gcm(big_payload, p256dh_b64, auth_b64)
    assert web_push.decrypt_payload_aes128gcm(enc_big, ua_priv, auth_b64) == big_payload


def test_aes128gcm_rejects_tampering_and_wrong_keys():
    ua_priv, p256dh_b64, auth_b64 = _make_ua_subscription_keys()
    enc = bytearray(web_push.encrypt_payload_aes128gcm(b"secret alert", p256dh_b64, auth_b64))

    # Flip one bit in ciphertext/tag
    tampered = bytes(enc[:-1] + bytes([enc[-1] ^ 0x01]))
    with pytest.raises(InvalidTag):
        web_push.decrypt_payload_aes128gcm(tampered, ua_priv, auth_b64)

    wrong_priv, _, wrong_auth = _make_ua_subscription_keys()
    with pytest.raises(InvalidTag):
        web_push.decrypt_payload_aes128gcm(bytes(enc), wrong_priv, auth_b64)
    with pytest.raises(InvalidTag):
        web_push.decrypt_payload_aes128gcm(bytes(enc), ua_priv, wrong_auth)


def test_vapid_headers_es256_jwt_verifies_aud_sub_and_signature():
    vapid_keys = web_push.generate_vapid_keypair()
    endpoint = "https://fcm.googleapis.com/fcm/send/sample-token-123"
    headers = web_push.build_vapid_headers(
        endpoint,
        vapid_keys,
        subject="mailto:alerts@a14s.dev",
        ttl=3600,
    )
    assert headers["Content-Encoding"] == "aes128gcm"
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["TTL"] == "3600"
    assert headers["Authorization"].startswith("vapid t=")
    assert f", k={vapid_keys['public_key']}" in headers["Authorization"]

    claims = web_push.verify_vapid_jwt(
        headers["Authorization"],
        expected_aud="https://fcm.googleapis.com",
    )
    assert claims["aud"] == "https://fcm.googleapis.com"
    assert claims["sub"] == "mailto:alerts@a14s.dev"
    assert claims["exp"] > 0

    with pytest.raises(ValueError):
        web_push.verify_vapid_jwt(headers["Authorization"], expected_aud="https://web.push.apple.com")


@pytest.mark.asyncio
async def test_send_web_push_encrypts_and_flags_gone_404_410():
    ua_priv, p256dh_b64, auth_b64 = _make_ua_subscription_keys()
    vapid_keys = web_push.generate_vapid_keypair()
    captured = []

    class _FakeResp:
        def __init__(self, code: int, text: str = ""):
            self.status_code = code
            self.text = text

    class _FakeClient:
        def __init__(self, codes):
            self._codes = list(codes)

        async def post(self, url, content=b"", headers=None):
            captured.append({"url": url, "content": content, "headers": dict(headers or {})})
            code = self._codes.pop(0)
            return _FakeResp(code, "ok" if code < 300 else "gone")

    sub = {
        "endpoint": "https://web.push.apple.com/QAbc123",
        "keys": {"p256dh": p256dh_b64, "auth": auth_b64},
    }
    payload = {"room": "shop", "title": "ออเดอร์ใหม่", "body": "#ORD-901"}

    client_ok = _FakeClient([201])
    res_ok = await web_push.send_web_push(sub, payload, vapid_keys, client=client_ok, subject="mailto:admin@a14s.dev")
    assert res_ok == {"ok": True, "status_code": 201, "gone": False, "error": None}
    assert len(captured) == 1
    sent = captured[0]
    web_push.verify_vapid_jwt(sent["headers"]["Authorization"], expected_aud="https://web.push.apple.com")
    decrypted = json.loads(web_push.decrypt_payload_aes128gcm(sent["content"], ua_priv, auth_b64).decode("utf-8"))
    assert decrypted == payload

    client_410 = _FakeClient([410, 404, 500])
    res_410 = await web_push.send_web_push(sub, payload, vapid_keys, client=client_410)
    assert res_410["ok"] is False and res_410["status_code"] == 410 and res_410["gone"] is True

    res_404 = await web_push.send_web_push(sub, payload, vapid_keys, client=client_410)
    assert res_404["ok"] is False and res_404["status_code"] == 404 and res_404["gone"] is True

    res_500 = await web_push.send_web_push(sub, payload, vapid_keys, client=client_410)
    assert res_500["ok"] is False and res_500["status_code"] == 500 and res_500["gone"] is False
