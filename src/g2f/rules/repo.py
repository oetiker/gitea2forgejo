"""Rules for repositories, access, JSON columns and small differences."""
import json

from g2f.rules.base import Ctx, RepoInfo, Rule, StrictError, is_default, register

UNIT_PULLS, UNIT_PROJECTS, UNIT_ACTIONS = 3, 8, 10
READ, WRITE = 1, 2      # Gitea perm.AccessMode
FJ_WRITE = 3            # Forgejo UnitAccessModeWrite; 0 = unset (default)

# Keys Forgejo 16.0.5 reads per unit type (models/repo/repo_unit.go).
FORGEJO_UNIT_KEYS = {
    1: set(), 2: {"EnableTimetracker", "AllowOnlyContributorsToTrackTime", "EnableDependencies"},
    3: {"IgnoreWhitespaceConflicts", "AllowMerge", "AllowRebase", "AllowRebaseMerge", "AllowSquash",
        "AllowFastForwardOnly", "AllowManualMerge", "AutodetectManualMerge", "AllowRebaseUpdate",
        "DefaultDeleteBranchAfterMerge", "DefaultMergeStyle", "DefaultUpdateStyle", "DefaultAllowMaintainerEdit"},
    4: set(), 5: set(), 6: {"ExternalWikiURL"},
    7: {"ExternalTrackerURL", "ExternalTrackerFormat", "ExternalTrackerStyle", "ExternalTrackerRegexpPattern"},
    8: set(), 9: set(), 10: {"DisabledWorkflows", "OIDCSubjectFormat"},
}
LOST_UNIT_KEYS = {
    3: {"AllowMergeUpdate": "Forgejo has no 'update by merge' switch per repository",
        "DefaultTargetBranch": "Forgejo has no default target branch setting"},
    8: {"ProjectsMode": "Forgejo has no projects mode setting"},
    # stored JSON keys: the last three fields of Gitea's ActionsConfig have snake_case json tags
    10: {"token_permission_mode": "Actions token permission restriction is not kept by Forgejo",
         "max_token_permissions": "Actions token permission restriction is not kept by Forgejo",
         "CollaborativeOwnerIDs": "Forgejo has no collaborative owners for Actions",
         "DisabledScopedWorkflows": "Forgejo has no scoped workflows",
         "override_owner_config": "Forgejo has no owner-level Actions configuration"},
}
# Values of lost keys that equal Gitea's default: dropping them loses nothing,
# so they are not reported. Lost keys not listed here are reported unless empty.
LOST_KEY_DEFAULTS = {
    (3, "AllowMergeUpdate"): (True,), (3, "DefaultTargetBranch"): ("",),
    (8, "ProjectsMode"): ("all", ""),
    (10, "token_permission_mode"): ("permissive", ""), (10, "override_owner_config"): (False,),
}
UPDATE_STYLE_MERGE = MERGE_STYLE_MERGE = "merge"
# Setting keys that both sides read (copied unchanged).
KNOWN_USER_SETTINGS = {"issue.hidden_comment_types", "diff.whitespace_behaviour", "comment_code.show_outdated",
                       "chef.public_pem", "debian.key.private", "debian.key.public",
                       "alpine.key.private", "alpine.key.public", "arch.key.private", "arch.key.public",
                       "rpm.key.private", "rpm.key.public", "activitypub.priv_pem", "activitypub.pub_pem"}
LOST_USER_SETTINGS = {"signup.ip": "Forgejo does not keep the sign-up address",
                      "signup.user_agent": "Forgejo does not keep the sign-up browser",
                      "code_view.show_file_tree": "Forgejo has no file tree switch",
                      "email_notification.gitea_actions": "Forgejo has no Actions email notification setting",
                      "actions.config": "Forgejo has no user-level Actions configuration"}
KNOWN_SYSTEM_SETTINGS = {"revision", "picture.disable_gravatar", "picture.enable_federated_avatar",
                         "repository.open-with.editor-apps"}
