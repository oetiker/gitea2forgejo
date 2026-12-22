import json
from datetime import datetime, timedelta, timezone
import pytest
from g2f.report import Report
from g2f.rules.base import Ctx, RepoInfo, RULES, StrictError, convert_row
from g2f.rules.repo import (FORGEJO_NO_DEADLINE, FORGEJO_UNIT_KEYS, LOST_UNIT_KEYS, convert_unit_config,
                            gitea_pull_defaults, json_or, map_unit_access)

PUB = RepoInfo(1, False, 0, "op", "x")
PRIV = RepoInfo(1, True, 0, "op", "x")
LIMITED_OWNER = RepoInfo(1, False, 1, "op", "x")

def ctx(): return Ctx(secret_key="k", report=Report())

@pytest.mark.parametrize("anon,every,repo,restricted,value,n_notes", [
    (0, 0, PUB, False, 0, 0),
    (1, 0, PUB, False, 0, 0),        # read on public: Forgejo default
    (0, 1, PUB, False, 0, 0),
    (0, 2, PUB, False, 3, 0),        # everyone write -> 3
    (0, 2, PRIV, False, 0, 1),       # private: cannot express
    (2, 0, PUB, False, 0, 1),        # anonymous write: cannot express
    (1, 0, LIMITED_OWNER, False, 0, 1),
    (0, 1, PUB, True, 0, 1),
    (None, None, PUB, False, 0, 0),
])
def test_map_unit_access(anon, every, repo, restricted, value, n_notes):
    v, notes = map_unit_access(anon, every, repo, restricted)
    assert v == value and len(notes) == n_notes and v not in (1, 2)

def test_unit_config_actions_adds_oidc():
    out = json.loads(convert_unit_config(10, '{"DisabledWorkflows":["a.yml"]}', ctx(), 7))
    assert out == {"DisabledWorkflows": ["a.yml"], "OIDCSubjectFormat": "legacy-forgejo-v15"}

@pytest.mark.parametrize("cfg", ['{"token_permission_mode":"restricted"}',
                                 '{"max_token_permissions":{"unit_access_modes":{"1":1}}}'])
def test_unit_config_token_restriction_stops(cfg):
    with pytest.raises(StrictError, match="repo 7") as e:
        convert_unit_config(10, cfg, ctx(), 7)
    assert "restricted" not in str(e.value).replace("restricts", "")

def test_unit_config_permissive_token_mode_not_reported():
    c = ctx()
    convert_unit_config(10, '{"DisabledWorkflows":[],"token_permission_mode":"permissive"}', c, 7)
    assert not c.report.col_drops                     # Gitea's default mode restricts nothing

def test_unit_config_null():
    assert convert_unit_config(1, None, ctx(), 7) is None
    assert json.loads(convert_unit_config(10, "", ctx(), 7)) == {"DisabledWorkflows": [], "OIDCSubjectFormat": "legacy-forgejo-v15"}

def test_unit_config_unknown_key_stops():
    with pytest.raises(StrictError):
        convert_unit_config(3, '{"SomethingNew":true}', ctx(), 7)

def test_pull_config_null_filled_with_gitea_defaults():
    c = ctx()
    c.scratch["pull_defaults"] = gitea_pull_defaults(
        {"repository.pull-request": {"DEFAULT_DELETE_BRANCH_AFTER_MERGE": "true"}})
    out = json.loads(convert_unit_config(3, None, c, 7))
    assert set(out) == FORGEJO_UNIT_KEYS[3]
    assert out["AllowMerge"] is out["AllowSquash"] is out["DefaultAllowMaintainerEdit"] is True
    assert out["DefaultDeleteBranchAfterMerge"] is True
    assert out["DefaultMergeStyle"] == "merge" and out["DefaultUpdateStyle"] == "merge"
    assert not c.report.col_drops            # AllowMergeUpdate and DefaultTargetBranch are at Gitea's default

