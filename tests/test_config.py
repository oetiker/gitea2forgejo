import stat

import pytest

from g2f import commands
from g2f.cli import build_parser
from g2f.config import ConfigError, convert_config, load_gitea_defaults, load_known_keys, write_config
from g2f.ini import parse

GITEA = """APP_NAME = Example
[database]
DB_TYPE = postgres
HOST = pg.example.org:5432
PASSWD = old
[security]
SECRET_KEY = s3cret
INTERNAL_TOKEN = tok
[actions]
ENABLED = true
[server]
SOME_GITEA_ONLY = 1
"""
DB = {"HOST": "db:5432", "NAME": "forgejo", "USER": "f", "PASSWD": "p"}
KNOWN = load_known_keys()
DEFAULTS = load_gitea_defaults()


def pwfile(tmp_path):
    f = tmp_path / "db-password"
    f.write_text("p#1;x\n")
    return f


def conv(src, db=None, **kw):
    return convert_config(src, db or {}, KNOWN, gitea_defaults=DEFAULTS, **kw)


def doc(src, db=None, **kw):
    return parse(conv(src, db, **kw)[0])


def test_config():
    text, lines = conv(GITEA, DB)
    d = parse(text)
    assert d["database"] == {"DB_TYPE": "postgres", **DB}
    assert d["security"]["SECRET_KEY"] == "s3cret"
    assert d["actions"]["DEFAULT_ACTIONS_URL"] == "github"
    assert d["repository"]["ROOT"] == "data/gitea-repositories"      # Forgejo's own default is data/forgejo-repositories
    assert any("SOME_GITEA_ONLY" in l for l in lines)
    assert not any("s3cret" in l for l in lines)
    text2, _ = conv(GITEA + "APP_DATA_PATH = /var/lib/gitea/data\n[repository]\n")
    assert parse(text2)["repository"]["ROOT"] == "/var/lib/gitea/data/gitea-repositories"
    text3, _ = conv(GITEA + "[repository]\nROOT = /srv/repos\n")
    assert parse(text3)["repository"]["ROOT"] == "/srv/repos"


def test_repository_root_empty_gets_gitea_default():
    d = parse(conv("[repository]\nROOT =\n")[0])
    assert d["repository"]["ROOT"] == "data/gitea-repositories"


def test_default_actions_url():
    def url(extra):
        return parse(conv(extra)[0])["actions"]["DEFAULT_ACTIONS_URL"]
    assert url("[actions]\nDEFAULT_ACTIONS_URL = self\n") == "self"
    assert url("[actions]\nDEFAULT_ACTIONS_URL =\n") == "github"
    assert url("[actions]\nDEFAULT_ACTIONS_URL = https://gitea.com\n") == "github"   # Gitea's own fallback
    with pytest.raises(ConfigError, match=r"\[actions\] DEFAULT_ACTIONS_URL"):
        url("[actions]\nDEFAULT_ACTIONS_URL = gitea\n")


def test_known_keys_cover_secrets():
    known = load_known_keys()
    assert len(known) > 500
    assert {("security", "SECRET_KEY"), ("security", "SECRET_KEY_URI"), ("security", "INTERNAL_TOKEN"),
            ("oauth2", "JWT_SECRET"), ("server", "LFS_JWT_SECRET"), ("server", "APP_DATA_PATH"),
            ("actions", "DEFAULT_ACTIONS_URL"), ("", "WORK_PATH")} <= known
    # read through struct field names (go-ini SnackCase) and through keys built from a prefix
    assert {("repository", "FORCE_PRIVATE"), ("repository", "DEFAULT_PRIVATE"), ("cors", "ALLOW_DOMAIN"),
            ("oauth2", "JWT_SIGNING_ALGORITHM"), ("server", "LFS_JWT_SECRET_URI")} <= known
    assert ("actions", "WORKFLOW_DIRS") not in known
    # Forgejo reads this key in [webhook] only, so the name alone must not make it known
    assert ("security", "ALLOWED_HOST_LIST") not in known and ("webhook", "ALLOWED_HOST_LIST") in known


def test_known_in_freeform_and_storage_sections():
    text, lines = conv("[log.file]\nWHATEVER = 1\n[lfs]\nMINIO_BUCKET = b\n[queue.x]\nQ = 1\n", work_path="/w")
    assert lines == []


# go-ini expands %(NAME)s when a value is read (key.go transformValue); ini.dump does not escape it.

def test_expansion_gitea_already_expanded_is_fine():
    src = "[server]\nDOMAIN = git.example\nROOT_URL = https://%(DOMAIN)s/\n"
    d = parse(conv(src)[0])
    assert d["server"]["ROOT_URL"] == "https://%(DOMAIN)s/"       # carried raw, both expand it the same way


