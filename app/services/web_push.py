"""Pure-Python RFC 8291 (aes128gcm) & RFC 8292 (VAPID ES256 JWT) Web Push sender.

Uses ``cryptography`` (P-256 ECDH, HKDF-SHA256, AES-128-GCM, ECDSA P-256)
and ``httpx`` async HTTP client — zero extra dependencies required.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from pathlib import Path
import time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

_DEFAULT_VAPID_KEYS_PATH = Path("data/vapid_keys.json")
_RFC8188_RECORD_SIZE = 4096
_AESGCM_TAG_LEN = 16


def b64url_encode(data: bytes) -> str:
    """Encode bytes as unpadded base64url ASCII."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(raw: str) -> bytes:
    """Decode padded or unpadded base64url string into bytes."""
    cleaned = (raw or "").strip()
    if not cleaned:
        raise ValueError("Empty base64url input")
    padded = cleaned + ("=" * (-len(cleaned) % 4))
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _normalize_vapid_pair(public_raw: str, private_raw: str) -> Tuple[str, str]:
    """Normalize raw base64url or PEM VAPID keys into unpadded base64url P-256 strings."""
    pub_s = (public_raw or "").strip()
    priv_s = (private_raw or "").strip()

    if priv_s.startswith("-----BEGIN"):
        priv_key = serialization.load_pem_private_key(priv_s.encode("utf-8"), password=None)
        if not isinstance(priv_key, ec.EllipticCurvePrivateKey):
            raise ValueError("VAPID private key is not an EC key")
        priv_bytes = priv_key.private_numbers().private_value.to_bytes(32, "big")
        priv_b64 = b64url_encode(priv_bytes)
        derived_pub = priv_key.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        pub_b64 = b64url_encode(derived_pub) if not pub_s or pub_s.startswith("-----BEGIN") else pub_s
    else:
        priv_bytes = b64url_decode(priv_s)
        if len(priv_bytes) != 32:
            raise ValueError(f"Expected 32-byte raw VAPID private key, got {len(priv_bytes)} bytes")
        d_int = int.from_bytes(priv_bytes, "big")
        priv_key = ec.derive_private_key(d_int, ec.SECP256R1())
        priv_b64 = b64url_encode(priv_bytes)
        if pub_s.startswith("-----BEGIN"):
            pub_key = serialization.load_pem_public_key(pub_s.encode("utf-8"))
            pub_bytes = pub_key.public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
            pub_b64 = b64url_encode(pub_bytes)
        elif pub_s:
            pub_bytes = b64url_decode(pub_s)
            if len(pub_bytes) != 65 or pub_bytes[0] != 0x04:
                raise ValueError("Expected 65-byte uncompressed P-256 VAPID public key")
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub_bytes)
            pub_b64 = b64url_encode(pub_bytes)
        else:
            pub_bytes = priv_key.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
            pub_b64 = b64url_encode(pub_bytes)

    return pub_b64, priv_b64


def generate_vapid_keypair() -> Dict[str, str]:
    """Generate a fresh EC P-256 VAPID keypair in unpadded base64url form."""
    priv_key = ec.generate_private_key(ec.SECP256R1())
    priv_bytes = priv_key.private_numbers().private_value.to_bytes(32, "big")
    pub_bytes = priv_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    return {
        "public_key": b64url_encode(pub_bytes),
        "private_key": b64url_encode(priv_bytes),
    }


