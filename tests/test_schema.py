import pytest
from g2f.schema import diff, format_diff, json_keys, load_schema

pytestmark = pytest.mark.pg

def test_diff_matches_brainstorm_findings(dbs):
    g, f = dbs
    d = diff(load_schema(g), load_schema(f))
    assert "action_run_attempt" in d.only_gitea
    assert "forgejo_migration" in d.only_forgejo
    assert "default_wiki_branch" in d.cols_only_gitea["repository"]
    assert "wiki_branch" in d.cols_only_forgejo["repository"]
    assert ("secret", "data", "text", "bytea") in d.type_diff
    assert any(t == "project_board" and "sorting" in cols for t, cols in d.unique_only_forgejo)
    assert ("repository", "topics") in {(t, c) for t, c, _, _ in d.null_diff}
    assert "== tables only in Gitea" in format_diff(d)

def test_fks_loaded(dbs):
    _, f = dbs
    fks = {(k.table, k.column, k.ref_table) for k in load_schema(f)["access"].fks}
    assert ("access", "user_id", "user") in fks

def test_json_keys(dbs):
    g, _ = dbs
    g.execute("""insert into repo_unit (id, repo_id, type, config) values
                 (1, 1, 10, '{"DisabledWorkflows":[],"token_permission_mode":"restricted"}'),
                 (2, 1, 3, NULL), (3, 1, 1, '')""")
    keys = json_keys(g, "repo_unit", "config", group_by="type")
    assert keys[(10, "token_permission_mode")] == 1