LOST_SYSTEM_SETTINGS = {"repository.git-guide-remote-name": "Forgejo has no such setting",
                        "instance.web_banner": "Forgejo has no web banner",
                        "instance.maintenance_mode": "Forgejo has no maintenance mode setting"}
# Gitea defaults of lost settings: a row holding the default is dropped without a report.
# Lost settings not listed here are reported whenever they exist.
LOST_SETTING_DEFAULTS = {"code_view.show_file_tree": ("true",), "email_notification.gitea_actions": ("failure-only",),
                         "repository.git-guide-remote-name": ("", "origin")}
# 9999-07-01 00:00 UTC: year 9999 in every time zone. Forgejo reads a milestone deadline in year 9999 as
# "no due date" (models/issues/milestone.go:95, services/convert/issue.go:263); Gitea uses 0 (Gitea migration v307).
FORGEJO_NO_DEADLINE = 253386403200
SSH_SIGNATURE_START = "-----BEGIN SSH SIGNATURE-----"
TIME_ESTIMATE_BIT = 1 << 38     # comment type 38: ChangeTimeEstimate in Gitea, Aggregator in Forgejo


def ini_bool(v: str) -> bool:
    return v.strip().lower() in ("1", "t", "true", "y", "yes", "on")      # go-ini bool parsing


def gitea_pull_defaults(app_ini: dict[str, dict[str, str]]) -> dict:
    """Gitea's DefaultPullRequestsConfig (models/repo/repo_unit.go:137-152) for this Gitea app.ini."""
    pr = app_ini.get("repository.pull-request", {})
    return {"IgnoreWhitespaceConflicts": False, "AllowMerge": True, "AllowRebase": True, "AllowRebaseMerge": True,
            "AllowSquash": True, "AllowFastForwardOnly": True, "AllowManualMerge": False,
            "AutodetectManualMerge": False, "AllowMergeUpdate": True, "AllowRebaseUpdate": True,
            "DefaultUpdateStyle": UPDATE_STYLE_MERGE,
            "DefaultDeleteBranchAfterMerge": ini_bool(pr.get("DEFAULT_DELETE_BRANCH_AFTER_MERGE", "false")),
            "DefaultMergeStyle": pr.get("DEFAULT_MERGE_STYLE") or MERGE_STYLE_MERGE,
            "DefaultAllowMaintainerEdit": True, "DefaultTargetBranch": ""}


def json_or(value, empty):
    if value is None or str(value).strip() in ("", "null"):
        return empty
    try:
        json.loads(value)
    except ValueError as e:
        raise StrictError(f"invalid JSON: {e}") from e
    return value


def map_unit_access(anon, every, repo: RepoInfo, restricted_users: bool, force_private: bool = False,
                    team_gap: bool = False) -> tuple[int, list[str]]:
    anon, every = anon or 0, every or 0
    if (anon == 0 and every == 0) or force_private:     # FORCE_PRIVATE: Gitea ignored the grant, nothing is lost
        return 0, []
    if repo.is_private:
        return 0, ["public access grant on a private repository cannot be expressed in Forgejo; dropped"]
    notes = []
    value = FJ_WRITE if every >= WRITE else 0
    if value and team_gap:
        value = 0
        notes.append("members of a team without access to this unit had read access in Gitea; "
                     "Forgejo would give them write access; dropped")
    if anon >= WRITE:
        notes.append("anonymous write access cannot be expressed in Forgejo; dropped")
    if repo.owner_visibility != 0:
        notes.append("owner is not public; Gitea applied this grant where Forgejo's default does not")
    if restricted_users:
        notes.append("restricted users exist; Gitea applied this grant to them, Forgejo does not")
    return value, notes


def _decode_config(config, unit_type: int, repo_id: int) -> dict:
    """Gitea reads a config with UnmarshalHandleDoubleEncode: a JSON string holding JSON is valid."""
    try:
        cfg = json.loads(config)
        if isinstance(cfg, str):
            cfg = json.loads(cfg)
    except ValueError as e:
        raise StrictError(f"repo_unit config (type {unit_type}, repo {repo_id}) is not valid JSON: {e}") from e
    if not isinstance(cfg, dict):
        raise StrictError(f"repo_unit config (type {unit_type}, repo {repo_id}) is not a JSON object")
    return cfg