def test_pull_config_keeps_stored_values_and_reports_lost_non_default():
    c = ctx()                                # no pull_defaults: Gitea's built-in defaults
    out = json.loads(convert_unit_config(3, '{"AllowSquash":false,"DefaultUpdateStyle":"","AllowMergeUpdate":false}', c, 7))
    assert out["AllowSquash"] is False and out["AllowRebase"] is True and out["DefaultUpdateStyle"] == "merge"
    assert out["DefaultDeleteBranchAfterMerge"] is False
    assert list(c.report.col_drops) == [("repository", "unit 3 AllowMergeUpdate", LOST_UNIT_KEYS[3]["AllowMergeUpdate"])]

def test_projects_mode_all_not_reported():
    c = ctx()
    assert json.loads(convert_unit_config(8, '{"ProjectsMode":"all"}', c, 7)) == {}
    assert not c.report.col_drops
    convert_unit_config(8, '{"ProjectsMode":"repo"}', c, 7)
    assert list(c.report.col_drops) == [("repository", "unit 8 ProjectsMode", LOST_UNIT_KEYS[8]["ProjectsMode"])]

def test_milestone_without_deadline():
    cols = {"id", "deadline_unix"}
    assert convert_row(RULES["milestone"], {"id": 1, "deadline_unix": 0}, ctx(), cols, set())["deadline_unix"] == FORGEJO_NO_DEADLINE
    assert convert_row(RULES["milestone"], {"id": 2, "deadline_unix": 1700000000}, ctx(), cols, set())["deadline_unix"] == 1700000000
    for hours in (-12, 0, 14):               # Forgejo checks the year in its UI time zone
        assert datetime.fromtimestamp(FORGEJO_NO_DEADLINE, timezone(timedelta(hours=hours))).year == 9999

def test_release_note_ssh_signature_stripped():
    c = ctx()
    note = "Notes\n-----BEGIN SSH SIGNATURE-----\nU1NIU0lH\n-----END SSH SIGNATURE-----\n"
    assert convert_row(RULES["release"], {"id": 3, "note": note}, c, {"id", "note"}, set())["note"] == "Notes\n"
    assert convert_row(RULES["release"], {"id": 4, "note": "plain"}, c, {"id", "note"}, set())["note"] == "plain"
    assert convert_row(RULES["release"], {"id": 5, "note": None}, c, {"id", "note"}, set())["note"] is None
    assert [ids for (t, col, _), ids in c.report.col_drops.items() if (t, col) == ("release", "note")] == [[3]]

def test_json_or():
    assert json_or(None, "[]") == "[]" and json_or("null", "{}") == "{}" and json_or("", None) is None
    assert json_or('["a"]', "[]") == '["a"]'
    with pytest.raises(StrictError):
        json_or("{broken", "[]")

def test_watch_mapping():
    r = RULES["watch"]
    for mode, source, sel in [(0, True, False), (1, False, True), (2, False, False), (3, True, True)]:
        out = convert_row(r, {"id": 1, "user_id": 1, "repo_id": 1, "mode": mode}, ctx(),
                          {"id", "user_id", "repo_id", "source", "watch_selection_issues",
                           "watch_selection_pull_requests", "watch_selection_releases"}, set())
        assert out["source"] is source and out["watch_selection_issues"] is sel

def test_comment_type_38_dropped():
    c = ctx()
    assert convert_row(RULES["comment"], {"id": 5, "type": 38, "comment_meta_data": None}, c, {"id", "type"}, set()) is None
    assert c.report.row_drops

def test_repository_rename_and_topics():
    out = convert_row(RULES["repository"], {"id": 1, "default_wiki_branch": "main", "topics": None, "num_issues": 4},
                      ctx(), {"id", "wiki_branch", "topics"}, set())
    assert out == {"id": 1, "wiki_branch": "main", "topics": "[]"}

def test_disabled_runner_not_copied():
    assert convert_row(RULES["action_runner"], {"id": 1, "is_disabled": True, "has_cancelling_support": False},
                       ctx(), {"id"}, set()) is None

def test_runner_token_deleted_zero_is_live():
    r = RULES["action_runner_token"]
    assert convert_row(r, {"id": 1, "deleted": 0}, ctx(), {"id"}, set()) == {"id": 1}
    assert convert_row(r, {"id": 2, "deleted": 17000}, ctx(), {"id"}, set()) is None

