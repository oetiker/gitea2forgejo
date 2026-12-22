"""g2f convert."""
import os
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.string import TextLoader

from g2f import ini
from g2f.context import load_ctx
from g2f.db import column, scalar
from g2f.enums import check_enums
from g2f.fkorder import FKFilter, insert_order
from g2f.preflight import VERSION_TABLES, preflight
from g2f.report import Report
import g2f.rules  # noqa: F401  (importing the package registers every rule)
from g2f.rules.base import EXTRA_ROWS, RULES, convert_row, rule_for, undeclared
from g2f.rules.repo import gitea_pull_defaults, ini_bool
from g2f.rules.secrets import load_secret_key
from g2f.schema import load_schema

GITEA_WORKFLOW_DIRS = ".gitea/workflows,.github/workflows"     # Gitea modules/setting/actions.go default
REPORT, REPORT_TMP, DUMP = "report.md", "report.md.tmp", "forgejo.pgdump"
OUTPUTS = (REPORT, DUMP)
# Data exceptions (class 22) quote the offending value in the primary message; these fixed texts replace it.
SQLSTATE_TEXT = {"22001": "a value is too long for its column", "22003": "a number is out of range for its column",
                 "22007": "a date or time has an invalid format", "22008": "a date or time is out of range",
                 "22021": "a text value has an invalid byte sequence",
                 "22P02": "a value has invalid syntax for its column type"}


class ConvertError(Exception):
    pass


def gitea_workflow_dirs(gitea_ini: dict[str, dict[str, str]]) -> list[str]:
    """[actions] WORKFLOW_DIRS as Gitea reads it (modules/setting/actions.go normalizeWorkflowDirs)."""
    raw = gitea_ini.get("actions", {}).get("WORKFLOW_DIRS") or GITEA_WORKFLOW_DIRS   # go-ini keeps the default for ""
    dirs = [d.strip().replace("\\", "/").rstrip("/") for d in raw.split(",")]
    dirs = [d for d in dirs if d]
    if not dirs:
        raise ConvertError("Gitea app.ini: [actions] WORKFLOW_DIRS must contain at least one entry")
    return dirs


def _copy(fconn, table: str, rows: list[dict]) -> None:
    by_cols: dict[tuple, list[dict]] = {}
    for r in rows:
        by_cols.setdefault(tuple(sorted(r)), []).append(r)
    for cols, group in by_cols.items():
        stmt = sql.SQL("COPY {} ({}) FROM STDIN").format(
            sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, cols)))
        with fconn.cursor().copy(stmt) as cp:
            for r in group:
                cp.write_row([r[c] for c in cols])


def reset_sequences(fconn) -> None:
    rows = fconn.execute("""SELECT table_name AS t, pg_get_serial_sequence(quote_ident(table_name), 'id') AS s
                            FROM information_schema.columns
                            WHERE table_schema = 'public' AND column_name = 'id'""").fetchall()
    for r in rows:
        if r["s"]:
            fconn.execute(sql.SQL("SELECT setval({s}, COALESCE((SELECT max(id) FROM {t}), 0) + 1, false)").format(
                s=sql.Literal(r["s"]), t=sql.Identifier(r["t"])))


def post_checks(fconn, report: Report, tables: dict[str, list[str]]) -> list[str]:
    """Consistency checks on the converted, not yet committed data.

    tables maps every Forgejo table that convert filled to its Gitea source tables."""
    errors = []
    if ids := column(fconn, """SELECT j.id FROM action_run_job j
                               WHERE COALESCE(j.task_id, 0) <> 0
                                 AND NOT EXISTS (SELECT 1 FROM action_task t WHERE t.id = j.task_id)
                               ORDER BY j.id"""):
        errors.append(f"action_run_job rows {ids[:20]} refer to a missing action_task")
    if ids := column(fconn, """SELECT t.id FROM action_task t
                               WHERE NOT EXISTS (SELECT 1 FROM action_run_job j WHERE j.id = t.job_id)
                               ORDER BY t.id"""):
        errors.append(f"action_task rows {ids[:20]} refer to a missing action_run_job")
    for target, sources in sorted(tables.items()):
        expected = sum(report.counts[s][1] for s in sources) + report.counts.get(f"{target} (new)", (0, 0, 0))[1]
        n = scalar(fconn, sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(target)))
        if n != expected:
            errors.append(f"{target}: {n} rows in Forgejo, but {expected} rows were copied")
        for s in sources:
            source, copied, _ = report.counts[s]
            if source - copied != (reported := report.reported_rows(s)):
                errors.append(f"{s}: {source - copied} rows were not copied, but the report accounts for {reported}")
    return errors