def test_expansion_unresolved_reference_is_fine():
    src = "[security]\nSECRET_KEY = ab%(nothing)scd\n"
    assert parse(conv(src)[0])["security"]["SECRET_KEY"] == "ab%(nothing)scd"


def test_expansion_through_dropped_database_section_refused():
    # a child section reads its parent's keys, and [database] is replaced
    src = "[database.sub]\nSSH_DOMAIN = %(HOST)s\n[database]\nHOST = pg:5432\n"
    with pytest.raises(ConfigError) as e:
        conv(src, {"HOST": "db:5432"})
    assert "[database.sub] SSH_DOMAIN" in str(e.value) and "pg:5432" not in str(e.value) and "db:5432" not in str(e.value)


def test_expansion_of_new_database_value_refused():
    src = "[database]\nNAME = x\n[security]\nNAME = other\n"
    # a password that looks like a reference to a key of the same section
    with pytest.raises(ConfigError, match=r"\[database\] PASSWD"):
        conv(src, {"PASSWD": "%(NAME)s", "NAME": "forgejo"})
    # same text with no key to resolve it reads back unchanged
    conv("", {"PASSWD": "%(zzz)s"})


def test_expansion_default_section_reference_keeps_working():
    src = "RUN_USER = git\n[server]\nSTATIC_ROOT_PATH = /home/%(RUN_USER)s/app\n"
    d = parse(conv(src)[0])
    assert d["server"]["STATIC_ROOT_PATH"] == "/home/%(RUN_USER)s/app"


def test_expansion_new_key_resolving_a_reference_refused():
    # [actions] DEFAULT_ACTIONS_URL is added by g2f; a reference to it that Gitea left as is would now expand
    src = "[actions]\nENABLED = true\n[server]\nNOTE = %(DEFAULT_ACTIONS_URL)s\n[actions.x]\nY = %(DEFAULT_ACTIONS_URL)s\n"
    with pytest.raises(ConfigError, match=r"\[actions\.x\] Y"):
        conv(src)


def test_expansion_cycle_is_refused_not_looped():
    src = "[a]\nX = %(Y)s\nY = %(X)s\n"
    with pytest.raises(ConfigError):
        conv(src)


def test_write_config_mode_and_cli(tmp_path, capsys):
    app = tmp_path / "app.ini"
    app.write_text(GITEA)
    out = tmp_path / "forgejo-app.ini"
    args = build_parser().parse_args(["config", str(app), "--db-host", "db:5432", "--db-name", "forgejo",
                                      "--db-user", "f", "--db-passwd-file", str(pwfile(tmp_path)), "--out", str(out)])
    assert commands.run(args) == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert parse(out.read_text())["database"]["HOST"] == "db:5432"
    assert parse(out.read_text())["database"]["PASSWD"] == "p#1;x"
    printed = capsys.readouterr().out
    assert "SOME_GITEA_ONLY" in printed and "s3cret" not in printed


def test_cli_refusal_is_one_line(tmp_path, capsys):
    app = tmp_path / "app.ini"
    app.write_text("[database.sub]\nA = %(HOST)s\n[database]\nHOST = pw-secret\n")
    out = tmp_path / "o.ini"
    args = build_parser().parse_args(["config", str(app), "--db-host", "h", "--db-name", "n",
                                      "--db-user", "u", "--db-passwd-file", str(pwfile(tmp_path)), "--out", str(out)])
    assert commands.run(args) == 1
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "[database.sub] A" in err and "pw-secret" not in err
    assert not out.exists()


def test_cli_missing_out_directory_is_one_line(tmp_path, capsys):
    app = tmp_path / "app.ini"
    app.write_text(GITEA)
    args = build_parser().parse_args(["config", str(app), "--db-host", "h", "--db-name", "n", "--db-user", "u",
                                      "--db-passwd-file", str(pwfile(tmp_path)), "--out", str(tmp_path / "missing" / "o.ini")])
    assert commands.run(args) == 1
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "no Forgejo app.ini was written" in err


# SETTING_MAP

def test_allowed_host_list_moves_to_webhook():
    text, lines = conv("[security]\nALLOWED_HOST_LIST = private\n")
    d = parse(text)
    assert d["webhook"]["ALLOWED_HOST_LIST"] == "private" and "ALLOWED_HOST_LIST" not in d["security"]
    assert any("[security] ALLOWED_HOST_LIST" in l and "moved" in l for l in lines)
    d = doc("[security]\nALLOWED_HOST_LIST = private\n[webhook]\nALLOWED_HOST_LIST = *\n")
    assert d["webhook"]["ALLOWED_HOST_LIST"] == "*"


