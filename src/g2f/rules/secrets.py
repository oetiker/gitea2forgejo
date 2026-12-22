"""Re-encrypt secrets from Gitea's formats into Forgejo keying. A value that cannot be decrypted stops the conversion."""
import base64
import binascii
import re
from pathlib import Path
from urllib.parse import urlparse

from g2f import ini
from g2f.crypto import DecryptError, forgejo_encrypt, gitea_decrypt_secret, gitea_decrypt_totp
from g2f.rules.base import Rule, register

GITEA_DEFAULT_SECRET_KEY = "!#@FDEWREWR&*("

_BASE32 = re.compile(r"[A-Z2-7]+=*")


class SecretKeyError(ValueError):
    """The secret key cannot be read; the message never holds a value of app.ini."""


def _read_key_file(path: Path) -> str:
    key = Path(path).read_text().strip()
    if not key:
        raise SecretKeyError(f"secret key file {path} is empty")      # Gitea refuses an empty key file as well
    return key


def load_secret_key(app_ini: Path, key_file: Path | None = None) -> tuple[str, list[str]]:
    """key_file (convert --secret-key-file) replaces SECRET_KEY and SECRET_KEY_URI of app.ini."""
    try:
        sec = ini.parse(Path(app_ini).read_text(encoding="utf-8-sig")).get("security", {})
    except ValueError as e:      # ini.parse names a line number at most
        raise SecretKeyError(f"{app_ini}: {e}") from None
    uri, verbatim = sec.get("SECRET_KEY_URI", ""), sec.get("SECRET_KEY", "")
    if uri and verbatim:
        raise SecretKeyError("app.ini sets both SECRET_KEY and SECRET_KEY_URI")
    if key_file is not None:
        warnings = ["--secret-key-file replaces the SECRET_KEY or SECRET_KEY_URI of app.ini"] if uri or verbatim else []
        return _read_key_file(key_file), warnings
    key = verbatim
    if uri:
        u = urlparse(uri)
        if u.scheme != "file":
            raise SecretKeyError(f"SECRET_KEY_URI scheme {u.scheme!r} is not supported")
        try:
            key = _read_key_file(Path(u.path))
        except OSError as e:
            raise SecretKeyError(f"cannot read {u.path}, the SECRET_KEY_URI file of app.ini ({type(e).__name__}); copy "
                                 "it from the Gitea host and name the copy with --secret-key-file") from None
    if not key:
        return GITEA_DEFAULT_SECRET_KEY, ["SECRET_KEY is empty; using Gitea's built-in default key"]
    return key, []


def _is_base32(text: str) -> bool:
    if not _BASE32.fullmatch(text):
        return False
    try:
        base64.b32decode(text + "=" * (-len(text) % 8))
    except (binascii.Error, ValueError):
        return False
    return True


def _two_factor(row, ctx):
    try:
        plain = gitea_decrypt_totp(ctx.secret_key, row["secret"])
        # Gitea stores a base32 TOTP secret. A wrong key can still yield valid base64 and UTF-8 for
        # short values, so the plain text must also be base32.
        if not _is_base32(plain):
            raise DecryptError("decrypted text is not a base32 TOTP secret; SECRET_KEY is probably wrong")
    except DecryptError as e:
        raise DecryptError(f"two_factor row {row['id']}: {e}") from e
    row["secret"] = forgejo_encrypt(ctx.secret_key, "totp", "secret", row["id"], plain.encode())
    return row


def _secret(row, ctx):
    try:
        plain = gitea_decrypt_secret(ctx.secret_key, row["data"]).replace("\r\n", "\n")
    except DecryptError as e:
        raise DecryptError(f"secret row {row['id']}: {e}") from e
    row["data"] = forgejo_encrypt(ctx.secret_key, "action_secret", "data", row["id"], plain.encode())
    return row


def _webhook(row, ctx):
    v = row.get("header_authorization_encrypted")
    if not v:
        row["header_authorization_encrypted"] = None
        return row
    try:
        plain = gitea_decrypt_secret(ctx.secret_key, v)
    except DecryptError as e:
        raise DecryptError(f"webhook row {row['id']}: {e}") from e
    row["header_authorization_encrypted"] = forgejo_encrypt(ctx.secret_key, "webhook", "header_authorization_encrypted",
                                                            row["id"], plain.encode())
    return row


register(Rule("two_factor", transform=_two_factor))
register(Rule("secret", drop={"description": "Forgejo secrets have no description"}, transform=_secret))
register(Rule("webhook", drop={"name": "Forgejo webhooks have no name"}, transform=_webhook))
