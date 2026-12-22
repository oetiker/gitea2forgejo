import json
from pathlib import Path
import pytest
from g2f.crypto import (DecryptError, column_and_id, forgejo_decrypt, forgejo_encrypt,
                        gitea_decrypt_secret, gitea_decrypt_totp)

V = json.loads((Path(__file__).parent / "fixtures" / "crypto_vectors.json").read_text())

@pytest.mark.parametrize("v", V["gitea"])
def test_gitea_totp(v):
    assert gitea_decrypt_totp(v["Key"], v["Totp"]) == v["Plain"]

@pytest.mark.parametrize("v", V["gitea"])
def test_gitea_secret(v):
    assert gitea_decrypt_secret(v["Key"], v["Secret"]) == v["Plain"]

@pytest.mark.parametrize("v", V["forgejo"])
def test_forgejo_decrypt_go_vectors(v):
    assert forgejo_decrypt(v["Key"], v["Context"], v["Column"], v["ID"], bytes.fromhex(v["Cipher"])) == v["Plain"].encode()

@pytest.mark.parametrize("v", V["forgejo"])
def test_forgejo_encrypt_matches_go_with_same_nonce(v):
    c = bytes.fromhex(v["Cipher"])
    assert forgejo_encrypt(v["Key"], v["Context"], v["Column"], v["ID"], v["Plain"].encode(), nonce=c[:24]) == c

def test_forgejo_wrong_id_fails():
    c = forgejo_encrypt("k", "totp", "secret", 1, b"x")
    with pytest.raises(DecryptError):
        forgejo_decrypt("k", "totp", "secret", 2, c)

def test_gitea_wrong_key_fails():
    v = V["gitea"][0]
    with pytest.raises(DecryptError):
        gitea_decrypt_secret("wrong-key", v["Secret"])

def test_column_and_id():
    assert column_and_id("data", 1) == b"data:\x00\x00\x00\x00\x00\x00\x00\x01"
