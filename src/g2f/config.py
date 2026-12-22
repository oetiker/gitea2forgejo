"""g2f config."""
import os
import posixpath
import re
from importlib.resources import files
from pathlib import Path

from g2f import ini

_VAR = re.compile(r"%\(([^)]+)\)s")   # go-ini ini.go varPattern
_DEPTH = 99                           # go-ini depthValues
_MAX_NESTING = 20                     # go-ini would recurse without bound; refuse long reference chains

# Sections whose keys carry access control: a Gitea key in one of them that Forgejo does not read, and that is not
# at its Gitea default, stops `g2f config` (a section name also covers its children, "service.explore").
ACCESS_SECTIONS = ("service", "security", "repository", "openid", "oauth2", "actions", "cors", "webhook", "admin", "auth")
# Sections that take arbitrary keys (log writers, queues, cron tasks, markup renderers, ...): nothing is unknown there.
FREEFORM_SECTIONS = ("log", "storage", "queue", "cron", "markup", "highlight.mapping", "git.config",
                     "repository.mimetype_mapping", "mailer.override_header", "ssh.minimum_key_sizes")
# Sections that Forgejo builds a storage from; they take the storage keys (tools/extract-ini-keys.py, "@storage").
STORAGE_SECTIONS = ("lfs", "attachment", "packages", "avatar", "repo-avatar", "repo-archive", "actions_log",
                    "actions.artifacts", "storage")

# Gitea keys that Forgejo does not read and whose loss is harmless: the effect is cosmetic, tuning only, handled
# elsewhere by g2f, or narrows access. They are reported, never stop `g2f config`.
REPORT_ONLY = {
    ("actions", "MAX_CONCURRENT_TASK_PICKS"): "tuning",
    ("actions", "MAX_RERUN_ATTEMPTS"): "tuning",
    ("actions", "WORKFLOW_DIRS"): "g2f convert records the workflow directory of every run",
    ("actions", "SCOPED_WORKFLOW_DIRS"): "Gitea-only feature",
    ("repository", "ALLOW_FORK_INTO_SAME_OWNER"): "Forgejo never allows it: narrower",
    ("repository", "DEFAULT_TEMPLATE_REPO_UNITS"): "default for new template repositories",
    ("repository", "STREAM_ARCHIVES"): "tuning",
    ("repository.release", "FILE_MAX_SIZE"): "upload limit",
    ("repository.release", "MAX_FILES"): "upload limit",
    ("repository.pull-request", "ADD_CO_COMMITTER_TRAILERS"): "commit message text",
    ("repository.pull-request", "DEFAULT_DELETE_BRANCH_AFTER_MERGE"): "g2f convert writes it into each pull request unit",
    ("repository.pull-request", "DEFAULT_TITLE_SOURCE"): "default title of new pull requests",
    ("repository.pull-request", "DELAY_CHECK_FOR_INACTIVE_DAYS"): "tuning",
    ("security", "RECORD_USER_SIGNUP_METADATA"): "Gitea-only audit data",
    ("security", "X_CONTENT_TYPE_OPTIONS"): "header text",
    ("oauth2", "CUSTOM_SCHEMES"): "extra redirect schemes are refused by Forgejo: narrower",
}

# Gitea defaults that Forgejo does not share (modules/setting, compared in both trees). When the Gitea file leaves the
# key unset or empty the Gitea value is written, so sessions, clone URLs and limits do not change with the switch.
PINNED_DEFAULTS = {
    ("server", "SSH_SERVER_HOST_KEYS"): "ssh/gitea.rsa,ssh/gitea.ed25519,ssh/gitea.ecdsa,ssh/gogs.rsa",   # Forgejo: rsa only
    ("session", "COOKIE_NAME"): "i_like_gitea",              # Forgejo: session; a new name logs everybody out
    ("security", "COOKIE_REMEMBER_NAME"): "gitea_incredible",   # Forgejo: persistent
    ("repository", "USE_COMPAT_SSH_URI"): "false",           # Forgejo: true, which changes the shown clone URL
    ("attachment", "MAX_SIZE"): "100",                       # Forgejo: 2048 (MB)
}

