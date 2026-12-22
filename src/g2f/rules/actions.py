"""Actions: fold Gitea run attempts into Forgejo task attempts."""
from collections import defaultdict
from dataclasses import dataclass, field

from g2f.rules.base import Rule, register


@dataclass
class FoldPlan:
    job_keep: dict[int, int] = field(default_factory=dict)
    task_job: dict[int, int] = field(default_factory=dict)
    task_attempt: dict[int, int] = field(default_factory=dict)
    job_current_task: dict[int, int] = field(default_factory=dict)
    job_attempt: dict[int, int] = field(default_factory=dict)
    job_index: dict[int, int] = field(default_factory=dict)
    old_job_attempt: dict[int, int] = field(default_factory=dict)
    folded: dict[int, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def plan_fold(runs: list[dict], jobs: list[dict], tasks: list[dict]) -> FoldPlan:
    p = FoldPlan()
    latest = {r["id"]: r.get("latest_attempt_id") or 0 for r in runs}
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for j in jobs:
        att, ajid = j.get("run_attempt_id") or 0, j.get("attempt_job_id") or 0
        key = (j["run_id"], "a", ajid) if att and ajid else (j["run_id"], "j", j["id"])
        groups[key].append(j)
    tasks_by_job: dict[int, list[dict]] = defaultdict(list)
    for t in tasks:
        tasks_by_job[t["job_id"]].append(t)
    kept_by_run: dict[int, list[int]] = defaultdict(list)
    for (run_id, _, _), members in groups.items():
        want = latest.get(run_id, 0)
        cands = [j for j in members if (j.get("run_attempt_id") or 0) == want] if want else []
        if len(cands) != 1:
            if want and len(members) > 1:
                p.warnings.append(f"run {run_id}: logical job without a unique latest-attempt row; kept the newest")
            cands = [max(members, key=lambda j: j["id"])]
        kept = cands[0]
        kid = kept["id"]
        kept_by_run[run_id].append(kid)
        for j in members:
            p.job_keep[j["id"]] = kid
        if len(members) > 1:
            p.folded[run_id] = p.folded.get(run_id, 0) + len(members) - 1
        all_tasks = sorted({t["id"] for j in members for t in tasks_by_job[j["id"]]})
        for n, tid in enumerate(all_tasks, start=1):
            p.task_job[tid] = kid
            p.task_attempt[tid] = n
        current = kept.get("task_id") or kept.get("source_task_id") or 0
        if current and current not in p.task_attempt:
            p.warnings.append(f"job {kid}: current task {current} not found; job shows no attempt")
            current = 0
        p.job_current_task[kid] = current
        # A rerun job no runner took (skipped, cancelled) has no current task but older ones: give it the
        # next number so Forgejo's next attempt does not repeat one.
        p.job_attempt[kid] = p.task_attempt[current] if current else (len(all_tasks) + 1 if all_tasks else 0)
        for j in members:
            if j["id"] != kid:
                own = j.get("task_id") or j.get("source_task_id") or 0
                if own in p.task_attempt:
                    p.old_job_attempt[j["id"]] = p.task_attempt[own]
    for run_id, kids in kept_by_run.items():
        for i, kid in enumerate(sorted(kids)):          # Forgejo orders a run's jobs by id
            p.job_index[kid] = i
    return p


def choose_artifacts(rows: list[dict]) -> set[int]:
    """Per (run, name) keep the rows of the newest attempt that uploaded the name, one row per path."""
    newest: dict[tuple, int] = {}
    for r in rows:
        k = (r["run_id"], r["artifact_name"])
        newest[k] = max(newest.get(k, 0), r.get("run_attempt_id") or 0)
    best: dict[tuple, int] = {}
    for r in rows:
        if (r.get("run_attempt_id") or 0) == newest[(r["run_id"], r["artifact_name"])]:
            k = (r["run_id"], r["artifact_name"], r["artifact_path"])
            best[k] = max(best.get(k, 0), r["id"])
    return set(best.values())


def _run(row, ctx):
    row["workflow_directory"] = ctx.workflow_dirs[("run", row["id"])]    # load_ctx fills every run (and reports fallbacks)
    wcs = row.get("workflow_commit_sha")
    row["workflow_source_commit"] = wcs if wcs and wcs != row.get("commit_sha") else None
    return row


def _job(row, ctx):
    kid = ctx.fold.job_keep[row["id"]]
    if kid != row["id"]:
        if not (row.get("task_id") or row.get("source_task_id")):
            ctx.report.drop_row("action_run_job", row["id"],
                                "attempt that never ran; its status is not shown in Forgejo")
            return None
        ctx.report.skip_row("action_run_job", row["id"], "job row of an older attempt; folded into the task "
                                                         "attempts of the newest row of the job, all logs are kept")
        return None
    row["task_id"] = ctx.fold.job_current_task[kid]
    row["attempt"] = ctx.fold.job_attempt[kid]
    row["handle"] = None                                  # unique index; Forgejo v15c leaves it NULL
    return row


def _task(row, ctx):
    if row["id"] not in ctx.fold.task_job:
        ctx.report.drop_row("action_task", row["id"], "task of a job that does not exist")
        return None
    row["job_id"] = ctx.fold.task_job[row["id"]]
    row["attempt"] = ctx.fold.task_attempt[row["id"]]
    return row


def _artifact(row, ctx):
    if row["id"] not in ctx.artifact_keep:
        ctx.report.drop_row("action_artifact", row["id"], "artifact of an older attempt than the newest one with this name")
        return None
    return row


def _schedule(row, ctx):
    row["workflow_directory"] = ctx.workflow_dirs[("schedule", row["id"])]
    return row


def _fold_note(ctx):
    for run_id, n in sorted(ctx.fold.folded.items() if ctx.fold else []):
        ctx.report.note("Actions", f"run {run_id}: {n} job rows of older attempts folded into task attempts; all logs are kept")
    for w in (ctx.fold.warnings if ctx.fold else []):
        ctx.report.note("Actions", w)


CONC = "Forgejo has no Gitea concurrency settings on jobs"
register(Rule("action_run", consume=frozenset({"workflow_commit_sha", "latest_attempt_id"}),
              ignore=frozenset({"is_scoped_run", "workflow_repo_id"}),           # preflight guarantees unused
              drop={"raw_concurrency": "Forgejo does not read Gitea's run concurrency expression"},
              transform=_run))
register(Rule("action_run_job",
              consume=frozenset({"run_attempt_id", "attempt_job_id", "source_task_id"}),
              ignore=frozenset({"is_reusable_caller", "parent_job_id", "call_uses", "call_secrets", "call_payload",
                                "reusable_workflow_content", "is_expanded", "workflow_source_repo_id",
                                "workflow_source_commit_sha"}),                    # preflight guarantees unused
              drop={"token_permissions": "Forgejo does not restrict job token permissions",
                    "continue_on_error": "Forgejo does not store continue-on-error per job",
                    "concurrency_group": CONC, "concurrency_cancel": CONC, "raw_concurrency": CONC,
                    "is_concurrency_evaluated": CONC},
              transform=_job, after=_fold_note))
register(Rule("action_task", transform=_task))
register(Rule("action_artifact", drop={"run_attempt_id": "Forgejo artifacts have no run attempt"}, transform=_artifact))
register(Rule("action_schedule", drop={"specs": "duplicate of action_schedule_spec"}, transform=_schedule))
register(Rule("action_run_attempt", target=None, reason="folded into task attempts"))
register(Rule("action_run_attempt_job_id_index", target=None, reason="Gitea-internal index of run attempts"))
register(Rule("action_run_job_summary", target=None, reason="Forgejo has no job summaries"))
register(Rule("action_scoped_workflow_source", target=None, reason="Forgejo has no scoped workflows"))