def test_two_factor_enforced_maps():
    d = doc("[security]\nTWO_FACTOR_AUTH = enforced\n")
    assert d["security"]["GLOBAL_TWO_FACTOR_REQUIREMENT"] == "all" and "TWO_FACTOR_AUTH" not in d["security"]
    assert "GLOBAL_TWO_FACTOR_REQUIREMENT" not in doc("[security]\nTWO_FACTOR_AUTH =\n")["security"]
    with pytest.raises(ConfigError, match=r"\[security\] TWO_FACTOR_AUTH"):
        conv("[security]\nTWO_FACTOR_AUTH = admin\n")


def test_password_signin_form_maps():
    d = doc("[service]\nENABLE_PASSWORD_SIGNIN_FORM = false\n")
    assert d["service"]["ENABLE_INTERNAL_SIGNIN"] == "false" and "ENABLE_PASSWORD_SIGNIN_FORM" not in d["service"]
    assert "ENABLE_INTERNAL_SIGNIN" not in doc("[service]\nENABLE_PASSWORD_SIGNIN_FORM = true\n")["service"]


def test_require_signin_view_expensive_narrows_with_report():
    text, lines = conv("[service]\nREQUIRE_SIGNIN_VIEW = expensive\n")
    assert parse(text)["service"]["REQUIRE_SIGNIN_VIEW"] == "true"
    assert any("[service] REQUIRE_SIGNIN_VIEW" in l for l in lines)
    assert parse(conv("[service]\nREQUIRE_SIGNIN_VIEW = true\n")[0])["service"]["REQUIRE_SIGNIN_VIEW"] == "true"
    with pytest.raises(ConfigError, match=r"\[service\] REQUIRE_SIGNIN_VIEW"):
        conv("[service]\nREQUIRE_SIGNIN_VIEW = nope\n")


def test_x_frame_options_moves_to_cors():
    d = doc("[security]\nX_FRAME_OPTIONS = DENY\n")
    assert d["cors"]["X_FRAME_OPTIONS"] == "DENY" and "X_FRAME_OPTIONS" not in d["security"]


def test_qos_is_reported_not_blocking():
    _, lines = conv("[qos]\nENABLED = true\nMAX_INFLIGHT = 10\n")
    assert any(l.startswith("[qos] ENABLED") for l in lines)


# strict mode

def test_unread_key_in_access_section_stops_with_names_only():
    with pytest.raises(ConfigError) as e:
        conv("[security]\nCONTENT_SECURITY_POLICY_GENERAL = default-src 'none'\n[service]\nENABLE_PASSKEY_AUTHENTICATION = false\n")
    msg = str(e.value)
    assert "[security] CONTENT_SECURITY_POLICY_GENERAL" in msg and "[service] ENABLE_PASSKEY_AUTHENTICATION" in msg
    assert "default-src" not in msg


def test_unread_key_at_default_or_report_only_does_not_stop():
    _, lines = conv("[service]\nENABLE_PASSKEY_AUTHENTICATION = true\n[security]\nCONTENT_SECURITY_POLICY_GENERAL =\n"
                    "[actions]\nWORKFLOW_DIRS = .gitea/workflows\n[oauth2]\nCUSTOM_SCHEMES = a,b\n")
    assert any("[service] ENABLE_PASSKEY_AUTHENTICATION" in l for l in lines)
    assert any("[actions] WORKFLOW_DIRS" in l for l in lines)


def test_accepted_key_passes():
    src = "[security]\nCONTENT_SECURITY_POLICY_GENERAL = x\n"
    _, lines = conv(src, accepted=frozenset({("security", "CONTENT_SECURITY_POLICY_GENERAL")}))
    assert any("CONTENT_SECURITY_POLICY_GENERAL" in l and "accepted" in l for l in lines)


def test_unread_key_outside_access_sections_is_reported():
    _, lines = conv("[ui]\nFILE_ICON_THEME = material\n")
    assert any(l.startswith("[ui] FILE_ICON_THEME") for l in lines)


# [database]

def test_database_pool_keys_carried_and_server_keys_reported():
    src = "[database]\nDB_TYPE = postgres\nHOST = old\nMAX_OPEN_CONNS = 7\nLOG_SQL = false\nSSL_MODE = require\nSCHEMA = gitea\n"
    text, lines = conv(src, DB)
    d = parse(text)["database"]
    assert d == {"DB_TYPE": "postgres", "MAX_OPEN_CONNS": "7", "LOG_SQL": "false", "SSL_MODE": "require", **DB}
    assert any(l.startswith("[database] SCHEMA") for l in lines)
    assert not any("MAX_OPEN_CONNS" in l for l in lines)