# Keys that Gitea 1.22 read, Gitea 1.27.3 does not, and Forgejo 16.0.5 still does. Old app.ini files have them, and the
# container image of Gitea 1.27.3 still writes LOCAL_COPY_PATH and TEMP_PATH. None of them controls access.
OLD_GITEA_KEYS = {
    ("", "I_AM_BEING_UNSAFE_RUNNING_AS_ROOT"), ("git.timeout", "CLONE"), ("git.timeout", "DEFAULT"),
    ("git.timeout", "PULL"), ("markdown", "ENABLE_HARD_LINE_BREAK_IN_COMMENTS"),
    ("markdown", "ENABLE_HARD_LINE_BREAK_IN_DOCUMENTS"), ("packages", "CHUNKED_UPLOAD_PATH"),
    ("repository.local", "LOCAL_COPY_PATH"), ("repository.upload", "TEMP_PATH"), ("server", "OFFLINE_MODE"),
    ("server", "SSH_KEYGEN_PATH"), ("server", "SSH_KEY_TEST_PATH"),
}

# [database] keys that describe the old database server: they are not carried over and are reported. SSL_MODE is
# carried: the Forgejo database is remote as well, and dropping "require" would drop TLS.
DATABASE_CONNECTION_KEYS = {
    "DB_TYPE", "HOST", "NAME", "USER", "PASSWD", "PASSWD_URI", "HOST_PRIMARY", "HOST_REPLICA", "LOAD_BALANCE_POLICY",
    "LOAD_BALANCE_WEIGHTS", "SCHEMA", "PATH", "SQLITE_TIMEOUT", "SQLITE_JOURNAL_MODE", "CHARSET_COLLATION",
}

_BOOL = {"1": True, "t": True, "T": True, "true": True, "TRUE": True, "True": True, "YES": True, "yes": True,
         "Yes": True, "y": True, "ON": True, "on": True, "On": True, "0": False, "f": False, "F": False,
         "FALSE": False, "false": False, "False": False, "NO": False, "no": False, "No": False, "n": False,
         "OFF": False, "off": False, "Off": False}      # go-ini parseBool


class ConfigError(Exception):
    """Raised with section and key names only, never values."""


def _split_lines(name: str) -> list[list[str]]:
    return [line.split("\t") for line in files("g2f").joinpath(name).read_text().splitlines()]


def load_gitea_keys() -> dict[tuple[str, str], bool]:
    """Every (section, key) of Gitea 1.27.3 -> whether Forgejo 16.0.5 reads it too (tools/extract-ini-keys.py);
    "" is the top-level section."""
    return {(s, k): shared == "yes" for s, k, shared in _split_lines("gitea_ini_keys.txt")}


def load_known_keys() -> set[tuple[str, str]]:
    """(section, key) pairs of Gitea, 1.27.3 or older, that Forgejo 16.0.5 reads."""
    return {sk for sk, shared in load_gitea_keys().items() if shared} | OLD_GITEA_KEYS


def load_gitea_defaults() -> dict[tuple[str, str], str]:
    """Defaults Gitea 1.27.3 documents in app.example.ini (tools/extract-gitea-defaults.py)."""
    return {(s, k): v for s, k, v in _split_lines("gitea_ini_defaults.txt")}


def _under(section: str, names: tuple[str, ...]) -> bool:
    return any(section == n or section.startswith(n + ".") for n in names)


def is_known(section: str, key: str, known: set[tuple[str, str]]) -> bool:
    if (section, key) in known or _under(section, FREEFORM_SECTIONS):
        return True
    return _under(section, STORAGE_SECTIONS) and ("@storage", key) in known