def load_or_create_vapid_keys(keys_path: Optional[str | Path] = None) -> Dict[str, str]:
    """Load VAPID keys from settings/env or persist a generated P-256 pair at ``keys_path`` (0600)."""
    env_pub = (getattr(settings, "VAPID_PUBLIC_KEY", None) or os.environ.get("VAPID_PUBLIC_KEY") or "").strip()
    env_priv = (getattr(settings, "VAPID_PRIVATE_KEY", None) or os.environ.get("VAPID_PRIVATE_KEY") or "").strip()
    if env_pub and env_priv:
        pub_b64, priv_b64 = _normalize_vapid_pair(env_pub, env_priv)
        return {"public_key": pub_b64, "private_key": priv_b64, "source": "env"}

    target = Path(keys_path or getattr(settings, "VAPID_KEYS_PATH", None) or _DEFAULT_VAPID_KEYS_PATH)
    if target.is_file():
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("public_key") and raw.get("private_key"):
                pub_b64, priv_b64 = _normalize_vapid_pair(raw["public_key"], raw["private_key"])
                try:
                    os.chmod(target, 0o600)
                except OSError:
                    pass
                return {"public_key": pub_b64, "private_key": priv_b64, "source": "file"}
        except Exception as exc:
            logger.warning("Corrupt VAPID keys at %s (%s); regenerating", target, exc)

    pair = generate_vapid_keypair()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "public_key": pair["public_key"],
                    "private_key": pair["private_key"],
                    "created_at": int(time.time()),
                },
                fh,
                indent=2,
            )
            fh.write("\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
        os.chmod(target, 0o600)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    return {"public_key": pair["public_key"], "private_key": pair["private_key"], "source": "generated"}


def _xor_nonce(nonce: bytes, seq: int) -> bytes:
    seq_bytes = seq.to_bytes(12, "big")
    return bytes(a ^ b for a, b in zip(nonce, seq_bytes))


def _derive_aes128gcm_keys(
    ecdh_secret: bytes,
    auth_secret: bytes,
    ua_pub_bytes: bytes,
    as_pub_bytes: bytes,
    salt: bytes,
) -> Tuple[bytes, bytes]:
    """Derive 16-byte CEK and 12-byte Nonce per RFC 8291 §3.3-3.4 + RFC 8188 §2.2."""
    key_info = b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_secret,
        info=key_info,
    ).derive(ecdh_secret)

    cek = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(ikm)

    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(ikm)

    return cek, nonce


def encrypt_payload_aes128gcm(
    payload_bytes: bytes,
    p256dh_b64: str,
    auth_b64: str,
    *,
    record_size: int = _RFC8188_RECORD_SIZE,
    salt: Optional[bytes] = None,
    ephemeral_private_key: Optional[ec.EllipticCurvePrivateKey] = None,
) -> bytes:
    """Encrypt Web Push payload bytes according to RFC 8291 (aes128gcm)."""
    if not isinstance(payload_bytes, (bytes, bytearray)):
        raise TypeError("payload_bytes must be bytes")
    data = bytes(payload_bytes)

    ua_pub_bytes = b64url_decode(p256dh_b64)
    if len(ua_pub_bytes) != 65 or ua_pub_bytes[0] != 0x04:
        raise ValueError("Invalid subscriber p256dh public key (expected 65-byte uncompressed P-256)")
    ua_pub_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)

    auth_secret = b64url_decode(auth_b64)
    if len(auth_secret) != 16:
        raise ValueError(f"Invalid subscriber auth secret length: {len(auth_secret)} (expected 16)")

    rs = max(18, int(record_size))
    as_priv = ephemeral_private_key or ec.generate_private_key(ec.SECP256R1())
    as_pub_bytes = as_priv.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )

    eff_salt = salt if salt is not None else os.urandom(16)
    if len(eff_salt) != 16:
        raise ValueError("Salt must be 16 bytes")

    ecdh_secret = as_priv.exchange(ec.ECDH(), ua_pub_key)
    cek, base_nonce = _derive_aes128gcm_keys(
        ecdh_secret=ecdh_secret,
        auth_secret=auth_secret,
        ua_pub_bytes=ua_pub_bytes,
        as_pub_bytes=as_pub_bytes,
        salt=eff_salt,
    )

    # RFC 8188 §2.1 content-coding header: salt(16) || rs(4) || idlen(1) || keyid(65)
    header = eff_salt + rs.to_bytes(4, "big") + bytes([len(as_pub_bytes)]) + as_pub_bytes

    max_plain_per_record = rs - _AESGCM_TAG_LEN - 1
    aesgcm = AESGCM(cek)
    encrypted_records = bytearray()

    if len(data) == 0:
        encrypted_records.extend(aesgcm.encrypt(_xor_nonce(base_nonce, 0), b"\x02", None))
    else:
        offset = 0
        seq = 0
        total = len(data)
        while offset < total:
            chunk = data[offset : offset + max_plain_per_record]
            offset += len(chunk)
            is_final = offset >= total
            delim = b"\x02" if is_final else b"\x01"
            rec_nonce = _xor_nonce(base_nonce, seq)
            encrypted_records.extend(aesgcm.encrypt(rec_nonce, chunk + delim, None))
            seq += 1

    return bytes(header) + bytes(encrypted_records)


