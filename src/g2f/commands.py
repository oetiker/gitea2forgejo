"""Handlers of the subcommands."""
HANDLERS = {}


def run(args) -> int:
    """Run one subcommand. An error the administrator can act on is one message, not a traceback."""
    import subprocess
    import sys
    from g2f.prepare import ForgejoMigrateError
    from g2f.scratchpg import ScratchPGError
    from g2f.workdir import WorkDirError
    try:
        return HANDLERS[args.cmd](args)
    except (WorkDirError, ScratchPGError, ForgejoMigrateError, OSError) as e:
        print(f"g2f {args.cmd} failed: {e}", file=sys.stderr)
    except subprocess.CalledProcessError as e:
        print(f"g2f {args.cmd} failed: {_program(e.cmd)} ended with exit code {e.returncode}", file=sys.stderr)
        for line in _safe_stderr(e.stderr):
            print(f"  {line}", file=sys.stderr)
    return 1


def _program(cmd: list[str]) -> str:
    tools = [a for a in cmd if a in ("pg_restore", "pg_dump", "psql", "createdb")]
    return tools[0] if tools else " ".join(cmd[:2])


def _safe_stderr(stderr: bytes | None) -> list[str]:
    """First lines of a failed program without PostgreSQL's DETAIL and CONTEXT, which quote row values."""
    lines = (stderr or b"").decode(errors="replace").splitlines()
    return [ln for ln in lines if not ln.lstrip().startswith(("DETAIL:", "CONTEXT:"))][:5]


def _work_dir(args):
    from g2f.workdir import WorkDir
    return WorkDir(args.work) if args.work else WorkDir.default()


def _prepare(args) -> int:
    import sys
    from g2f.prepare import FORGEJO_IMAGE, prepare
    work = _work_dir(args)
    try:
        pg = prepare(args.dump, work, image=args.forgejo_image or FORGEJO_IMAGE)
    except ValueError as e:      # not a custom-format dump; the message names the file only
        print(f"g2f prepare failed: {e}", file=sys.stderr)
        return 1
    if args.diff:
        import psycopg
        from g2f.schema import diff, format_diff, load_schema
        with psycopg.connect(pg.dsn("gitea")) as g, psycopg.connect(pg.dsn("forgejo")) as f:
            print(format_diff(diff(load_schema(g), load_schema(f))))
    return 0


HANDLERS["prepare"] = _prepare


def _convert(args) -> int:
    import os
    import sys
    from g2f.convert import DUMP, ConvertError, convert
    from g2f.crypto import DecryptError
    from g2f.prepare import pg_from_state
    from g2f.rules.base import StrictError
    from g2f.rules.secrets import SecretKeyError
    work = _work_dir(args)
    pg = pg_from_state(work)
    try:
        convert(pg.dsn("gitea"), pg.dsn("forgejo"), args.app_ini, args.repo_root, work.path,
                args.secret_key_file)
    except (ConvertError, DecryptError, SecretKeyError, StrictError, OSError) as e:      # messages hold names, ids and counts only
        print(f"g2f convert failed, nothing was committed to the Forgejo database: {e}", file=sys.stderr)
        return 1
    tmp = work.path / f"{DUMP}.tmp"
    pg.pg_dump("forgejo", tmp)
    os.replace(tmp, work.path / DUMP)
    print(f"wrote {work.path / 'report.md'} and {work.path / DUMP}")
    return 0


HANDLERS["convert"] = _convert