def _where(section: str, key: str) -> str:
    return f"[{section}] {key}" if section else f"{key} (top level)"


def _get_key(d: dict, section: str, name: str) -> tuple[str, str] | None:
    """go-ini Section.GetKey: own keys, then the nearest existing parent section ("a.b" -> "a")."""
    if name in d.get(section, {}):
        return section, name
    sname = section
    while "." in sname:
        sname = sname[:sname.rindex(".")]
        if sname in d:
            return _get_key(d, sname, name)
    return None


def _string(d: dict, section: str, name: str, nesting: int = 0) -> str:
    """go-ini Key.String(): the value with %(NAME)s references expanded (key.go transformValue)."""
    if nesting > _MAX_NESTING:
        raise ConfigError(f"{_where(section, name)}: references to other keys are nested too deeply")
    val = d[section][name]
    if "%" not in val:
        return val
    for _ in range(_DEPTH):
        m = _VAR.search(val)
        if m is None:
            break
        ref = m.group(1)
        nk = _get_key(d, section, ref)
        if nk is None or nk == (section, name):
            nk = ("", ref) if ref in d.get("", {}) else None
            if nk is None:
                break
        val = val.replace(m.group(0), _string(d, nk[0], nk[1], nesting + 1))
    return val


def _read(d: dict, section: str, name: str) -> str | None:
    """Expanded value of a key as Gitea reads it, or None when the key does not exist (also through parents)."""
    nk = _get_key(d, section, name)
    return None if nk is None else _string(d, nk[0], nk[1])


def _check_expansion(src: dict, out: dict, new: set[tuple[str, str]]) -> None:
    """Forgejo expands %(NAME)s when it reads a value, and ini.dump does not escape it. Every key must read
    back as Gitea read it (carried keys) or as written (keys g2f sets itself)."""
    if not any("%" in v for kv in out.values() for v in kv.values()):
        return
    for section, kv in out.items():
        for key, raw in kv.items():
            expected = raw if (section, key) in new else _string(src, section, key)
            if _string(out, section, key) != expected:
                raise ConfigError(
                    f"{_where(section, key)}: the value contains a %(NAME)s reference that Forgejo would expand "
                    "differently from Gitea; remove or resolve the reference in app.ini and run g2f config again")


class _Out:
    """The Forgejo document under construction, the keys g2f wrote itself, and the report."""

    def __init__(self, src: dict):
        self.src = src
        self.d = {s: dict(kv) for s, kv in src.items()}
        self.new: set[tuple[str, str]] = set()
        self.lines: list[str] = []
        self.accepted: frozenset[tuple[str, str]] = frozenset()

    def read(self, section: str, key: str) -> str | None:
        return _read(self.src, section, key)

    def set(self, section: str, key: str, value: str) -> None:
        self.d.setdefault(section, {})[key] = value
        self.new.add((section, key))

    def drop(self, section: str, key: str) -> None:
        self.d.get(section, {}).pop(key, None)

    def report(self, text: str) -> None:
        self.lines.append(text)


def _bool(v: str | None, default: bool) -> bool:
    """go-ini MustBool: an unset, empty or invalid value is the default."""
    return _BOOL.get(v, default) if v is not None else default


# SETTING_MAP: Gitea keys that Forgejo reads under another name or section, or reads with another meaning.
# Each handler gets the Gitea value as Gitea reads it and edits the Forgejo document.

def _move_allowed_host_list(o: _Out, value: str) -> None:
    # Gitea 1.27: [webhook] ALLOWED_HOST_LIST, else [security] ALLOWED_HOST_LIST, else "external";
    # Forgejo reads [webhook] only.
    o.drop("security", "ALLOWED_HOST_LIST")
    if o.read("webhook", "ALLOWED_HOST_LIST"):
        o.report("[security] ALLOWED_HOST_LIST: not read by Forgejo; [webhook] ALLOWED_HOST_LIST already sets the list")
    elif value:
        o.set("webhook", "ALLOWED_HOST_LIST", value)
        o.report("[security] ALLOWED_HOST_LIST: moved to [webhook] ALLOWED_HOST_LIST, where Forgejo reads it")