def convert_unit_config(unit_type: int, config, ctx: Ctx, repo_id: int):
    empty = config is None or str(config).strip() in ("", "null")
    if empty and unit_type not in (UNIT_PULLS, UNIT_ACTIONS):
        return config
    cfg = {} if empty else _decode_config(config, unit_type, repo_id)
    if unit_type == UNIT_PULLS:
        # Gitea reads missing keys and a NULL config as its defaults (PullRequestsConfig.FromDB,
        # repo_unit.go:156-161, :286-289); Forgejo would read them as false/empty.
        cfg = {**(ctx.scratch.get("pull_defaults") or gitea_pull_defaults({})), **cfg}
        cfg["DefaultUpdateStyle"] = cfg.get("DefaultUpdateStyle") or UPDATE_STYLE_MERGE
    allowed = FORGEJO_UNIT_KEYS.get(unit_type, set())
    lost = LOST_UNIT_KEYS.get(unit_type, {})
    for key in list(cfg):
        if key in allowed:
            continue
        if key in lost:
            if unit_type == UNIT_ACTIONS and _restricts_tokens(key, cfg[key]):
                raise StrictError(f"repo {repo_id} restricts Actions token permissions ({key}); "
                                  "Forgejo has no such restriction and would widen access")
            value, defaults = cfg[key], LOST_KEY_DEFAULTS.get((unit_type, key))
            quiet = value in defaults if defaults is not None else (is_default(value) or value in ([], {}))
            if not quiet:
                ctx.report.drop_value("repository", f"unit {unit_type} {key}", repo_id, lost[key])
            del cfg[key]
            continue
        raise StrictError(f"repo_unit config key {key!r} (type {unit_type}, repo {repo_id}) has no rule")
    if unit_type == UNIT_ACTIONS:
        cfg.setdefault("DisabledWorkflows", [])
        cfg.setdefault("OIDCSubjectFormat", "legacy-forgejo-v15")  # Forgejo migration v16a
    return json.dumps(cfg)


def _restricts_tokens(key: str, value) -> bool:
    """Gitea limits the Actions token with mode 'restricted' or any max_token_permissions object
    (repo_unit_actions.go GetDefaultTokenPermissions / GetMaxTokenPermissions)."""
    if key == "token_permission_mode":
        return value == "restricted"
    return key == "max_token_permissions" and value is not None


def _repository(row, ctx):
    row["topics"] = json_or(row.get("topics"), "[]")          # NOT NULL in Forgejo (legacy v31)
    if not row.get("wiki_branch"):
        row.pop("wiki_branch", None)                            # let the Forgejo default apply
    return row


def _repo_unit(row, ctx):
    repo = ctx.repos.get(row["repo_id"])
    anon, every = row.get("anonymous_access_mode"), row.get("everyone_access_mode")
    if repo is None:
        ctx.report.drop_row("repo_unit", row["id"], "repository does not exist")
        return None
    value, notes = map_unit_access(anon, every, repo, ctx.has_restricted_users, ctx.force_private,
                                   (row["repo_id"], row["type"]) in ctx.team_unit_gaps)
    for n in notes:
        ctx.report.drop_value("repo_unit", "anonymous/everyone access", row["id"], n)
    row["default_permissions"] = value
    row["config"] = convert_unit_config(row["type"], row.get("config"), ctx, row["repo_id"])
    return row


def _watch(row, ctx):
    mode = row["mode"]
    if mode not in (0, 1, 2, 3):
        raise StrictError(f"watch.mode {mode} unknown (row {row['id']})")
    sel = mode in (1, 3)                                         # Forgejo migration v16e
    row.update(source=mode in (0, 3), watch_selection_issues=sel,
               watch_selection_pull_requests=sel, watch_selection_releases=sel)
    return row


def _comment(row, ctx):
    if row.get("type") == 38:
        ctx.report.drop_row("comment", row["id"], "time estimate change (Forgejo has no time estimates)")
        return None
    return row


