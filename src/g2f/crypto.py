"""Gitea 1.27.3 decryption and Forgejo 16.0.5 keying.

Gitea (modules/secret): AES-CFB, 16-byte IV in front; the plain text is
base64-encoded *before* encryption. two_factor.secret: key = MD5(SECRET_KEY),
stored as base64. secret.data and webhook.header_authorization_encrypted:
key = SHA-256(SECRET_KEY), stored as hex.

Forgejo (modules/keying): PRK = HKDF-Extract(SHA-256, salt = 32 zero bytes,
SECRET_KEY); key = HKDF-Expand(PRK, info = context, 32); XChaCha20-Poly1305;
stored as nonce(24) || ciphertext; additional data = column ":" id (8 bytes BE).
"""
import base64
import binascii
import hashlib
import hmac
import os

from cryptography.hazmat.decrepit.ciphers.modes import CFB
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
from nacl import bindings as nb
from nacl.exceptions import CryptoError

NONCE = 24


class DecryptError(Exception):
    pass


def _aes_cfb_decrypt(key: bytes, data: bytes) -> bytes:
    if len(data) < 16:
        raise DecryptError("ciphertext too short")
    d = Cipher(algorithms.AES(key), CFB(data[:16])).decryptor()
    inner = d.update(data[16:]) + d.finalize()
    try:
        return base64.b64decode(inner, validate=True)
    except binascii.Error as e:
        raise DecryptError("decrypted text is not base64; SECRET_KEY is probably wrong") from e


def _utf8(plain: bytes) -> str:
    try:
        return plain.decode()
    except UnicodeDecodeError as e:
        raise DecryptError("decrypted text is not UTF-8; SECRET_KEY is probably wrong") from e


def gitea_decrypt_totp(secret_key: str, stored: str) -> str:
    try:
        raw = base64.b64decode(stored, validate=True)
    except binascii.Error as e:
        raise DecryptError("two_factor.secret is not base64") from e
    return _utf8(_aes_cfb_decrypt(hashlib.md5(secret_key.encode()).digest(), raw))


def gitea_decrypt_secret(secret_key: str, stored_hex: str) -> str:
    try:
        raw = bytes.fromhex(stored_hex)
    except ValueError as e:
        raise DecryptError("value is not hex") from e
    return _utf8(_aes_cfb_decrypt(hashlib.sha256(secret_key.encode()).digest(), raw))


def gitea_encrypt_secret(secret_key: str, plain: str, iv: bytes) -> str:
    """Test helper: the inverse of gitea_decrypt_secret."""
    e = Cipher(algorithms.AES(hashlib.sha256(secret_key.encode()).digest()), CFB(iv)).encryptor()
    return (iv + e.update(base64.b64encode(plain.encode())) + e.finalize()).hex()


def _forgejo_key(secret_key: str, context: str) -> bytes:
    prk = hmac.new(b"\x00" * 32, secret_key.encode(), hashlib.sha256).digest()
    return hmac.new(prk, context.encode() + b"\x01", hashlib.sha256).digest()


def column_and_id(column: str, row_id: int) -> bytes:
    return column.encode() + b":" + row_id.to_bytes(8, "big")


def forgejo_encrypt(secret_key: str, context: str, column: str, row_id: int, plain: bytes,
                    nonce: bytes | None = None) -> bytes:
    nonce = nonce if nonce is not None else os.urandom(NONCE)
    ct = nb.crypto_aead_xchacha20poly1305_ietf_encrypt(plain, column_and_id(column, row_id), nonce,
                                                       _forgejo_key(secret_key, context))
    return nonce + ct


def forgejo_decrypt(secret_key: str, context: str, column: str, row_id: int, data: bytes) -> bytes:
    if len(data) <= NONCE:
        raise DecryptError("ciphertext too short")
    try:
        return nb.crypto_aead_xchacha20poly1305_ietf_decrypt(data[NONCE:], column_and_id(column, row_id),
                                                             data[:NONCE], _forgejo_key(secret_key, context))
    except CryptoError as e:
        raise DecryptError("authentication failed") from e