def decrypt_payload_aes128gcm(
    encrypted_bytes: bytes,
    ua_private_key: ec.EllipticCurvePrivateKey | str | bytes,
    auth_b64: str,
) -> bytes:
    """Decrypt an RFC 8291 ``aes128gcm`` Web Push body (used for cryptographic round-trip tests)."""
    if len(encrypted_bytes) < 21 + _AESGCM_TAG_LEN + 1:
        raise ValueError("Encrypted aes128gcm payload too short")

    if isinstance(ua_private_key, str):
        priv_bytes = b64url_decode(ua_private_key)
        priv_key = ec.derive_private_key(int.from_bytes(priv_bytes, "big"), ec.SECP256R1())
    elif isinstance(ua_private_key, (bytes, bytearray)):
        priv_key = ec.derive_private_key(int.from_bytes(bytes(ua_private_key), "big"), ec.SECP256R1())
    elif isinstance(ua_private_key, ec.EllipticCurvePrivateKey):
        priv_key = ua_private_key
    else:
        raise TypeError("ua_private_key must be EllipticCurvePrivateKey, base64url str, or raw scalar bytes")

    auth_secret = b64url_decode(auth_b64)
    salt = encrypted_bytes[:16]
    rs = int.from_bytes(encrypted_bytes[16:20], "big")
    idlen = encrypted_bytes[20]
    header_end = 21 + idlen
    if rs < 18 or len(encrypted_bytes) < header_end + _AESGCM_TAG_LEN + 1:
        raise ValueError("Malformed aes128gcm header")

    as_pub_bytes = encrypted_bytes[21:header_end]
    as_pub_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub_bytes)
    ua_pub_bytes = priv_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )

    ecdh_secret = priv_key.exchange(ec.ECDH(), as_pub_key)
    cek, base_nonce = _derive_aes128gcm_keys(
        ecdh_secret=ecdh_secret,
        auth_secret=auth_secret,
        ua_pub_bytes=ua_pub_bytes,
        as_pub_bytes=as_pub_bytes,
        salt=salt,
    )

    aesgcm = AESGCM(cek)
    body = encrypted_bytes[header_end:]
    out = bytearray()
    offset = 0
    seq = 0
    saw_final = False
    while offset < len(body):
        if saw_final:
            raise ValueError("Trailing bytes after final aes128gcm record")
        rec = body[offset : offset + rs]
        offset += len(rec)
        plaintext_padded = aesgcm.decrypt(_xor_nonce(base_nonce, seq), rec, None)
        trimmed = plaintext_padded.rstrip(b"\x00")
        if not trimmed:
            raise ValueError("Missing aes128gcm padding delimiter")
        delim = trimmed[-1]
        if delim == 0x02:
            saw_final = True
        elif delim != 0x01 or offset >= len(body):
            raise ValueError(f"Invalid aes128gcm record delimiter 0x{delim:02x}")
        out.extend(trimmed[:-1])
        seq += 1

    if not saw_final:
        raise ValueError("Missing final aes128gcm record")
    return bytes(out)