def _skip_if(flag_col, reason, table):
    def t(row, ctx):
        if not is_default(row.get(flag_col)):
            ctx.report.drop_row(table, row["id"], reason)
            return None
        return row
    return t


def _team_note(ctx):
    n = ctx.scratch.get("non_public_teams", 0)
    if n:
        ctx.report.note("Accepted access changes",
                        f"{n} teams were not public in Gitea. Forgejo shows every team of an organisation to its members.")


def _team(row, ctx):
    if row.get("visibility"):
        ctx.scratch["non_public_teams"] = ctx.scratch.get("non_public_teams", 0) + 1
    return row


def _setting(table, known, lost):
    def t(row, ctx):
        key = row["setting_key"]
        if key in lost:
            if row.get("setting_value") not in LOST_SETTING_DEFAULTS.get(key, ()):
                ctx.report.drop_row(table, row["id"], f"{key}: {lost[key]}")
            else:
                ctx.report.skip_row(table, row["id"], f"{key}: holds Gitea's default")
            return None
        if key not in known:
            raise StrictError(f"{table} key {key!r} (row {row['id']}) has no rule")
        return row
    return t


_user_setting_keys = _setting("user_setting", KNOWN_USER_SETTINGS, LOST_USER_SETTINGS)


def _user_setting(row, ctx):
    if row["setting_key"] == "actions.config":
        try:
            cfg = json.loads(row["setting_value"] or "{}")
        except ValueError:
            cfg = {}
        if isinstance(cfg, dict) and _restricts_tokens("token_permission_mode", cfg.get("token_permission_mode")) \
                or isinstance(cfg, dict) and _restricts_tokens("max_token_permissions", cfg.get("max_token_permissions")):
            raise StrictError(f"owner {row['user_id']} restricts Actions token permissions (actions.config); "
                              "Forgejo has no such restriction and would widen access")
    row = _user_setting_keys(row, ctx)
    if row is None or row["setting_key"] != "issue.hidden_comment_types":
        return row
    try:
        bits = int(row["setting_value"])
    except (TypeError, ValueError):
        return row                      # Gitea and Forgejo ignore a value they cannot parse
    if bits & TIME_ESTIMATE_BIT:
        row["setting_value"] = str(bits & ~TIME_ESTIMATE_BIT)
        ctx.report.drop_value("user", "issue.hidden_comment_types bit 38", row["user_id"],
                              "hid time estimate changes in Gitea; would hide aggregated comments in Forgejo; cleared")
    return row


def _milestone(row, ctx):
    if not row.get("deadline_unix"):
        row["deadline_unix"] = FORGEJO_NO_DEADLINE      # reverse of Gitea migration v307
    return row


def _release(row, ctx):
    note = row.get("note")
    idx = note.rfind(SSH_SIGNATURE_START) if note else -1      # Forgejo legacy migration v8
    if idx != -1:
        row["note"] = note[:idx]
        ctx.report.drop_value("release", "note", row["id"], "SSH signature removed from the note, as Forgejo migration v8 does")
    return row


def _sorting(table):
    def t(row, ctx):
        if row["id"] in ctx.scratch.get(f"{table}_dups", ()):             # Forgejo migration v15c step 3
            ctx.report.drop_row(table, row["id"], "issue assigned to the same project twice; the lowest id is kept")
            return None
        row["sorting"] = ctx.sorting[table].get(row["id"], row.get("sorting"))   # Forgejo migration v15c steps 1-2
        return row
    return t


PB_LOST = "branch protection setting has no Forgejo equivalent"
register(Rule("repository", rename={"default_wiki_branch": "wiki_branch"},
              ignore=frozenset({"num_issues", "num_closed_issues", "num_pulls", "num_closed_pulls",
                                "num_action_runs", "num_closed_action_runs"}),
              transform=_repository))