# pinned defaults and WORK_PATH

def test_gitea_defaults_are_pinned_when_unset():
    d = doc(GITEA)
    assert d["server"]["SSH_SERVER_HOST_KEYS"] == "ssh/gitea.rsa,ssh/gitea.ed25519,ssh/gitea.ecdsa,ssh/gogs.rsa"
    assert d["session"]["COOKIE_NAME"] == "i_like_gitea"
    assert d["security"]["COOKIE_REMEMBER_NAME"] == "gitea_incredible"
    assert d["repository"]["USE_COMPAT_SSH_URI"] == "false"
    assert d["attachment"]["MAX_SIZE"] == "100"


def test_configured_values_are_not_pinned_over():
    d = doc("[session]\nCOOKIE_NAME = mine\n[server]\nSSH_SERVER_HOST_KEYS = ssh/x\n[attachment]\nMAX_SIZE = 5\n"
            "[repository]\nUSE_COMPAT_SSH_URI = true\n")
    assert (d["session"]["COOKIE_NAME"], d["server"]["SSH_SERVER_HOST_KEYS"], d["attachment"]["MAX_SIZE"],
            d["repository"]["USE_COMPAT_SSH_URI"]) == ("mine", "ssh/x", "5", "true")
    assert doc("[session]\nCOOKIE_NAME =\n")["session"]["COOKIE_NAME"] == "i_like_gitea"


def test_work_path():
    text, lines = conv(GITEA)
    assert any(l.startswith("top level WORK_PATH") for l in lines)
    text, lines = conv(GITEA, work_path="/var/lib/gitea")
    assert parse(text)[""]["WORK_PATH"] == "/var/lib/gitea" and not any("WORK_PATH" in l for l in lines)
    text, lines = conv("WORK_PATH = /srv/g\n", work_path="/var/lib/gitea")
    assert parse(text)[""]["WORK_PATH"] == "/srv/g" and not any("WORK_PATH" in l for l in lines)


def test_ini_syntax_error_names_line_not_content(tmp_path, capsys):
    app = tmp_path / "app.ini"
    app.write_text('[security]\nSECRET_KEY = """hunter2-secret\n')
    out = tmp_path / "o.ini"
    args = build_parser().parse_args(["config", str(app), "--db-host", "h", "--db-name", "n",
                                      "--db-user", "u", "--db-passwd-file", str(pwfile(tmp_path)), "--out", str(out)])
    assert commands.run(args) == 1
    err = capsys.readouterr().err
    assert "line 2" in err and "hunter2" not in err and not out.exists()
    with pytest.raises(ConfigError) as e:
        write_config(app, DB, out)
    assert "hunter2" not in str(e.value)


def test_x_frame_options_security_wins_over_cors():
    text, lines = conv("[security]\nX_FRAME_OPTIONS = DENY\n[cors]\nX_FRAME_OPTIONS = SAMEORIGIN\n")
    d = parse(text)
    assert d["cors"]["X_FRAME_OPTIONS"] == "DENY" and "X_FRAME_OPTIONS" not in d["security"]
    assert any("replaces the [cors] value" in l and "SAMEORIGIN" not in l for l in lines)


def test_nested_struct_sections_are_known():
    for section, key in [("repository.signing", "SIGNING_KEY"), ("repository.signing", "DEFAULT_TRUST_MODEL"),
                         ("repository.issue", "LOCK_REASONS"), ("repository.release", "ALLOWED_TYPES"),
                         ("ui.notification", "MIN_TIMEOUT"), ("ui.meta", "AUTHOR"), ("ui.svg", "ENABLE_RENDER"),
                         ("ui.csv", "MAX_FILE_SIZE"), ("ui.admin", "USER_PAGING_NUM"), ("ui.user", "REPO_PAGING_NUM"),
                         ("git.timeout", "MIGRATE"), ("cache", "ADAPTER"), ("cache", "ITEM_TTL"),
                         ("cache.last_commit", "ITEM_TTL")]:
        assert (section, key) in KNOWN, (section, key)
    # not part of the parent section
    assert ("repository", "SIGNING_KEY") not in KNOWN and ("git", "TIMEOUT") not in KNOWN
    _, lines = conv("[repository.signing]\nSIGNING_KEY = ABC\nDEFAULT_TRUST_MODEL = committer\n"
                    "[repository.issue]\nLOCK_REASONS = a,b\n")
    assert not any("SIGNING_KEY" in l or "LOCK_REASONS" in l or "TRUST_MODEL" in l for l in lines)


