"""Register and use a software WebAuthn key on Gitea or Forgejo, like a browser does.

Usage: webauthn_cli.py BASE_URL ORIGIN USER PASSWORD DEVICE_FILE register|login

BASE_URL is where the instance answers, ORIGIN the origin the instance believes it has (its ROOT_URL);
the signed client data carries ORIGIN. DEVICE_FILE (JSON, 0600) holds the key between the two actions.
Lives in its own uv project because soft-webauthn needs cryptography older than the g2f pin.
"""
import base64
import json
import os
import re
import sys
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fido2 import cbor
from fido2.cose import ES256
from fido2.utils import sha256
from soft_webauthn import SoftWebauthnDevice

FLAGS_ATTESTED = 0x45   # user present, user verified, attested credential data (Gitea requires verification)
FLAGS_ASSERTION = 0x05  # user present, user verified


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Device(SoftWebauthnDevice):
    """soft-webauthn sets no user-verified flag; Gitea and Forgejo ask for user verification."""

    def save(self, path: Path) -> None:
        pem = self.private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()).decode()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"credential_id": b64u(self.credential_id), "key": pem, "rp_id": self.rp_id,
                       "user_handle": b64u(self.user_handle), "sign_count": self.sign_count}, f)

    @classmethod
    def load(cls, path: Path) -> "Device":
        d = json.loads(path.read_text())
        dev = cls()
        dev.credential_id, dev.rp_id = unb64u(d["credential_id"]), d["rp_id"]
        dev.user_handle, dev.sign_count = unb64u(d["user_handle"]), d["sign_count"]
        dev.private_key = serialization.load_pem_private_key(d["key"].encode(), None)
        return dev

    def attest(self, public_key: dict, origin: str) -> dict:
        self.cred_init(public_key["rp"]["id"], unb64u(public_key["user"]["id"]))
        client_data = json.dumps({"type": "webauthn.create", "challenge": public_key["challenge"],
                                  "origin": origin}).encode()
        cose = cbor.encode(ES256.from_cryptography_key(self.private_key.public_key()))
        auth_data = (sha256(self.rp_id.encode()) + bytes([FLAGS_ATTESTED]) + self.sign_count.to_bytes(4, "big")
                     + self.aaguid + len(self.credential_id).to_bytes(2, "big") + self.credential_id + cose)
        return {"id": b64u(self.credential_id), "rawId": b64u(self.credential_id), "type": "public-key",
                "response": {"attestationObject": b64u(cbor.encode({"authData": auth_data, "fmt": "none", "attStmt": {}})),
                             "clientDataJSON": b64u(client_data)}}

    def assert_(self, public_key: dict, origin: str) -> dict:
        self.sign_count += 1
        client_data = json.dumps({"type": "webauthn.get", "challenge": public_key["challenge"],
                                  "origin": origin}).encode()
        auth_data = sha256(self.rp_id.encode()) + bytes([FLAGS_ASSERTION]) + self.sign_count.to_bytes(4, "big")
        sig = self.private_key.sign(auth_data + sha256(client_data), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(self.credential_id), "rawId": b64u(self.credential_id), "type": "public-key",
                "clientExtensionResults": {},
                "response": {"authenticatorData": b64u(auth_data), "clientDataJSON": b64u(client_data),
                             "signature": b64u(sig), "userHandle": b64u(self.user_handle)}}


def csrf(html: str) -> str:
    m = re.search(r'name="_csrf" content="([^"]+)"', html) or re.search(r'name="_csrf" value="([^"]+)"', html)
    return m.group(1) if m else ""     # Gitea 1.27 has no CSRF token; it rejects cross-origin requests instead


def password_login(c: httpx.Client, user: str, password: str) -> httpx.Response:
    page = c.get("/user/login")
    r = c.post("/user/login", data={"_csrf": csrf(page.text), "user_name": user, "password": password})
    if r.status_code not in (302, 303):
        sys.exit(f"password login failed: HTTP {r.status_code}")
    return r


def main(base: str, origin: str, user: str, password: str, device_file: str, action: str) -> None:
    path = Path(device_file)
    with httpx.Client(base_url=base, timeout=30) as c:
        r = password_login(c, user, password)
        if action == "register":
            token = csrf(c.get("/user/settings/security").text)
            r = c.post("/user/settings/security/webauthn/request_register", data={"name": "e2e-key"},
                       headers={"X-Csrf-Token": token})
            r.raise_for_status()
            pk = r.json()["publicKey"]
            dev = Device()
            r = c.post("/user/settings/security/webauthn/register", json=dev.attest(pk, origin),
                       headers={"X-Csrf-Token": token})
            if r.status_code != 201:
                sys.exit(f"register failed: HTTP {r.status_code} {r.text[:200]}")
            dev.save(path)
            print("registered")
        elif action == "login":
            if not r.headers["location"].endswith("/user/webauthn"):
                sys.exit(f"expected the WebAuthn prompt after the password, got redirect to {r.headers['location']}")
            token = csrf(c.get("/user/webauthn").text)
            r = c.get("/user/webauthn/assertion")
            r.raise_for_status()
            pk = r.json()["publicKey"]
            dev = Device.load(path)
            r = c.post("/user/webauthn/assertion", json=dev.assert_(pk, origin), headers={"X-Csrf-Token": token})
            if r.status_code != 200:
                sys.exit(f"WebAuthn login failed: HTTP {r.status_code} {r.text[:200]}")
            dev.save(path)
            page = c.get("/user/settings")      # redirects to the login page without a session
            if page.status_code != 200:
                sys.exit(f"WebAuthn login gave no session: /user/settings answered HTTP {page.status_code}")
            print("logged in")
        else:
            sys.exit(f"unknown action {action}")


if __name__ == "__main__":
    if len(sys.argv) != 7:
        sys.exit(__doc__)
    main(*sys.argv[1:])