register(Rule("repo_unit", consume=frozenset({"anonymous_access_mode", "everyone_access_mode"}), transform=_repo_unit))
register(Rule("watch", consume=frozenset({"mode"}), transform=_watch))
register(Rule("protected_branch", rename={"block_admin_merge_override": "apply_to_admins"},
              drop={c: PB_LOST for c in ("bypass_allowlist_team_i_ds", "enable_force_push_allowlist",
                                         "bypass_allowlist_user_i_ds", "priority", "can_force_push",
                                         "force_push_allowlist_team_i_ds", "enable_bypass_allowlist",
                                         "force_push_allowlist_user_i_ds", "force_push_allowlist_deploy_keys")}))
register(Rule("comment", drop={"comment_meta_data": "Gitea-only comment metadata"}, transform=_comment))
register(Rule("issue", drop={"time_estimate": "Forgejo has no time estimates"}))
register(Rule("label", drop={"exclusive_order": "Forgejo has no ordering of exclusive labels"}))
register(Rule("team", consume=frozenset({"visibility"}), transform=_team, after=_team_note))
register(Rule("action", consume=frozenset({"is_deleted"}),
              transform=_skip_if("is_deleted", "deleted activity entry", "action")))
register(Rule("action_runner", consume=frozenset({"is_disabled"}),
              drop={"has_cancelling_support": "Forgejo runners have no cancelling state"},
              transform=_skip_if("is_disabled", "disabled runner (would be active again in Forgejo)", "action_runner")))
register(Rule("action_runner_token", consume=frozenset({"deleted"}),
              transform=_skip_if("deleted", "deleted runner registration token", "action_runner_token")))
register(Rule("access_token", transform=lambda r, c: {**r, "resource_all_repos": True}))
register(Rule("webauthn_credential",
              transform=lambda r, c: {**r, "legacy": True, "backup_eligible": False, "backup_state": False}))
register(Rule("user_redirect", transform=lambda r, c: {**r, "created_unix": 0}))       # legacy v27
# Schemas created by old Gitea versions: lower_email still nullable, hook_task.repo_id still present
# (no longer in Gitea's model).
def _email_address(row, ctx):
    # Gitea finds addresses by lower_email only (models/user/user.go GetUserByEmail, email_address.go
    # IsEmailUsed): a NULL row signs nobody in. Filling it would make it a sign-in address in Forgejo.
    if row.get("lower_email") is None:
        raise StrictError(f"email_address.lower_email is NULL (row {row.get('id')}); Gitea does not find this address")
    return row


register(Rule("email_address", transform=_email_address))
register(Rule("hook_task", drop={"repo_id": "legacy column that Gitea no longer reads"}))
register(Rule("review_state", transform=lambda r, c: {**r, "updated_files": json_or(r.get("updated_files"), "{}")}))
register(Rule("pull_request", transform=lambda r, c: {
    **r, "changed_protected_files": json_or(r.get("changed_protected_files"), None),
    "conflicted_files": json_or(r.get("conflicted_files"), None)}))
register(Rule("external_login_user", transform=lambda r, c: {**r, "raw_data": json_or(r.get("raw_data"), None)}))
register(Rule("project_board", transform=_sorting("project_board")))
register(Rule("project_issue", transform=_sorting("project_issue")))
register(Rule("user_setting", transform=_user_setting))
register(Rule("milestone", transform=_milestone))
register(Rule("release", transform=_release))
register(Rule("system_setting", transform=_setting("system_setting", KNOWN_SYSTEM_SETTINGS, LOST_SYSTEM_SETTINGS)))
register(Rule("notification", drop={"commit_id": "removed by Forgejo notification rework",
                                    "updated_by": "removed by Forgejo notification rework"}))
register(Rule("oauth2_application", drop={"skip_secondary_authorization": "Forgejo has no such switch"}))
register(Rule("action_variable", drop={"description": "Forgejo variables have no description"}))
register(Rule("auth_token", target=None, reason="'remember me' logins; users log in once again"))
register(Rule("repo_license", target=None, reason="Forgejo has no license detection"))
register(Rule("u2f_registration", target=None, report_ids=True,        # gitea v210 (v1_16)
              reason="legacy U2F key, unread by Gitea since migration v210, never converted to WebAuthn"))