def test_signing_format_moves_to_format():
    text, lines = conv("[repository.signing]\nSIGNING_FORMAT = ssh\nSIGNING_KEY = /k.pub\n")
    d = parse(text)["repository.signing"]
    assert d["FORMAT"] == "ssh" and "SIGNING_FORMAT" not in d and d["SIGNING_KEY"] == "/k.pub"
    assert any("SIGNING_FORMAT" in l and "moved" in l for l in lines)
    assert "FORMAT" not in doc("[repository.signing]\nSIGNING_FORMAT =\n")["repository.signing"]
    with pytest.raises(ConfigError, match=r"\[repository.signing\] SIGNING_FORMAT"):
        conv("[repository.signing]\nSIGNING_FORMAT = x509\n")


def test_trusted_ssh_keys_stay_gitea_only():
    with pytest.raises(ConfigError, match=r"\[repository.signing\] TRUSTED_SSH_KEYS"):
        conv("[repository.signing]\nTRUSTED_SSH_KEYS = a\n")


def test_admin_disabled_features():
    d = doc("[admin]\nUSER_DISABLED_FEATURES = deletion,manage_ssh_keys\nEXTERNAL_USER_DISABLE_FEATURES = manage_password\n")["admin"]
    assert d["USER_DISABLED_FEATURES"] == "deletion,manage_ssh_keys"
    assert d["EXTERNAL_USER_DISABLE_FEATURES"] == "manage_password,deletion,manage_ssh_keys"   # Gitea's union
    assert doc("[admin]\nUSER_DISABLED_FEATURES = deletion\n")["admin"]["EXTERNAL_USER_DISABLE_FEATURES"] == "deletion"
    for src in ("[admin]\nUSER_DISABLED_FEATURES = deletion,manage_mfa\n",
                "[admin]\nEXTERNAL_USER_DISABLE_FEATURES = change_username\n"):
        with pytest.raises(ConfigError) as e:
            conv(src)
        assert "[admin] " in str(e.value) and "manage_mfa" not in str(e.value) and "change_username" not in str(e.value)
    acc = frozenset({("admin", "USER_DISABLED_FEATURES"), ("admin", "EXTERNAL_USER_DISABLE_FEATURES")})
    d = doc("[admin]\nUSER_DISABLED_FEATURES = deletion,manage_mfa\n", accepted=acc)["admin"]
    assert d["USER_DISABLED_FEATURES"] == "deletion" and d["EXTERNAL_USER_DISABLE_FEATURES"] == "deletion"


def test_unknown_key_in_admin_section_stops():
    with pytest.raises(ConfigError, match=r"\[admin\] SOME_NEW_KEY"):
        conv("[admin]\nSOME_NEW_KEY = 1\n")


def test_database_ssl_mode_carried():
    d = doc("[database]\nSSL_MODE = require\nHOST = old\n", DB)["database"]
    assert d["SSL_MODE"] == "require" and d["HOST"] == "db:5432"


def test_key_unknown_to_gitea_is_not_called_unread():
    _, lines = conv("[ui]\nSOME_FORK_KEY = 1\n")
    assert lines[-1] == "[ui] SOME_FORK_KEY: not a Gitea 1.27.3 setting; check whether Forgejo reads it"


def test_keys_that_g2f_writes_are_not_reported():
    _, lines = conv("[repository.signing]\nSIGNING_FORMAT = ssh\n[service]\nENABLE_PASSWORD_SIGNIN_FORM = false\n"
                    "[security]\nTWO_FACTOR_AUTH = enforced\n", work_path="/w")
    assert len(lines) == 3 and not any("not a Gitea" in l or "not read" in l for l in lines)


def test_cli_missing_password_file_is_one_line(tmp_path, capsys):
    app = tmp_path / "app.ini"
    app.write_text(GITEA)
    args = build_parser().parse_args(["config", str(app), "--db-host", "h", "--db-name", "n", "--db-user", "u",
                                      "--db-passwd-file", str(tmp_path / "none"), "--out", str(tmp_path / "o.ini")])
    assert commands.run(args) == 1
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "none" in err


def test_old_keys_of_the_gitea_container_image_are_carried():
    text, lines = conv("[repository.local]\nLOCAL_COPY_PATH = /data/a\n[repository.upload]\nTEMP_PATH = /data/b\n",
                       work_path="/w")
    assert lines == [] and parse(text)["repository.upload"]["TEMP_PATH"] == "/data/b"