US_COLS = {"id", "user_id", "setting_key", "setting_value"}

def test_unknown_user_setting_stops():
    r = RULES["user_setting"]
    row = {"id": 1, "user_id": 1, "setting_key": "diff.whitespace_behaviour", "setting_value": "x"}
    assert convert_row(r, row, ctx(), US_COLS, set()) == row
    assert convert_row(r, {**row, "setting_key": "actions.config"}, ctx(), US_COLS, set()) is None
    with pytest.raises(StrictError, match="something.new"):
        convert_row(r, {**row, "setting_key": "something.new"}, ctx(), US_COLS, set())

def test_hidden_comment_type_38_cleared():
    c = ctx()
    r = RULES["user_setting"]
    row = {"id": 1, "user_id": 5, "setting_key": "issue.hidden_comment_types", "setting_value": str((1 << 38) | (1 << 3))}
    assert convert_row(r, row, c, US_COLS, set())["setting_value"] == str(1 << 3)
    assert convert_row(r, {**row, "id": 2, "user_id": 6, "setting_value": "8"}, c, US_COLS, set())["setting_value"] == "8"
    assert convert_row(r, {**row, "id": 3, "user_id": 7, "setting_value": "x"}, c, US_COLS, set())["setting_value"] == "x"
    assert [ids for (t, _, _), ids in c.report.col_drops.items() if t == "user"] == [[5]]

def test_unknown_system_setting_stops():
    r = RULES["system_setting"]
    row = {"id": 1, "setting_key": "revision", "setting_value": "1", "version": 1}
    cols = {"id", "setting_key", "setting_value", "version"}
    assert convert_row(r, row, ctx(), cols, set()) == row
    with pytest.raises(StrictError, match="something.new"):
        convert_row(r, {**row, "setting_key": "something.new"}, ctx(), cols, set())

def test_project_issue_duplicate_dropped_and_sorting_renumbered():
    c = ctx()
    c.sorting["project_issue"] = {1: 0, 2: 1}
    c.scratch["project_issue_dups"] = {2}
    cols = {"id", "project_id", "issue_id", "project_board_id", "sorting"}
    row = {"id": 1, "project_id": 1, "issue_id": 1, "project_board_id": 1, "sorting": 5}
    assert convert_row(RULES["project_issue"], row, c, cols, set())["sorting"] == 0
    assert convert_row(RULES["project_issue"], {**row, "id": 2}, c, cols, set()) is None
    assert [ids for (t, _), ids in c.report.row_drops.items() if t == "project_issue"] == [[2]]

def test_lost_settings_reported_unless_default():
    c = ctx()
    r = RULES["user_setting"]
    row = {"id": 1, "user_id": 1, "setting_key": "code_view.show_file_tree", "setting_value": "true"}
    assert convert_row(r, row, c, US_COLS, set()) is None and not c.report.row_drops
    assert convert_row(r, {**row, "id": 2, "setting_value": "false"}, c, US_COLS, set()) is None
    assert convert_row(r, {**row, "id": 3, "setting_key": "signup.ip"}, c, US_COLS, set()) is None
    assert [ids for _, ids in c.report.row_drops.items()] == [[2], [3]]
    assert list(c.report.row_skips.values()) == [[1]] and c.report.reported_rows("user_setting") == 3
    assert convert_row(r, {**row, "id": 4, "setting_key": "chef.public_pem"}, c, US_COLS, set())["id"] == 4

def test_lost_system_settings():
    c = ctx()
    r = RULES["system_setting"]
    cols = {"id", "setting_key", "setting_value", "version"}
    row = {"id": 1, "setting_key": "repository.git-guide-remote-name", "setting_value": "origin", "version": 1}
    assert convert_row(r, row, c, cols, set()) is None and not c.report.row_drops
    assert convert_row(r, {**row, "id": 2, "setting_key": "instance.web_banner"}, c, cols, set()) is None
    assert list(c.report.row_drops.values()) == [[2]]
    assert list(c.report.row_skips.values()) == [[1]]