def _two_factor(o: _Out, value: str) -> None:
    o.drop("security", "TWO_FACTOR_AUTH")
    if value == "":
        return
    if value != "enforced":
        raise ConfigError("[security] TWO_FACTOR_AUTH: Gitea does not accept this value; fix app.ini first")
    o.set("security", "GLOBAL_TWO_FACTOR_REQUIREMENT", "all")
    o.report("[security] TWO_FACTOR_AUTH: written as GLOBAL_TWO_FACTOR_REQUIREMENT = all, the Forgejo setting")


def _password_signin(o: _Out, value: str) -> None:
    o.drop("service", "ENABLE_PASSWORD_SIGNIN_FORM")
    if _bool(value, True):
        return
    o.set("service", "ENABLE_INTERNAL_SIGNIN", "false")
    o.report("[service] ENABLE_PASSWORD_SIGNIN_FORM: written as ENABLE_INTERNAL_SIGNIN = false, the Forgejo setting; "
             "Forgejo then also refuses password sign-in outside the form")


def _require_signin_view(o: _Out, value: str) -> None:
    if value in _BOOL or value == "":
        return
    if value != "expensive":
        raise ConfigError("[service] REQUIRE_SIGNIN_VIEW: Gitea does not accept this value; fix app.ini first")
    o.set("service", "REQUIRE_SIGNIN_VIEW", "true")
    o.report("[service] REQUIRE_SIGNIN_VIEW: Forgejo has no \"expensive\" mode; written as true, so anonymous "
             "visitors see nothing without signing in (narrower than Gitea)")


def _move_x_frame_options(o: _Out, value: str) -> None:
    # Gitea 1.27 (security.go): [security] X_FRAME_OPTIONS wins when the key exists, [cors] is the deprecated fallback.
    o.drop("security", "X_FRAME_OPTIONS")
    replaced = o.read("cors", "X_FRAME_OPTIONS") not in (None, value)
    o.set("cors", "X_FRAME_OPTIONS", value)
    o.report("[security] X_FRAME_OPTIONS: moved to [cors] X_FRAME_OPTIONS, where Forgejo reads it"
             + ("; it replaces the [cors] value, which Gitea did not use" if replaced else ""))


def _signing_format(o: _Out, value: str) -> None:
    # Gitea reads [repository.signing] SIGNING_FORMAT, Forgejo reads FORMAT; both accept openpgp (default) and ssh.
    o.drop("repository.signing", "SIGNING_FORMAT")
    if value == "":
        return
    if value not in ("openpgp", "ssh"):
        raise ConfigError("[repository.signing] SIGNING_FORMAT: Forgejo does not accept this value; fix app.ini first")
    o.set("repository.signing", "FORMAT", value)
    o.report("[repository.signing] SIGNING_FORMAT: moved to [repository.signing] FORMAT, where Forgejo reads it")


# Forgejo (modules/setting/admin.go) knows four user features; Gitea also has manage_mfa, manage_credentials,
# change_username and change_full_name, which Forgejo ignores: a disabled ability would come back.
FORGEJO_USER_FEATURES = {"deletion", "manage_ssh_keys", "manage_gpg_keys", "manage_password"}


def _features(value: str | None) -> list[str]:
    return [f.strip() for f in (value or "").split(",") if f.strip()]


