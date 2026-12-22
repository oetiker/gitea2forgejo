"""Enum meaning tables for Gitea 1.27.3 and Forgejo 16.0.5, and the check.

Each table maps a stored code to the meaning of the Go constant at the pinned
tag. Paths are relative to the gitea and forgejo source trees. Where both
trees carry the same constant block, one list feeds both sides; each side
still gets its own dict.
"""
from psycopg import sql

from g2f.db import column

# comment.type: gitea models/issues/comment.go:68-122, forgejo models/issues/comment.go:70-124.
# 0..37 are the same constants on both sides; 38 is where they diverge.
_COMMENT = [
    "Comment", "Reopen", "Close", "IssueRef", "CommitRef", "CommentRef", "PullRef", "Label",
    "Milestone", "Assignees", "ChangeTitle", "DeleteBranch", "StartTracking", "StopTracking",
    "AddTimeManual", "CancelTracking", "AddedDeadline", "ModifiedDeadline", "RemovedDeadline",
    "AddDependency", "RemoveDependency", "Code", "Review", "Lock", "Unlock", "ChangeTargetBranch",
    "DeleteTimeManual", "ReviewRequest", "MergePull", "PullRequestPush", "Project", "ProjectColumn",
    "DismissReview", "ChangeIssueRef", "PRScheduledToAutoMerge", "PRUnScheduledToAutoMerge",
    "Pin", "Unpin",
]

# action.op_type (iota + 1): gitea models/activities/action.go:38-64,
# forgejo models/activities/action.go:44-70. Identical.
_ACTION = [
    "CreateRepo", "RenameRepo", "StarRepo", "WatchRepo", "CommitRepo", "CreateIssue",
    "CreatePullRequest", "TransferRepo", "PushTag", "CommentIssue", "MergePullRequest",
    "CloseIssue", "ReopenIssue", "ClosePullRequest", "ReopenPullRequest", "DeleteTag",
    "DeleteBranch", "MirrorSyncPush", "MirrorSyncCreate", "MirrorSyncDelete",
    "ApprovePullRequest", "RejectPullRequest", "CommentPull", "PublishRelease",
    "PullReviewDismissed", "PullRequestReadyForReview", "AutoMergePullRequest",
]

# repo_unit.type: gitea models/unit/unit.go:24-35, forgejo models/unit/unit.go:25-35. Identical.
_UNIT = ["Invalid", "Code", "Issues", "PullRequests", "Releases", "Wiki", "ExternalWiki",
         "ExternalTracker", "Projects", "Packages", "Actions"]

# perm.AccessMode: gitea models/perm/access_mode.go:17-22, forgejo models/perm/access_mode.go:15-23.
# Identical. Used by access.mode, collaboration.mode, team.authorize, team_unit.access_mode.
_ACCESS = ["None", "Read", "Write", "Admin", "Owner"]

# notification.status (iota + 1): gitea models/activities/notification.go:33-37,
# forgejo models/activities/notification.go:32-36. Identical.
_NOTIFICATION_STATUS = ["Unread", "Read", "Pinned"]

# notification.source (iota + 1): gitea models/activities/notification.go:42-48,
# forgejo models/activities/notification.go:41-47. Identical.
_NOTIFICATION_SOURCE = ["Issue", "PullRequest", "Commit", "Repository"]

# actions Status, used by action_run, action_run_job and action_task:
# gitea models/actions/status.go:17-25 (0..8), forgejo models/actions/status.go:18-25 (0..7).
_STATUS = ["Unknown", "Success", "Failure", "Cancelled", "Skipped", "Waiting", "Running", "Blocked"]

# review.type: gitea models/issues/review.go:95-103, forgejo models/issues/review.go:95-103. Identical.
_REVIEW = ["Pending", "Approve", "Comment", "Reject", "Request"]

# watch.mode: gitea models/repo/watch.go:22-28. Forgejo 16.0.5 has no watch.mode column;
# its v16e migration (forgejo models/forgejo_migrations/v16e_add-granular-watch.go:59-70)
# carries the same four constants to derive source and watch_selection_*.
_WATCH = ["None", "Normal", "Dont", "Auto"]


def _t(names, start=0) -> dict[int, str]:
    return dict(enumerate(names, start))