def build_vapid_headers(
    endpoint: str,
    vapid_keys: Dict[str, str],
    subject: Optional[str] = None,
    *,
    ttl: int = 86400,
    exp_seconds: int = 43200,
    urgency: str = "high",
) -> Dict[str, str]:
    """Build RFC 8292 VAPID Authorization ES256 JWT + Web Push HTTP headers."""
    parsed = urlparse((endpoint or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid push endpoint URL: {endpoint!r}")
    aud = f"{parsed.scheme}://{parsed.netloc}"
    sub = (subject or getattr(settings, "VAPID_SUBJECT", None) or "mailto:admin@a14s.dev").strip()

    now = int(time.time())
    lifetime = min(max(60, int(exp_seconds)), 86400)
    header_b64 = b64url_encode(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode("utf-8"))
    claims_b64 = b64url_encode(
        json.dumps({"aud": aud, "exp": now + lifetime, "sub": sub}, separators=(",", ":")).encode("utf-8")
    )
    signing_input = f"{header_b64}.{claims_b64}".encode("ascii")

    pub_b64, priv_b64 = _normalize_vapid_pair(vapid_keys["public_key"], vapid_keys["private_key"])
    priv_key = ec.derive_private_key(int.from_bytes(b64url_decode(priv_b64), "big"), ec.SECP256R1())
    der_sig = priv_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r_val, s_val = decode_dss_signature(der_sig)
    raw_sig = r_val.to_bytes(32, "big") + s_val.to_bytes(32, "big")
    jwt_token = f"{header_b64}.{claims_b64}.{b64url_encode(raw_sig)}"

    headers: Dict[str, str] = {
        "Authorization": f"vapid t={jwt_token}, k={pub_b64}",
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(max(0, int(ttl))),
    }
    if urgency in ("very-low", "low", "normal", "high"):
        headers["Urgency"] = urgency
    return headers


def verify_vapid_jwt(auth_header: str, *, expected_aud: Optional[str] = None) -> Dict[str, Any]:
    """Verify an RFC 8292 ``vapid t=..., k=...`` Authorization header and return decoded JWT claims."""
    raw = (auth_header or "").strip()
    if not raw.lower().startswith("vapid "):
        raise ValueError("Authorization header must use vapid scheme")
    parts: Dict[str, str] = {}
    for seg in raw[6:].split(","):
        if "=" not in seg:
            continue
        k, v = seg.strip().split("=", 1)
        parts[k.strip()] = v.strip()

    token = parts.get("t", "")
    pub_b64 = parts.get("k", "")
    segs = token.split(".")
    if len(segs) != 3 or not pub_b64:
        raise ValueError("Malformed vapid Authorization parameters")

    header_raw = json.loads(b64url_decode(segs[0]).decode("utf-8"))
    claims_raw = json.loads(b64url_decode(segs[1]).decode("utf-8"))
    if header_raw.get("alg") != "ES256":
        raise ValueError(f"Unsupported VAPID alg: {header_raw.get('alg')}")

    raw_sig = b64url_decode(segs[2])
    if len(raw_sig) != 64:
        raise ValueError("ES256 signature must be 64 bytes")
    r_val = int.from_bytes(raw_sig[:32], "big")
    s_val = int.from_bytes(raw_sig[32:], "big")
    der_sig = encode_dss_signature(r_val, s_val)

    pub_bytes = b64url_decode(pub_b64)
    pub_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub_bytes)
    pub_key.verify(der_sig, f"{segs[0]}.{segs[1]}".encode("ascii"), ec.ECDSA(hashes.SHA256()))

    exp = int(claims_raw.get("exp") or 0)
    if exp <= int(time.time()):
        raise ValueError("VAPID JWT expired")
    if expected_aud and claims_raw.get("aud") != expected_aud:
        raise ValueError(f"VAPID aud mismatch: expected {expected_aud}, got {claims_raw.get('aud')}")
    return claims_raw


async def send_web_push(
    subscription: Dict[str, Any],
    payload_dict: Dict[str, Any],
    vapid_keys: Optional[Dict[str, str]] = None,
    *,
    client: Optional[httpx.AsyncClient] = None,
    subject: Optional[str] = None,
    ttl: int = 86400,
    urgency: str = "high",
) -> Dict[str, Any]:
    """Encrypt ``payload_dict`` per RFC 8291 and deliver to Web Push endpoint via RFC 8292 VAPID."""
    endpoint = str(subscription.get("endpoint") or "").strip()
    keys_obj = subscription.get("keys") if isinstance(subscription.get("keys"), dict) else {}
    p256dh = str(subscription.get("p256dh") or keys_obj.get("p256dh") or "").strip()
    auth = str(subscription.get("auth") or keys_obj.get("auth") or "").strip()

    if not endpoint or not p256dh or not auth:
        return {"ok": False, "status_code": 0, "gone": False, "error": "incomplete_subscription"}

    eff_keys = vapid_keys or load_or_create_vapid_keys()
    payload_bytes = json.dumps(payload_dict, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    encrypted = encrypt_payload_aes128gcm(payload_bytes, p256dh, auth)
    headers = build_vapid_headers(endpoint, eff_keys, subject=subject, ttl=ttl, urgency=urgency)

    try:
        if client is not None:
            resp = await client.post(endpoint, content=encrypted, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=10.0) as local_client:
                resp = await local_client.post(endpoint, content=encrypted, headers=headers)

        code = int(resp.status_code)
        gone = code in (404, 410)
        ok = 200 <= code < 300
        return {
            "ok": ok,
            "status_code": code,
            "gone": gone,
            "error": None if ok else (resp.text[:240] if getattr(resp, "text", None) else f"http_{code}"),
        }
    except Exception as exc:
        logger.warning("[WebPush] Delivery error to %s: %s", endpoint[:64], exc)
        return {"ok": False, "status_code": 0, "gone": False, "error": str(exc)}
