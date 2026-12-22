import pytest
from g2f.preflight import preflight
from g2f.schema import load_schema

pytestmark = pytest.mark.pg

def run(g, f):
    return preflight(g, f, load_schema(g), load_schema(f))

def test_clean_fixture_passes(dbs):
    g, f = dbs
    assert run(g, f) == []

@pytest.mark.parametrize("table", ["action_run", "action_run_job", "action_task"])
@pytest.mark.parametrize("status", [5, 6, 7, 8])
def test_unfinished_status_refused(dbs, table, status):
    g, f = dbs
    g.execute(f"insert into {table} (id, status) values (1, {status})")
    assert any(e.startswith(f"{table}:") and "status" in e for e in run(g, f))


def test_foreign_workflow_run_refused(dbs):
    g, f = dbs
    g.execute("insert into action_run (id, repo_id, workflow_repo_id, status) values (1, 1, 2, 1)")
    assert any(e.startswith("action_run:") and "another repository" in e for e in run(g, f))


def test_scoped_run_refused(dbs):
    g, f = dbs
    g.execute("insert into action_run (id, repo_id, is_scoped_run, status) values (1, 1, true, 1)")
    assert any(e.startswith("action_run:") and "another repository" in e for e in run(g, f))


@pytest.mark.parametrize("stmt, side, needle", [
    ("update version set version = 342", "g", "Gitea database version is 342"),
    ("update version set version = 304", "f", "Forgejo version table is 304"),
    ("update forgejo_version set version = 43", "f", "forgejo_version is 43"),
    ("insert into forgejo_migration (id) values ('extra')", "f", "forgejo_migration has 40 rows"),
    ("delete from forgejo_migration where id = (select min(id) from forgejo_migration)", "f",
     "forgejo_migration has 38 rows"),
])
def test_version_stops(dbs, stmt, side, needle):
    g, f = dbs
    (g if side == "g" else f).execute(stmt)
    assert any(needle in e for e in run(g, f))


def test_reusable_workflow_refused(dbs):
    g, f = dbs
    g.execute("insert into action_run_job (id, run_id, status, is_reusable_caller) values (1, 1, 1, true)")
    assert any("reusable" in e for e in run(g, f))

def test_wrong_forgejo_sem_ver_refused(dbs):
    g, f = dbs
    f.execute("update forgejo_sem_ver set version = '15.0.0'")
    assert any("forgejo_sem_ver" in e for e in run(g, f))

def test_non_empty_forgejo_refused(dbs):
    g, f = dbs
    f.execute("insert into label (id, repo_id, name) values (1, 1, 'x')"); f.commit()
    assert any("not empty" in e for e in run(g, f))

def test_unruled_gitea_table_with_rows_refused(dbs):
    g, f = dbs
    g.execute("insert into issue_pin (id, repo_id, issue_id, is_pull, pin_order) values (1, 1, 1, false, 1)")
    assert any("issue_pin" in e for e in run(g, f))

def test_unruled_table_with_null_narrowing_refused(dbs):
    g, f = dbs      # delete_branch_after_merge: nullable in Gitea, NOT NULL in Forgejo; same column names
    g.execute("insert into pull_auto_merge (id, pull_id, doer_id, merge_style) values (1, 1, 1, 'merge')")
    assert any("pull_auto_merge" in e for e in run(g, f))

def test_long_tree_path_refused(dbs):
    g, f = dbs
    g.execute("insert into comment (id, type, tree_path) values (7, 21, repeat('a', 256)), (8, 21, repeat('a', 255))")
    errs = [e for e in run(g, f) if "tree_path" in e]
    assert len(errs) == 1 and "[7]" in errs[0]

def test_task_rows_refused(dbs):
    g, f = dbs
    g.execute("insert into task (id, type, status) values (1, 0, 0)")
    assert any(e.startswith("task:") for e in run(g, f))

def test_maven_legacy_name_refused(dbs):
    g, f = dbs
    g.execute("""insert into package (id, owner_id, type, name, lower_name) values
                 (1, 1, 'maven', 'org.x-lib', 'org.x-lib'), (2, 1, 'maven', 'org.x:lib', 'org.x:lib'),
                 (3, 1, 'generic', 'p-q', 'p-q')""")
    errs = [e for e in run(g, f) if "Maven" in e]
    assert len(errs) == 1 and "[1]" in errs[0]

def test_project_issue_null_ids_refused(dbs):
    g, f = dbs
    g.execute("""insert into project_issue (id, issue_id, project_id, project_board_id, sorting)
                 values (1, 1, 1, NULL, 0), (2, 1, 2, 1, 0)""")
    errs = [e for e in run(g, f) if e.startswith("project_issue:")]
    assert len(errs) == 1 and "[1]" in errs[0]