def _config(args) -> int:
    import sys
    from g2f.config import ConfigError, write_config
    out = args.out
    if out is None:
        out = _work_dir(args).path / "forgejo-app.ini"
    try:
        db = {"HOST": args.db_host, "NAME": args.db_name, "USER": args.db_user,
              "PASSWD": args.db_passwd_file.read_text().rstrip("\r\n")}
        if any(":" not in a for a in args.accept):
            raise ConfigError("--accept takes SECTION:KEY")
        accepted = frozenset(tuple(a.rsplit(":", 1)) for a in args.accept)
        lines = write_config(args.app_ini, db, out, args.work_path, accepted)
    except (ConfigError, ValueError, OSError) as e:      # messages hold section, key and path names only
        print(f"g2f config failed, no Forgejo app.ini was written: {e}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    print(f"wrote {out}")
    return 0


HANDLERS["config"] = _config


def _files(args) -> int:
    import sys
    import psycopg
    from psycopg.rows import dict_row
    from g2f.files import FilesError, artifact_paths, copy_work_dir, list_custom, missing_files
    from g2f.prepare import pg_from_state
    work = _work_dir(args)
    try:
        with psycopg.connect(pg_from_state(work).dsn("forgejo"), row_factory=dict_row) as fconn:
            res = copy_work_dir(args.gitea_work, args.forgejo_work, args.custom, artifact_paths(fconn))
            missing = missing_files(fconn, args.forgejo_work / "data")
    except (FilesError, OSError) as e:      # messages hold directory names only
        print(f"g2f files failed: {e}", file=sys.stderr)
        return 1
    except psycopg.Error as e:
        print(f"g2f files failed: cannot read the scratch Forgejo database ({type(e).__name__}); "
              "is the prepare container running? Directories copied before the failure, if any, "
              f"are under {args.forgejo_work}", file=sys.stderr)
        return 1
    print("copied: " + ", ".join(res.copied))
    for d in res.not_present:
        print(f"not present: {d}")
    for d in res.skipped:
        print(f"skipped: {d}")
    for d in res.not_copied:
        print(f"not copied: {d}")
    print(f"left out: {len(res.left_out)}")
    for rel in res.left_out:
        print(f"  {rel}")
    print(f"referenced files missing from the copy: {len(missing)}")
    for line in missing:
        print(f"  {line}")
    custom = list_custom(args.gitea_work, args.custom)
    print(f"custom files: {len(custom)}")
    for rel in custom:
        print(f"  {rel}")
    if custom:
        print("Gitea templates may not render in Forgejo; check these by hand.")
    if "custom/conf/app.ini" in res.left_out:
        print("custom/conf/app.ini was not copied; g2f config writes the Forgejo app.ini.")
    return 0


HANDLERS["files"] = _files


def _verify(args) -> int:
    import subprocess
    import sys
    from urllib.parse import urlsplit
    import httpx
    import psycopg
    from g2f.prepare import pg_from_state
    from g2f.verify import VerifyError, compare_instances, crosscheck_bytea, status_links
    for url in (args.gitea_url, args.forgejo_url):
        if urlsplit(url).hostname not in ("127.0.0.1", "localhost"):
            print("g2f verify failed: both instances must run locally (host 127.0.0.1 or localhost); "
                  f"refusing host {urlsplit(url).hostname}", file=sys.stderr)
            return 1
    tokens = []
    for f in (args.gitea_token_file, args.forgejo_token_file):
        try:
            tokens.append(f.read_text().strip())
        except OSError as e:
            print(f"g2f verify failed: cannot read token file {f} ({type(e).__name__})", file=sys.stderr)
            return 1
        if not tokens[-1]:
            print(f"g2f verify failed: token file {f} is empty", file=sys.stderr)
            return 1
    work = _work_dir(args)
    gitea, forgejo = (httpx.Client(base_url=u, headers={"Authorization": f"token {t}"}, timeout=60)
                      for u, t in ((args.gitea_url, tokens[0]), (args.forgejo_url, tokens[1])))
    diffs, notes = [], []
    try:
        diffs += compare_instances(gitea, forgejo, notes)
        diffs += status_links(args.forgejo_dsn or pg_from_state(work).dsn("forgejo"), forgejo, args.root_url, notes)
        if args.xorm_sql:
            diffs += crosscheck_bytea(pg_from_state(work), args.xorm_sql)
    except httpx.HTTPStatusError as e:     # names the path and code, never the query string or a token
        print(f"g2f verify failed: HTTP {e.response.status_code} for {e.request.url.path}", file=sys.stderr)
        return 1
    except VerifyError as e:                  # names a path and counts only
        print(f"g2f verify failed: {e}", file=sys.stderr)
        return 1
    except httpx.HTTPError as e:
        print(f"g2f verify failed: {type(e).__name__} talking to {e.request.url.host}:{e.request.url.port}; "
              "are both instances running?", file=sys.stderr)
        return 1
    except psycopg.Error as e:
        print(f"g2f verify failed: cannot read the Forgejo database ({type(e).__name__}); "
              "is the prepare container running, or is --forgejo-dsn right?", file=sys.stderr)
        return 1
    except (OSError, subprocess.CalledProcessError) as e:       # no prepare state, or podman failed
        print(f"g2f verify failed: {type(e).__name__}; is the prepare container running?", file=sys.stderr)
        return 1
    finally:
        gitea.close()
        forgejo.close()
    for line in diffs:
        print(line)
    for line in notes:
        print(line)
    print(f"differences: {len(diffs)}")
    return 1 if diffs else 0


HANDLERS["verify"] = _verify
