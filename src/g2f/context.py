"""Load the lookups rules need from the Gitea database."""
from pathlib import Path

from g2f.db import column, dicts, rows
from g2f.gitrepo import find_workflow_dir, repo_git_dir
from g2f.report import Report
from g2f.rules.actions import choose_artifacts, plan_fold
from g2f.rules.base import Ctx, RepoInfo, RunInfo

GITEA_ACCESS_READ, GITEA_ACCESS_ADMIN = 1, 3     # perm.AccessMode

# (repo_id, unit type) where a team that covers the repository has members, is no admin or owner team
# (Gitea and Forgejo return early for those) and has no team_unit row >= read for the unit.
# Gitea gave those members read there (repo_permission.go:478-484); Forgejo applies the everyone grant.
# Per team, while Forgejo decides per user over all their teams: this can only find more gaps, which narrows more.
TEAM_UNIT_GAPS = """
SELECT DISTINCT ru.repo_id, ru.type
FROM repo_unit ru
JOIN repository r ON r.id = ru.repo_id
JOIN team t ON t.org_id = r.owner_id
WHERE COALESCE(t.authorize, 0) < %s
  AND (t.includes_all_repositories
       OR EXISTS (SELECT 1 FROM team_repo tr WHERE tr.team_id = t.id AND tr.repo_id = r.id))
  AND EXISTS (SELECT 1 FROM team_user tu WHERE tu.team_id = t.id)
  AND NOT EXISTS (SELECT 1 FROM team_unit tn
                  WHERE tn.team_id = t.id AND tn.type = ru.type AND tn.access_mode >= %s)"""


def load_ctx(gconn, secret_key: str, report: Report, repo_root: Path, workflow_dirs: list[str]) -> Ctx:
    ctx = Ctx(secret_key=secret_key, report=report)
    for r in dicts(gconn, """SELECT r.id, r.owner_id, r.is_private, u.visibility, u.lower_name AS owner, r.lower_name AS name
                            FROM repository r JOIN "user" u ON u.id = r.owner_id"""):
        ctx.repos[r["id"]] = RepoInfo(r["owner_id"], bool(r["is_private"]), r["visibility"] or 0, r["owner"], r["name"])
    ctx.has_restricted_users = bool(dicts(gconn, 'SELECT 1 FROM "user" WHERE is_restricted LIMIT 1'))
    ctx.team_unit_gaps = set(rows(gconn, TEAM_UNIT_GAPS, GITEA_ACCESS_ADMIN, GITEA_ACCESS_READ))
    runs = dicts(gconn, 'SELECT id, repo_id, commit_sha, "index", latest_attempt_id, workflow_id, workflow_commit_sha '
                        "FROM action_run ORDER BY id")
    for r in runs:
        ctx.runs[r["id"]] = RunInfo(r["repo_id"], r["commit_sha"], r["index"])
        ctx.run_by_index[(r["repo_id"], r["index"])] = r["id"]
    jobs = dicts(gconn, "SELECT id, run_id, run_attempt_id, attempt_job_id, task_id, source_task_id FROM action_run_job")
    ctx.job_run = {j["id"]: j["run_id"] for j in jobs}
    ctx.fold = plan_fold(runs, jobs, dicts(gconn, "SELECT id, job_id FROM action_task"))
    for table in ("project_board", "project_issue"):
        part = "project_id" if table == "project_board" else "project_board_id"
        ctx.sorting[table] = {r["id"]: r["s"] for r in dicts(gconn,
            f"SELECT id, ROW_NUMBER() OVER (PARTITION BY {part} ORDER BY sorting, id) - 1 AS s FROM {table}")}
    ctx.scratch["project_issue_dups"] = set(column(gconn, """SELECT id FROM (SELECT id, ROW_NUMBER() OVER
        (PARTITION BY project_id, issue_id ORDER BY id) AS n FROM project_issue) d WHERE n > 1"""))   # v15c step 3
    ctx.artifact_keep = choose_artifacts(dicts(gconn,
        "SELECT id, run_id, run_attempt_id, artifact_name, artifact_path FROM action_artifact"))
    cache: dict[tuple, str | None] = {}

    def resolve(kind, row_id, repo_id, sha, wf):
        repo = ctx.repos.get(repo_id)
        key = (repo_id, sha, wf)
        if key not in cache:
            # Raises RuntimeError when git cannot use an existing repository directory.
            cache[key] = repo and find_workflow_dir(repo_git_dir(repo_root, repo.owner_name, repo.name), sha, wf,
                                                    workflow_dirs)
        found = cache[key]
        if not found:
            report.drop_value(f"action_{kind}", "workflow_directory", row_id,
                              f"workflow file not found in the repository; set to {workflow_dirs[0]}")
        ctx.workflow_dirs[(kind, row_id)] = found or workflow_dirs[0]

    for r in runs:
        resolve("run", r["id"], r["repo_id"], r["workflow_commit_sha"] or r["commit_sha"], r["workflow_id"])
    for r in dicts(gconn, "SELECT id, repo_id, commit_sha, workflow_id FROM action_schedule ORDER BY id"):
        resolve("schedule", r["id"], r["repo_id"], r["commit_sha"], r["workflow_id"])
    return ctx