def test_unit_config_double_encoded_and_invalid():
    out = json.loads(convert_unit_config(3, json.dumps('{"AllowSquash":false}'), ctx(), 7))
    assert out["AllowSquash"] is False
    for bad in ("{broken", "[1]", json.dumps("not json")):
        with pytest.raises(StrictError):
            convert_unit_config(3, bad, ctx(), 7)

def test_owner_actions_config_restriction_stops():
    r = RULES["user_setting"]
    row = {"id": 1, "user_id": 9, "setting_key": "actions.config", "setting_value": "{}"}
    c = ctx()
    assert convert_row(r, row, c, US_COLS, set()) is None            # Gitea default: quiet
    assert convert_row(r, {**row, "setting_value": '{"token_permission_mode":"permissive"}'}, c, US_COLS, set()) is None
    for v in ('{"token_permission_mode":"restricted"}', '{"max_token_permissions":{}}'):
        with pytest.raises(StrictError, match="owner 9"):
            convert_row(r, {**row, "setting_value": v}, c, US_COLS, set())

def test_map_unit_access_force_private_and_team_gap():
    assert map_unit_access(2, 2, PUB, True, force_private=True) == (0, [])
    v, notes = map_unit_access(0, 2, PUB, False, team_gap=True)
    assert v == 0 and len(notes) == 1
    assert map_unit_access(0, 2, PUB, False, team_gap=False)[0] == 3

def test_repo_unit_uses_ctx_gaps_and_force_private():
    cols = {"id", "repo_id", "type", "default_permissions", "config"}
    row = {"id": 1, "repo_id": 1, "type": 5, "anonymous_access_mode": 0, "everyone_access_mode": 2, "config": None}
    c = ctx(); c.repos[1] = PUB
    assert convert_row(RULES["repo_unit"], dict(row), c, cols, set())["default_permissions"] == 3
    c.team_unit_gaps.add((1, 5))
    assert convert_row(RULES["repo_unit"], dict(row), c, cols, set())["default_permissions"] == 0
    assert len(c.report.col_drops) == 1
    c2 = ctx(); c2.repos[1] = PUB; c2.force_private = True
    assert convert_row(RULES["repo_unit"], dict(row), c2, cols, set())["default_permissions"] == 0
    assert not c2.report.col_drops

def test_non_public_team_is_counted_for_the_report_note():
    c = ctx()
    out = convert_row(RULES["team"], {"id": 1, "visibility": 2}, c, {"id"}, set())
    assert out == {"id": 1}
    RULES["team"].after(c)
    assert "1 teams were not public" in c.report.notes["Accepted access changes"][0]


def test_email_address_null_lower_email_stops():
    # Production schemas from old Gitea versions have a nullable lower_email. Gitea looks addresses up by
    # lower_email only, so a NULL row is unusable there; filling it would make it a sign-in address in Forgejo.
    cols = {"id", "email", "lower_email"}
    r = RULES["email_address"]
    assert convert_row(r, {"id": 1, "email": "A@B.ch", "lower_email": "a@b.ch"}, ctx(), cols, set())["lower_email"] == "a@b.ch"
    for email in ("A@B.ch", None):
        with pytest.raises(StrictError, match=r"email_address\.lower_email is NULL \(row 2\)"):
            convert_row(r, {"id": 2, "email": email, "lower_email": None}, ctx(), cols, set())


def test_hook_task_legacy_repo_id_dropped():
    # Old Gitea versions left hook_task.repo_id behind; Gitea 1.27.3 does not read it.
    c = ctx()
    r = RULES["hook_task"]
    assert convert_row(r, {"id": 1, "repo_id": 0, "hook_id": 3}, c, {"id", "hook_id"}, set()) == {"id": 1, "hook_id": 3}
    assert convert_row(r, {"id": 2, "repo_id": 7, "hook_id": 3}, c, {"id", "hook_id"}, set()) == {"id": 2, "hook_id": 3}
    assert [ids for (t, col, _), ids in c.report.col_drops.items() if (t, col) == ("hook_task", "repo_id")] == [[2]]
