"""Command line entry point."""
import argparse
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="g2f", description="Convert a Gitea 1.27.3 backup for Forgejo 16.0.5")
    p.add_argument("--work", type=Path, help="work directory, mode 0700, outside any git repository (default: $G2F_WORK)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("prepare", help="restore the Gitea dump and create the Forgejo schema")
    s.add_argument("dump", type=Path)
    s.add_argument("--diff", action="store_true", help="print the schema difference")
    s.add_argument("--forgejo-image", metavar="IMAGE",
                   help="container image of Forgejo 16.0.5 (default: code.forgejo.org/forgejo/forgejo:16.0.5)")

    s = sub.add_parser("convert", help="copy the data into the Forgejo schema")
    s.add_argument("--app-ini", type=Path, required=True)
    s.add_argument("--repo-root", type=Path, required=True, help="copy of data/gitea-repositories")
    s.add_argument("--secret-key-file", type=Path, help="copy of Gitea's secret key file; replaces SECRET_KEY and "
                                                         "SECRET_KEY_URI of app.ini (needed when app.ini uses SECRET_KEY_URI)")

    s = sub.add_parser("config", help="write the Forgejo app.ini")
    s.add_argument("app_ini", type=Path)
    for opt in ("--db-host", "--db-name", "--db-user"):
        s.add_argument(opt, required=True)
    s.add_argument("--db-passwd-file", type=Path, required=True, help="file that holds the database password")
    s.add_argument("--out", type=Path)
    s.add_argument("--work-path", help="absolute work directory of the Gitea process, written as WORK_PATH when "
                                       "app.ini has none")
    s.add_argument("--accept", action="append", default=[], metavar="SECTION:KEY",
                   help="confirm that this Gitea setting, which Forgejo does not read, may be dropped (repeatable)")

    s = sub.add_parser("files", help="copy and check the work directory")
    s.add_argument("gitea_work", type=Path)
    s.add_argument("forgejo_work", type=Path)
    s.add_argument("--custom", type=Path, help="Gitea custom directory (default: <gitea_work>/custom)")

    s = sub.add_parser("verify", help="compare Gitea and Forgejo")
    s.add_argument("--gitea-url", required=True)
    s.add_argument("--forgejo-url", required=True)
    s.add_argument("--gitea-token-file", type=Path, required=True, help="file with a Gitea admin token")
    s.add_argument("--forgejo-token-file", type=Path, required=True, help="file with a Forgejo admin token")
    s.add_argument("--root-url", help="Gitea's ROOT_URL; absolute run links on its host are checked too "
                                      "(default: only relative run links)")
    s.add_argument("--forgejo-dsn", help="converted Forgejo database for the commit status check "
                                         "(default: database forgejo of the prepare container)")
    s.add_argument("--xorm-sql", type=Path, help="gitea-db.sql of a matching 'gitea dump' for the bytea cross-check")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from g2f import commands  # noqa: PLC0415
    return commands.run(args)


if __name__ == "__main__":
    sys.exit(main())