def move_stale_outputs(out_dir: Path) -> None:
    """Rename the outputs of an earlier run, so that a failed run never sits next to them."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    for name in OUTPUTS:
        if (old := out_dir / name).exists():
            old.rename(out_dir / f"{name}.stale-{stamp}")


def db_error(e: psycopg.Error, stage: str) -> ConvertError:
    """A ConvertError from the diagnostic fields only: PostgreSQL's DETAIL, CONTEXT and some primary
    messages quote row values ("Failing row contains", "Key (...)=(...)", COPY line echoes)."""
    d = e.diag
    if d.sqlstate is None:                       # client-side error (connection), no row data
        text = str(e).splitlines()[0] if str(e) else type(e).__name__
    elif d.sqlstate[:2] in ("23", "42"):         # constraint and schema errors: the primary message names objects only
        text = d.message_primary or ""
    else:
        text = SQLSTATE_TEXT.get(d.sqlstate, "PostgreSQL error")
    names = [f"{k} {v}" for k, v in (("table", d.table_name), ("constraint", d.constraint_name),
                                      ("column", d.column_name)) if v]
    return ConvertError(f"{stage}: SQLSTATE {d.sqlstate or '-'} {text}" + (f" ({', '.join(names)})" if names else ""))


def convert(gdsn: str, fdsn: str, app_ini: Path, repo_root: Path, out_dir: Path,
            secret_key_file: Path | None = None) -> Report:
    out_dir = Path(out_dir)
    move_stale_outputs(out_dir)
    stage = {"name": "connecting"}
    try:
        return _convert(gdsn, fdsn, app_ini, repo_root, out_dir, stage, secret_key_file)
    except psycopg.Error as e:
        raise db_error(e, stage["name"]) from None


def _convert(gdsn: str, fdsn: str, app_ini: Path, repo_root: Path, out_dir: Path, stage: dict,
             secret_key_file: Path | None) -> Report:
    report = Report()
    secret_key, warnings = load_secret_key(app_ini, secret_key_file)
    for w in warnings:
        report.note("Warnings", w)
    gitea_ini = ini.parse(Path(app_ini).read_text(encoding="utf-8-sig"))
    wf_dirs = gitea_workflow_dirs(gitea_ini)
    with psycopg.connect(gdsn, row_factory=dict_row) as g, psycopg.connect(fdsn, row_factory=dict_row) as f:
        # Databases created by older Gitea versions have json columns where Gitea 1.27.3 creates TEXT;
        # the rules expect the JSON text either way.
        for t in ("json", "jsonb"):
            g.adapters.register_loader(t, TextLoader)
        stage["name"] = "preflight"
        gs, fs = load_schema(g), load_schema(f)
        if errors := preflight(g, f, gs, fs):
            raise ConvertError("preflight failed:\n  " + "\n  ".join(errors))
        if errors := check_enums(g):
            raise ConvertError("enum check failed:\n  " + "\n  ".join(errors))
        stage["name"] = "loading lookups from Gitea"
        try:
            ctx = load_ctx(g, secret_key, report, repo_root, wf_dirs)
        except RuntimeError as e:          # git cannot use a repository directory; the message names the path
            raise ConvertError(f"workflow file lookup failed: {e}") from e
        ctx.scratch["pull_defaults"] = gitea_pull_defaults(gitea_ini)   # [repository.pull-request] of Gitea
        # ini_bool is more lenient than go-ini parseBool; a spelling Gitea reads as false only narrows access here.
        ctx.force_private = ini_bool(gitea_ini.get("repository", {}).get("FORCE_PRIVATE", "false"))
        fk = FKFilter(fs, report)
        sources_for: dict[str, list[str]] = {}
        for t in sorted(gs):
            if t in VERSION_TABLES:
                continue
            rule = rule_for(t)
            if t in RULES and rule.target_table is not None and rule.target_table not in fs:
                raise ConvertError(f"the rule for Gitea table {t} names Forgejo table {rule.target_table}, "
                                   "which the Forgejo schema lacks")
            if rule.target_table is None or rule.target_table not in fs:
                n = g.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(sql.Identifier(t))).fetchone()["n"]
                if n:
                    report.count(t, n, 0, n)
                    if rule.reason:
                        report.note("Tables not carried over", f"`{t}` ({n} rows): {rule.reason}")
                    if rule.report_ids:
                        for rid in column(g, sql.SQL("SELECT id FROM {} ORDER BY id").format(sql.Identifier(t))):
                            report.drop_row(t, rid, rule.reason)
                continue
            sources_for.setdefault(rule.target_table, []).append(t)
        targets = insert_order({t: fs[t] for t in fs if t not in VERSION_TABLES})
        tmp = out_dir / REPORT_TMP
        try:
            for target in targets:
                fcols = set(fs[target].columns)
                for src in sources_for.get(target, []):
                    stage["name"] = f"copying {src} into {target}"
                    rule = rule_for(src)
                    und = undeclared(rule, set(gs[src].columns), fcols)
                    order = sql.SQL(" ORDER BY id") if "id" in gs[src].columns else sql.SQL("")
                    src_rows = g.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(src)) + order).fetchall()
                    out, dropped = [], 0
                    for row in src_rows:
                        new = convert_row(rule, row, ctx, fcols, und)
                        if new is not None and (reason := fk.check(target, new)):
                            report.drop_row(src, row.get("id"), reason)
                            new = None
                        if new is None:
                            dropped += 1
                            continue
                        if "id" in new:
                            fk.kept(target, new["id"])
                        out.append(new)
                    _copy(f, target, out)
                    report.count(src, len(src_rows), len(out), dropped)
                    if rule.after:
                        rule.after(ctx)
            for extra in EXTRA_ROWS:
                grouped: dict[str, list[dict]] = {}
                for table, row in extra(ctx, g):
                    grouped.setdefault(table, []).append(row)
                for table, rows in grouped.items():
                    stage["name"] = f"adding new {table} rows"
                    kept = [row for row in rows if not fk.check(table, row)]     # new rows have no id to report
                    if len(kept) < len(rows):
                        report.note("New rows not added", f"`{table}`: {len(rows) - len(kept)} rows refer to "
                                                          "a user or repository that was not carried over")
                    _copy(f, table, kept)
                    report.count(f"{table} (new)", 0, len(kept), len(rows) - len(kept))
            # setval is not transactional: after a rollback the sequences stay advanced. The tables are
            # still empty, so a retry passes preflight and resets every sequence again.
            stage["name"] = "resetting sequences"
            reset_sequences(f)
            stage["name"] = "post checks"
            if errors := post_checks(f, report, {t: sources_for.get(t, []) for t in targets}):
                raise ConvertError("consistency checks failed:\n  " + "\n  ".join(errors))
            stage["name"] = "writing the report"
            with open(tmp, "w") as fh:
                fh.write(report.to_markdown())
                fh.flush()
                os.fsync(fh.fileno())
            stage["name"] = "commit"
            f.commit()
        except Exception:
            f.rollback()
            raise
    os.replace(tmp, out_dir / REPORT)
    return report
