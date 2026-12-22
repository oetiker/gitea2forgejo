"""Preflight checks."""
from psycopg import sql

from g2f.db import column, scalar
import g2f.rules  # noqa: F401  (registers rules)
from g2f.rules.base import RULES, rule_for, undeclared

EXPECTED = {"gitea_version": 343, "forgejo_version": 305, "forgejo_forgejo_version": 44, "forgejo_migrations": 39,
            "forgejo_sem_ver": "16.0.5+gitea-1.22.0"}
VERSION_TABLES = {"version", "forgejo_version", "forgejo_migration", "forgejo_sem_ver"}
UNFINISHED = (5, 6, 7, 8)  # waiting, running, blocked, cancelling (Gitea only)


def _count(conn, table: str, where: str = "TRUE") -> int:
    return scalar(conn, sql.SQL("SELECT count(*) FROM {} WHERE " + where).format(sql.Identifier(table)))


def _ids(conn, table: str, where: str) -> list[int]:
    return column(conn, sql.SQL("SELECT id FROM {} WHERE " + where + " ORDER BY id").format(sql.Identifier(table)))


def _null_narrowed(gtable, ftable) -> bool:
    """A column that is nullable in Gitea and NOT NULL in Forgejo: NULLs would fail on insert."""
    return any(c in ftable.columns and col.nullable and not ftable.columns[c].nullable
               for c, col in gtable.columns.items())


def preflight(gconn, fconn, gschema, fschema) -> list[str]:
    errors = []
    if (v := scalar(gconn, "SELECT version FROM version WHERE id = 1")) != EXPECTED["gitea_version"]:
        errors.append(f"Gitea database version is {v}, expected {EXPECTED['gitea_version']} (Gitea 1.27.3)")
    if (v := scalar(fconn, "SELECT version FROM version WHERE id = 1")) != EXPECTED["forgejo_version"]:
        errors.append(f"Forgejo version table is {v}, expected {EXPECTED['forgejo_version']}")
    if (v := scalar(fconn, "SELECT version FROM forgejo_version WHERE id = 1")) != EXPECTED["forgejo_forgejo_version"]:
        errors.append(f"forgejo_version is {v}, expected {EXPECTED['forgejo_forgejo_version']}")
    if (v := _count(fconn, "forgejo_migration")) != EXPECTED["forgejo_migrations"]:
        errors.append(f"forgejo_migration has {v} rows, expected {EXPECTED['forgejo_migrations']}")
    if (v := scalar(fconn, "SELECT version FROM forgejo_sem_ver")) != EXPECTED["forgejo_sem_ver"]:
        errors.append(f"forgejo_sem_ver is {v!r}, expected {EXPECTED['forgejo_sem_ver']!r}")
    for t in sorted(set(fschema) - VERSION_TABLES):
        if _count(fconn, t):
            errors.append(f"Forgejo database is not empty: table {t} has rows")
            break
    for t in ("action_run", "action_run_job", "action_task"):
        if n := _count(gconn, t, "status IN (5, 6, 7, 8)"):
            errors.append(f"{t}: {n} rows with status waiting, running, blocked or cancelling; stop Gitea after all jobs finished")
    if n := _count(gconn, "action_run", "COALESCE(is_scoped_run, false) OR COALESCE(workflow_repo_id, 0) NOT IN (0, repo_id)"):
        errors.append(f"action_run: {n} runs use a workflow from another repository; no rule for these")
    if n := _count(gconn, "action_run_job", "COALESCE(is_reusable_caller, false) OR COALESCE(parent_job_id, 0) <> 0"):
        errors.append(f"action_run_job: {n} jobs of reusable workflows; no rule for these")
    # Data that needs a migration step g2f does not have; the schema diff does not see it.
    if ids := _ids(gconn, "comment", "length(tree_path) > 255"):             # Gitea v322: VARCHAR(4000), Forgejo 255
        errors.append(f"comment: tree_path longer than 255 characters (Forgejo's limit) in comments {ids[:50]}")
    if n := _count(gconn, "task"):                                            # Forgejo v14a_migrate_task_secrets
        errors.append(f"task: {n} repository migration tasks; their payloads use Gitea's encryption; no rule for these")
    if ids := _ids(gconn, "package", "type = 'maven' AND strpos(name, ':') = 0"):   # Forgejo legacy v32
        errors.append(f"package: Maven packages {ids[:50]} have a legacy group-artifact name, "
                      "which Forgejo does not find; no rule for these")
    if ids := _ids(gconn, "project_issue", "issue_id IS NULL OR project_id IS NULL OR project_board_id IS NULL"):
        errors.append(f"project_issue: rows {ids[:50]} have a NULL issue, project or column id (NOT NULL in Forgejo v15c)")
    for t in sorted(gschema):
        rule = rule_for(t)
        if rule.target_table is None or t in VERSION_TABLES:
            continue
        differs = (t not in fschema or undeclared(rule, set(gschema[t].columns), set(fschema[t].columns))
                   or _null_narrowed(gschema[t], fschema[t]))
        if differs and t not in RULES and _count(gconn, t):
            errors.append(f"Gitea table {t} differs from Forgejo, has rows and has no rule")
    return errors