GITEA: dict[tuple[str, str], dict[int, str]] = {
    ("comment", "type"): {**_t(_COMMENT), 38: "ChangeTimeEstimate"},
    ("action", "op_type"): _t(_ACTION, 1),
    ("repo_unit", "type"): _t(_UNIT),
    ("team_unit", "access_mode"): _t(_ACCESS),
    ("access", "mode"): _t(_ACCESS),
    ("collaboration", "mode"): _t(_ACCESS),
    ("team", "authorize"): _t(_ACCESS),
    ("repo_unit", "anonymous_access_mode"): _t(_ACCESS),  # gitea models/repo/repo_unit.go:47
    ("repo_unit", "everyone_access_mode"): _t(_ACCESS),   # gitea models/repo/repo_unit.go:48
    ("notification", "source"): _t(_NOTIFICATION_SOURCE, 1),
    ("notification", "status"): _t(_NOTIFICATION_STATUS, 1),
    ("action_run", "status"): {**_t(_STATUS), 8: "Cancelling"},
    ("action_run_job", "status"): {**_t(_STATUS), 8: "Cancelling"},
    ("action_task", "status"): {**_t(_STATUS), 8: "Cancelling"},
    ("review", "type"): _t(_REVIEW),
    ("watch", "mode"): _t(_WATCH),
}

FORGEJO: dict[tuple[str, str], dict[int, str]] = {
    ("comment", "type"): {**_t(_COMMENT), 38: "Aggregator"},
    ("action", "op_type"): _t(_ACTION, 1),
    ("repo_unit", "type"): _t(_UNIT),
    ("team_unit", "access_mode"): _t(_ACCESS),
    ("access", "mode"): _t(_ACCESS),
    ("collaboration", "mode"): _t(_ACCESS),
    ("team", "authorize"): _t(_ACCESS),
    # No such columns in Forgejo: mapped by rules/repo.py map_unit_access onto default_permissions.
    ("repo_unit", "anonymous_access_mode"): _t(_ACCESS),
    ("repo_unit", "everyone_access_mode"): _t(_ACCESS),
    ("notification", "source"): _t(_NOTIFICATION_SOURCE, 1),
    ("notification", "status"): _t(_NOTIFICATION_STATUS, 1),
    ("action_run", "status"): _t(_STATUS),
    ("action_run_job", "status"): _t(_STATUS),
    ("action_task", "status"): _t(_STATUS),
    ("review", "type"): _t(_REVIEW),
    # No such column in Forgejo: mapped by rules/repo.py (v16e).
    ("watch", "mode"): _t(_WATCH),
}

# Codes whose meaning differs but a rule or the preflight deals with them.
HANDLED: dict[tuple[str, str, int], str] = {
    ("comment", "type", 38): "comment dropped with issue.time_estimate (rules/repo.py)",
    ("action_run", "status", 8): "preflight refuses status 8",
    ("action_run_job", "status", 8): "preflight refuses status 8",
    ("action_task", "status", 8): "preflight refuses status 8",
}

# HookEventType values: gitea modules/webhook/type.go:11-42, forgejo modules/webhook/type.go:12-39.
_HOOK_COMMON = {
    "create", "delete", "fork", "push", "issues", "issue_assign", "issue_label", "issue_milestone",
    "issue_comment", "pull_request", "pull_request_assign", "pull_request_label",
    "pull_request_milestone", "pull_request_comment", "pull_request_review_approved",
    "pull_request_review_rejected", "pull_request_review_comment", "pull_request_sync",
    "pull_request_review_request", "wiki", "repository", "release", "package", "schedule",
}
GITEA_HOOK_EVENT_TYPES = _HOOK_COMMON | {"status", "pull_request_review", "workflow_run", "workflow_job"}
FORGEJO_HOOK_EVENT_TYPES = _HOOK_COMMON | {"workflow_dispatch", "action_run_failure",
                                           "action_run_recover", "action_run_success"}

# package.type: gitea models/packages/package.go:33-55 has "terraform" (TypeTerraformState),
# forgejo models/packages/package.go:35-57 has "alt" instead.
_PACKAGE_COMMON = {
    "alpine", "arch", "cargo", "chef", "composer", "conan", "conda", "container", "cran", "debian",
    "generic", "go", "helm", "maven", "npm", "nuget", "pub", "pypi", "rpm", "rubygems", "swift",
    "vagrant",
}