def _user_features(o: _Out, value: str) -> None:
    # Gitea: external users have EXTERNAL_USER_DISABLE_FEATURES plus USER_DISABLED_FEATURES; Forgejo reads the two
    # keys separately, so the union is written to the external key.
    user = _features(o.read("admin", "USER_DISABLED_FEATURES"))
    external = _features(o.read("admin", "EXTERNAL_USER_DISABLE_FEATURES"))
    union = list(dict.fromkeys(external + user))
    for key, features in (("USER_DISABLED_FEATURES", user), ("EXTERNAL_USER_DISABLE_FEATURES", union)):
        if not features and o.read("admin", key) is None:
            continue
        unsupported = [f for f in features if f not in FORGEJO_USER_FEATURES]
        if unsupported and ("admin", key) not in o.accepted:
            raise ConfigError(f"[admin] {key}: Forgejo cannot disable all of these features, so a disabled ability "
                              "would come back; remove them or confirm with --accept SECTION:KEY")
        if unsupported:
            o.report(f"[admin] {key}: {len(unsupported)} feature(s) Forgejo does not know were dropped (accepted)")
        kept = ",".join(f for f in features if f in FORGEJO_USER_FEATURES)
        if kept or o.read("admin", key) is not None:
            o.set("admin", key, kept)


SETTING_MAP = {
    ("security", "ALLOWED_HOST_LIST"): _move_allowed_host_list,
    ("security", "TWO_FACTOR_AUTH"): _two_factor,
    ("service", "ENABLE_PASSWORD_SIGNIN_FORM"): _password_signin,
    ("service", "REQUIRE_SIGNIN_VIEW"): _require_signin_view,
    ("security", "X_FRAME_OPTIONS"): _move_x_frame_options,
    ("repository.signing", "SIGNING_FORMAT"): _signing_format,
    ("admin", "USER_DISABLED_FEATURES"): _user_features,
    ("admin", "EXTERNAL_USER_DISABLE_FEATURES"): _user_features,
}


def _is_default(section: str, key: str, value: str, defaults: dict[tuple[str, str], str]) -> bool:
    if (section, key) in defaults:
        return value.strip().lower() == defaults[(section, key)].strip().lower()
    return value.strip() == ""


def _repository_root(o: _Out) -> None:
    # Gitea's default repository root is APP_DATA_PATH/gitea-repositories, Forgejo's is
    # APP_DATA_PATH/forgejo-repositories (modules/setting/repository.go): write Gitea's explicitly.
    if not o.read("repository", "ROOT"):
        app_data = o.read("server", "APP_DATA_PATH") or "data"
        o.set("repository", "ROOT", posixpath.normpath(posixpath.join(app_data, "gitea-repositories")))


def _default_actions_url(o: _Out) -> None:
    # Gitea's effective [actions] DEFAULT_ACTIONS_URL (modules/setting/actions.go loadActionsFrom): absent or
    # empty is "github", an http(s) URL falls back to "github", anything but "github"/"self" stops Gitea.
    url = o.read("actions", "DEFAULT_ACTIONS_URL") or "github"
    if url not in ("github", "self"):
        if not url.split(",")[0].startswith(("https://", "http://")):
            raise ConfigError("[actions] DEFAULT_ACTIONS_URL: Gitea does not accept this value; fix app.ini first")
        url = "github"
    if o.d.setdefault("actions", {}).get("DEFAULT_ACTIONS_URL") != url:
        o.new.add(("actions", "DEFAULT_ACTIONS_URL"))
    o.d["actions"]["DEFAULT_ACTIONS_URL"] = url


def _database(o: _Out, db: dict[str, str], known: set[tuple[str, str]]) -> None:
    """Replace [database]: the connection comes from the command line; Gitea keys Forgejo reads and that do not
    describe the old server (pool sizes, SQL logging, ...) are carried over, the rest is reported."""
    src_db = o.src.get("database", {})
    carried = {k: v for k, v in src_db.items()
               if k not in DATABASE_CONNECTION_KEYS and ("database", k) in known and k not in db}
    o.d["database"] = {"DB_TYPE": "postgres", **carried}
    for k, v in db.items():
        o.set("database", k, v)
    o.new.add(("database", "DB_TYPE"))
    for k in src_db:
        if k in carried or k in db:
            continue
        if k in DATABASE_CONNECTION_KEYS:
            o.report(f"[database] {k}: not carried over, it describes the old database server; "
                     "set it by hand in the Forgejo app.ini if the new server needs it")
        else:
            o.report(f"[database] {k}: not read by Forgejo 16.0.5")


