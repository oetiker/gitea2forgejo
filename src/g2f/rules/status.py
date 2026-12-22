"""Commit status links and context hashes."""
import hashlib
from collections import Counter
import re

from g2f.rules.base import Rule, register

ACTIONS_USER_ID = -2   # Gitea models/user/user_system.go and Forgejo: the same id
RUN_LINK = re.compile(r"^(?P<prefix>.*?/actions/runs/)(?P<run>\d+)(?:/jobs/(?P<job>\d+))?(?P<rest>(?:[?#].*)?)$")
ANY_RUN_LINK = re.compile(r"/actions/runs/\d+")


def _job_count(ctx, run_id: int) -> int:
    """Jobs of a run after folding: the jobs an index-based job link can name."""
    counts = ctx.scratch.get("run_job_count")
    if counts is None:
        counts = ctx.scratch["run_job_count"] = Counter(ctx.job_run.get(j) for j in ctx.fold.job_index)
    return counts[run_id]


def rewrite_run_link(url, repo_id, sha, ctx):
    m = RUN_LINK.match(url or "")
    if not m:
        if ANY_RUN_LINK.search(url or ""):
            return url, "run link has an unsupported shape; left unchanged"
        return url, None
    n, prefix, rest = int(m["run"]), m["prefix"], m["rest"]
    run = ctx.runs.get(n)
    in_repo = run is not None and run.repo_id == repo_id
    as_index = (repo_id, n) in ctx.run_by_index
    unchanged = (url, None if as_index else "run link matches no run; left unchanged")
    if m["job"] is not None:
        # Like Gitea's resolver: a job link is ID-based when the job belongs to run n of this repository.
        if not in_repo or ctx.job_run.get(int(m["job"])) != n:
            if as_index and int(m["job"]) >= _job_count(ctx, ctx.run_by_index[repo_id, n]):
                return url, "run link matches no job; left unchanged"     # index-based reading 404s in Gitea too
            return unchanged
    elif not (in_repo and run.commit_sha == sha):
        if in_repo and as_index:
            return url, "run link is ambiguous (run ID and run index); left unchanged"
        return unchanged
    base = f"{prefix}{run.index}"          # repository and commit match, so the link is ID-based
    if m["job"] is None:
        return base + rest, None
    j = int(m["job"])
    kept = ctx.fold.job_keep[j]
    idx = ctx.fold.job_index[kept]
    if kept == j:
        return f"{base}/jobs/{idx}{rest}", None
    att = ctx.fold.old_job_attempt.get(j)
    if att:
        return f"{base}/jobs/{idx}/attempt/{att}{rest}", None
    return base + rest, "older attempt without a task; link points to the run page"


def _link(table):
    def t(row, ctx):
        new, reason = rewrite_run_link(row.get("target_url"), row["repo_id"], row["sha"], ctx)
        if reason:
            ctx.report.drop_value(table, "target_url", row["id"], reason)
        row["target_url"] = new
        return row
    return t


def _status(row, ctx):
    row = _link("commit_status")(row, ctx)
    if row.get("creator_id") == ACTIONS_USER_ID:
        new = hashlib.sha1((row.get("context") or "").encode()).hexdigest()
        groups = ctx.scratch.setdefault("status_groups", {})
        # old hash -> lowest status id with it (rows arrive ordered by id)
        groups.setdefault((row["repo_id"], row["sha"], new), {}).setdefault(row.get("context_hash"), row["id"])
        row["context_hash"] = new
    return row


def _status_note(ctx):
    merged = [olds for olds in ctx.scratch.get("status_groups", {}).values() if len(olds) > 1]
    for olds in merged:
        ctx.report.drop_value("commit_status", "context_hash", min(olds.values()),
                              "statuses of different workflows now share one check name")
    if merged:
        ctx.report.note("Commit statuses", f"{len(merged)} (repository, commit, check name) groups merge statuses of "
                                           "different workflow files with the same name; Forgejo shows only the latest.")


register(Rule("commit_status", transform=_status, after=_status_note))
register(Rule("commit_status_summary", transform=_link("commit_status_summary")))