STRING_ENUMS: dict[tuple[str, str], tuple[set[str], set[str]]] = {
    ("package", "type"): (_PACKAGE_COMMON | {"terraform"}, _PACKAGE_COMMON | {"alt"}),
    ("hook_task", "event_type"): (GITEA_HOOK_EVENT_TYPES, FORGEJO_HOOK_EVENT_TYPES),
}

# AccessTokenScope values: gitea models/auth/access_token_scope.go:56-84,
# forgejo models/auth/access_token_scope.go:56-84. Identical.
_SCOPES = {"all", "public-only"} | {
    f"{rw}:{cat}" for rw in ("read", "write")
    for cat in ("activitypub", "admin", "misc", "notification", "organization", "package",
                "issue", "repository", "user")
}
GITEA_SCOPES: set[str] = set(_SCOPES)
FORGEJO_SCOPES: set[str] = set(_SCOPES)

# Keys of the inner "events" object of webhook.events.
# Gitea: HookEvents is map[HookEventType]bool (gitea modules/webhook/events.go:6), so any
# HookEventType value is a valid key. Forgejo: struct tags of HookEvents
# (forgejo modules/webhook/structs.go:8-33); unknown keys are ignored on unmarshal.
GITEA_WEBHOOK_EVENTS: set[str] = set(GITEA_HOOK_EVENT_TYPES)
FORGEJO_WEBHOOK_EVENTS: set[str] = {
    "create", "delete", "fork", "issues", "issue_assign", "issue_label", "issue_milestone",
    "issue_comment", "push", "pull_request", "pull_request_assign", "pull_request_label",
    "pull_request_milestone", "pull_request_comment", "pull_request_review", "pull_request_sync",
    "pull_request_review_request", "wiki", "repository", "release", "package",
    "action_run_failure", "action_run_recover", "action_run_success",
}


def compare(table: str, column: str, values) -> list[str]:
    g, f = GITEA[(table, column)], FORGEJO[(table, column)]
    out = []
    for v in sorted(values):
        if (table, column, v) in HANDLED:
            continue
        if v not in g:
            out.append(f"{table}.{column}={v}: unknown in Gitea 1.27.3")
        elif g[v] != f.get(v):
            out.append(f"{table}.{column}={v}: meaning differs (Gitea {g[v]}, Forgejo {f.get(v)})")
    return out


def compare_scopes(scope_strings) -> list[str]:
    out = []
    for s in scope_strings:
        for part in filter(None, (p.strip() for p in (s or "").split(","))):
            if part not in GITEA_SCOPES or part not in FORGEJO_SCOPES:
                out.append(f"access_token.scope {part!r} is not valid on both sides")
    return sorted(set(out))


def compare_webhook_events(keys) -> list[str]:
    return [f"webhook.events key {k!r} is not valid on both sides"
            for k in sorted(set(keys)) if k not in GITEA_WEBHOOK_EVENTS or k not in FORGEJO_WEBHOOK_EVENTS]


# "events" is JSON null when a webhook has push_only or send_everything set
WEBHOOK_EVENT_KEYS = """SELECT DISTINCT e.k
    FROM (SELECT CASE WHEN btrim(COALESCE(events, '')) IN ('', 'null') THEN '{}'::jsonb
                      ELSE events::jsonb END -> 'events' AS ev FROM webhook) w,
    LATERAL jsonb_each(CASE WHEN jsonb_typeof(w.ev) = 'object' THEN w.ev ELSE '{}'::jsonb END) AS e(k, v)
    WHERE e.v <> 'false'::jsonb"""


def _distinct(conn, table: str, col: str) -> list:
    return column(conn, sql.SQL("SELECT DISTINCT {c} FROM {t} WHERE {c} IS NOT NULL").format(
        c=sql.Identifier(col), t=sql.Identifier(table)))


def check_enums(gconn) -> list[str]:
    out = []
    for (t, c) in GITEA:
        out += compare(t, c, _distinct(gconn, t, c))
    for (t, c), (gs, fs) in STRING_ENUMS.items():
        for v in sorted(_distinct(gconn, t, c)):
            if v not in gs or v not in fs:
                out.append(f"{t}.{c}={v!r}: not valid on both sides")
    out += compare_scopes(column(gconn, "SELECT DISTINCT scope FROM access_token"))
    out += compare_webhook_events(column(gconn, WEBHOOK_EVENT_KEYS))
    return out