def convert_config(gitea_ini: str, db: dict[str, str], known_keys: set[tuple[str, str]],
                   work_path: str | None = None, accepted: frozenset[tuple[str, str]] = frozenset(),
                   gitea_defaults: dict[tuple[str, str], str] | None = None) -> tuple[str, list[str]]:
    """Forgejo app.ini text and report lines. `accepted` lists (section, key) pairs that the administrator
    confirmed may be dropped; `gitea_defaults` decides which dropped keys sit at their default."""
    o = _Out(ini.parse(gitea_ini))
    src = o.src
    defaults = gitea_defaults if gitea_defaults is not None else {}

    _database(o, db, known_keys)
    _default_actions_url(o)
    _repository_root(o)
    for (section, key), value in PINNED_DEFAULTS.items():
        if not o.read(section, key):
            o.set(section, key, value)

    # Relative paths (data, log, ...) resolve against the work path; Gitea took it from WORK_PATH, GITEA_WORK_DIR or
    # the place of its binary, Forgejo from WORK_PATH, FORGEJO_WORK_DIR or the place of its own binary.
    if not o.read("", "WORK_PATH"):
        if work_path:
            o.set("", "WORK_PATH", work_path)
        else:
            o.report("top level WORK_PATH: not set in the Gitea app.ini; relative paths (data, log) resolve against "
                     "the work directory of the Forgejo process, which must be the Gitea one (g2f config --work-path)")

    o.accepted = accepted
    done = set()
    for (section, key), handler in SETTING_MAP.items():
        value = o.read(section, key)
        if value is not None and handler not in done:
            done.add(handler)
            handler(o, value)

    _check_expansion(src, o.d, o.new)

    blocked = []
    gitea_keys = load_gitea_keys()
    for section, kv in o.d.items():
        for key in kv:
            if (section, key) in o.new or is_known(section, key, known_keys):
                continue
            reason = REPORT_ONLY.get((section, key))
            if section == "qos":
                reason = "the request limiter of Gitea does not exist in Forgejo"
            if (section, key) in gitea_keys or reason:
                line = f"{_where(section, key)}: not read by Forgejo 16.0.5" + (f" ({reason})" if reason else "")
            else:
                line = f"{_where(section, key)}: not a Gitea 1.27.3 setting; check whether Forgejo reads it"
            if (_under(section, ACCESS_SECTIONS) or section.startswith("auth")) and reason is None:
                value = o.read(section, key) or ""
                if (section, key) in accepted:
                    line += " (accepted)"
                elif not _is_default(section, key, value, defaults):
                    blocked.append(_where(section, key))
            o.report(line)
    if blocked:
        raise ConfigError(
            "These settings are in an access-related section, are not at their Gitea default, and are not read by both "
            "Gitea and Forgejo, so they could change who may do what: " + ", ".join(blocked) +
            ". Replace them by hand, or confirm one by one with --accept SECTION:KEY and run g2f config again")
    return ini.dump(o.d), o.lines


def write_config(app_ini: Path, db: dict[str, str], out: Path, work_path: str | None = None,
                 accepted: frozenset[tuple[str, str]] = frozenset()) -> list[str]:
    try:
        text, lines = convert_config(Path(app_ini).read_text(encoding="utf-8-sig"), db, load_known_keys(),
                                     work_path, accepted, load_gitea_defaults())
    except ValueError as e:      # ini.parse and ini.dump name a line number at most, never a value
        raise ConfigError(str(e)) from None
    tmp = out.with_name(out.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, out)
    return lines
