import base64
import hashlib
import json
from pathlib import Path

import pytest
from cryptography.hazmat.decrepit.ciphers.modes import CFB
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms

from g2f.crypto import DecryptError, forgejo_decrypt, gitea_encrypt_secret
from g2f.report import Report
from g2f.rules.base import Ctx, RULES, convert_row
from g2f.rules.secrets import SecretKeyError, GITEA_DEFAULT_SECRET_KEY, load_secret_key

V = json.loads((Path(__file__).parent / "fixtures" / "crypto_vectors.json").read_text())


def ctx(key):
    return Ctx(secret_key=key, report=Report())


def test_two_factor():
    v = V["gitea"][0]
    out = convert_row(RULES["two_factor"], {"id": 9, "secret": v["Totp"]}, ctx(v["Key"]), {"id", "secret"}, set())
    assert forgejo_decrypt(v["Key"], "totp", "secret", 9, out["secret"]).decode() == v["Plain"]


def test_two_factor_wrong_key_stops():
    v = V["gitea"][0]
    with pytest.raises(DecryptError) as exc:
        convert_row(RULES["two_factor"], {"id": 9, "secret": v["Totp"]}, ctx("wrong-key"), {"id", "secret"}, set())
    assert "two_factor row 9" in str(exc.value) and v["Plain"] not in str(exc.value)


def test_two_factor_non_base32_plain_stops():
    # Valid base64/UTF-8 under the right key, but not a TOTP secret: must be rejected.
    iv = b"\1" * 16
    e = Cipher(algorithms.AES(hashlib.md5(b"k").digest()), CFB(iv)).encryptor()
    stored = base64.b64encode(iv + e.update(base64.b64encode(b"not base32!")) + e.finalize()).decode()
    with pytest.raises(DecryptError, match="two_factor row 4"):
        convert_row(RULES["two_factor"], {"id": 4, "secret": stored}, ctx("k"), {"id", "secret"}, set())


def test_secret_normalises_line_breaks():
    v = next(x for x in V["gitea"] if "\r\n" in x["Plain"])
    out = convert_row(RULES["secret"], {"id": 3, "data": v["Secret"], "description": ""}, ctx(v["Key"]), {"id", "data"}, set())
    assert forgejo_decrypt(v["Key"], "action_secret", "data", 3, out["data"]) == b"line1\nline2"


def test_webhook_empty_header_skipped():
    out = convert_row(RULES["webhook"], {"id": 1, "header_authorization_encrypted": "", "name": ""}, ctx("k"),
                      {"id", "header_authorization_encrypted"}, set())
    assert out["header_authorization_encrypted"] is None


def test_decrypt_failure_stops():
    with pytest.raises(DecryptError, match="secret row 3"):
        convert_row(RULES["secret"], {"id": 3, "data": gitea_encrypt_secret("other", "x", b"\0" * 16)},
                    ctx("k"), {"id", "data"}, set())


def test_load_secret_key_verbatim(tmp_path):
    p = tmp_path / "app.ini"
    p.write_text("[security]\nSECRET_KEY = abc\n")
    assert load_secret_key(p) == ("abc", [])


def test_load_secret_key_uri(tmp_path):
    (tmp_path / "key").write_text("fromfile\n")
    p = tmp_path / "app.ini"
    p.write_text(f"[security]\nSECRET_KEY_URI = file:{tmp_path / 'key'}\n")
    assert load_secret_key(p)[0] == "fromfile"


def test_load_secret_key_empty_uses_default(tmp_path):
    p = tmp_path / "app.ini"
    p.write_text("[security]\n")
    key, warnings = load_secret_key(p)
    assert key == GITEA_DEFAULT_SECRET_KEY and warnings


def test_load_secret_key_bom_and_comment(tmp_path):
    p = tmp_path / "app.ini"
    p.write_bytes(b'\xef\xbb\xbf[security] ; x\nSECRET_KEY = "abc" ; note\n')
    assert load_secret_key(p) == ("abc", [])


def test_key_file_overrides_the_uri(tmp_path):
    (tmp_path / "copy").write_text("copied\n")
    p = tmp_path / "app.ini"
    p.write_text("[security]\nSECRET_KEY_URI = file:/etc/gitea/does-not-exist\n")
    key, warnings = load_secret_key(p, tmp_path / "copy")
    assert key == "copied" and warnings and "SECRET_KEY_URI" in warnings[0]


def test_key_file_overrides_the_verbatim_key(tmp_path):
    (tmp_path / "copy").write_text("copied")
    p = tmp_path / "app.ini"
    p.write_text("[security]\nSECRET_KEY = abc\n")
    assert load_secret_key(p, tmp_path / "copy")[0] == "copied"


def test_key_file_without_a_key_in_app_ini_has_no_warning(tmp_path):
    (tmp_path / "copy").write_text("copied")
    p = tmp_path / "app.ini"
    p.write_text("[security]\n")
    assert load_secret_key(p, tmp_path / "copy") == ("copied", [])


def test_empty_key_file_is_fatal(tmp_path):
    (tmp_path / "copy").write_text("\n")
    p = tmp_path / "app.ini"
    p.write_text("[security]\n")
    with pytest.raises(ValueError, match="empty"):
        load_secret_key(p, tmp_path / "copy")


def test_empty_uri_file_is_fatal(tmp_path):
    (tmp_path / "key").write_text("")
    p = tmp_path / "app.ini"
    p.write_text(f"[security]\nSECRET_KEY_URI = file:{tmp_path / 'key'}\n")
    with pytest.raises(ValueError, match="empty"):
        load_secret_key(p)


def test_unreadable_uri_file_names_the_option(tmp_path):
    p = tmp_path / "app.ini"
    p.write_text("[security]\nSECRET_KEY_URI = file:/etc/gitea/does-not-exist\n")
    with pytest.raises(SecretKeyError, match="--secret-key-file"):
        load_secret_key(p)
