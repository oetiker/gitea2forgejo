import stat
import json
from pathlib import Path

import psycopg
import pytest

from conftest import FIX
from g2f.cli import main
from g2f.context import load_ctx
from g2f import convert as convert_mod
from g2f.convert import ConvertError, convert, gitea_workflow_dirs, post_checks
from g2f.crypto import DecryptError, forgejo_decrypt
from g2f.preflight import VERSION_TABLES
from g2f.report import Report
from g2f.rules.base import RULES, Rule
from g2f.schema import load_schema
from g2f.workdir import WorkDir

pytestmark = pytest.mark.pg
V = json.loads((Path(__file__).parent / "fixtures" / "crypto_vectors.json").read_text())
SHA = "0123456789abcdef0123456789abcdef01234567"


def filled_tables(f):
    """Forgejo tables with rows, apart from the version bookkeeping."""
    return [t for t in sorted(load_schema(f)) if t not in VERSION_TABLES
            and f.execute(f'select count(*) as n from "{t}"').fetchone()["n"]]


def user(g, uid, name, restricted=False):
    g.execute("""insert into "user" (id, lower_name, name, email, passwd, avatar, avatar_email, visibility, is_restricted)
                 values (%s, %s, %s, '', '', '', '', 0, %s)""", (uid, name.lower(), name, restricted))


def seed(g, key):
    v = next(x for x in V["gitea"] if x["Key"] == key)
    user(g, 1, "OP")
    g.execute("""insert into repository (id, owner_id, owner_name, lower_name, name, is_private, default_wiki_branch, topics)
                 values (1, 1, 'OP', 'x', 'x', false, 'main', NULL)""")
    g.execute("insert into repo_unit (id, repo_id, type, config, anonymous_access_mode, everyone_access_mode) values (1, 1, 5, NULL, 0, 2)")
    g.execute("insert into repo_unit (id, repo_id, type, config, anonymous_access_mode, everyone_access_mode) values (2, 1, 3, NULL, 0, 0)")
    g.execute("insert into two_factor (id, uid, secret) values (1, 1, %s)", (v["Totp"],))
    g.execute("insert into access (id, user_id, repo_id, mode) values (1, 1, 1, 2), (2, 99, 1, 2)")
    return v


def run(scratch_pg, dbs, tmp_path, key="g2f-test-key-1", extra_ini=""):
    g, f = dbs
    ini = tmp_path / "app.ini"
    ini.write_text(f"[security]\nSECRET_KEY = {key}\n[repository.pull-request]\nDEFAULT_DELETE_BRANCH_AFTER_MERGE = true\n"
                   + extra_ini)
    gdsn = g.info.dsn + f" password={scratch_pg.password}"
    fdsn = f.info.dsn + f" password={scratch_pg.password}"
    return convert(gdsn, fdsn, ini, tmp_path / "repos", tmp_path)


def test_convert_minimal(scratch_pg, dbs, tmp_path):
    g, f = dbs
    v = seed(g, "g2f-test-key-1")
    report = run(scratch_pg, dbs, tmp_path)
    r = f.execute("select wiki_branch, topics from repository where id = 1").fetchone()
    assert r["wiki_branch"] == "main" and r["topics"] == []
    assert f.execute("select default_permissions from repo_unit where id = 1").fetchone()["default_permissions"] == 3
    pulls = json.loads(f.execute("select config from repo_unit where id = 2").fetchone()["config"])
    assert pulls["DefaultDeleteBranchAfterMerge"] is True and pulls["AllowMerge"] is True   # Gitea app.ini + defaults
    s = f.execute("select secret from two_factor where id = 1").fetchone()["secret"]
    assert forgejo_decrypt("g2f-test-key-1", "totp", "secret", 1, bytes(s)).decode() == v["Plain"]
    assert f.execute("select count(*) as n from access").fetchone()["n"] == 1        # orphan user 99 dropped
    assert "orphan" in report.to_markdown()
    assert f.execute("select nextval(pg_get_serial_sequence('repository', 'id')) as n").fetchone()["n"] == 2
    assert (tmp_path / "report.md").read_text() == report.to_markdown()


@pytest.mark.parametrize("typ", ["json", "jsonb"])
def test_convert_reads_json_typed_gitea_columns(scratch_pg, dbs, tmp_path, typ):
    # Databases created by older Gitea versions have json columns where Gitea 1.27.3 creates TEXT.
    g, f = dbs
    seed(g, "g2f-test-key-1")
    g.execute(f"alter table repository alter column topics type {typ} using topics::{typ}")
    g.execute("""update repository set topics = '["a"]' where id = 1""")
    run(scratch_pg, dbs, tmp_path)
    assert f.execute("select topics from repository where id = 1").fetchone()["topics"] == ["a"]


def test_convert_drops_legacy_u2f_registration_with_ids(scratch_pg, dbs, tmp_path):
    # Databases created before Gitea 1.16 keep u2f_registration; rows v210 could not convert stay behind.
    g, f = dbs
    seed(g, "g2f-test-key-1")
    g.execute("create table u2f_registration (id bigserial primary key, name varchar(255), user_id bigint, raw bytea)")
    g.execute("insert into u2f_registration (id, name, user_id) values (3, 'k', 1), (5, 'k2', 1)")
    report = run(scratch_pg, dbs, tmp_path)
    assert [ids for (t, _), ids in report.row_drops.items() if t == "u2f_registration"] == [[3, 5]]
    assert any("u2f_registration" in n for n in report.notes["Tables not carried over"])


def test_convert_twice_refuses(scratch_pg, dbs, tmp_path):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    run(scratch_pg, dbs, tmp_path)
    with pytest.raises(ConvertError, match="not empty"):
        run(scratch_pg, dbs, tmp_path)


def test_convert_rolls_back(scratch_pg, dbs, tmp_path):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    with pytest.raises(DecryptError):
        run(scratch_pg, dbs, tmp_path, key="wrong-key")                                # TOTP decrypt fails
    assert filled_tables(f) == []
    assert not (tmp_path / "report.md").exists()


def test_convert_force_private(scratch_pg, dbs, tmp_path):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    run(scratch_pg, dbs, tmp_path, extra_ini="[repository]\nFORCE_PRIVATE = true\n")
    assert f.execute("select default_permissions from repo_unit where id = 1").fetchone()["default_permissions"] == 0


def test_convert_extra_rows_and_sequence(scratch_pg, dbs, tmp_path):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    g.execute("""insert into issue (id, repo_id, "index", poster_id, is_pull) values (1, 1, 1, 1, true)""")
    g.execute("insert into pull_request (id, issue_id, base_repo_id, has_merged) values (1, 1, 1, true)")
    report = run(scratch_pg, dbs, tmp_path)
    assert [(r["user_id"], r["repo_id"]) for r in f.execute("select * from action_user").fetchall()] == [(1, 1)]
    assert report.counts["action_user (new)"] == (0, 1, 0)
    assert f.execute("select nextval(pg_get_serial_sequence('action_user', 'id')) as n").fetchone()["n"] == 2


def test_convert_unusable_repository_aborts(scratch_pg, dbs, tmp_path):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    g.execute("""insert into action_run (id, repo_id, commit_sha, "index", workflow_id, workflow_commit_sha, latest_attempt_id)
                 values (1, 1, %s, 1, 'ci.yml', '', 0)""", (SHA,))
    (tmp_path / "repos" / "op" / "x.git").mkdir(parents=True)                     # exists, but is no repository
    with pytest.raises(ConvertError, match="x.git"):
        run(scratch_pg, dbs, tmp_path)
    assert filled_tables(f) == []


def test_load_ctx_workflow_dir_fallback(dbs, tmp_path):
    g, _ = dbs
    user(g, 1, "OP")
    g.execute("""insert into repository (id, owner_id, owner_name, lower_name, name, is_private)
                 values (1, 1, 'OP', 'x', 'x', false)""")
    g.execute("""insert into action_run (id, repo_id, commit_sha, "index", workflow_id, workflow_commit_sha, latest_attempt_id)
                 values (1, 1, 'abc', 1, 'ci.yml', '', 0)""")                  # repository not on disk
    report = Report()
    ctx = load_ctx(g, "k", report, tmp_path / "repos", [".gitea/workflows", ".github/workflows"])
    assert ctx.workflow_dirs[("run", 1)] == ".gitea/workflows"
    assert report.col_drops[("action_run", "workflow_directory",
                             "workflow file not found in the repository; set to .gitea/workflows")] == [1]


def test_load_ctx_runs_jobs_artifacts(dbs, tmp_path):
    g, _ = dbs
    user(g, 1, "OP")
    g.execute("insert into repository (id, owner_id, lower_name, name) values (1, 1, 'x', 'x')")
    g.execute("""insert into action_run (id, repo_id, commit_sha, "index", workflow_id, latest_attempt_id)
                 values (7, 1, %s, 3, 'ci.yml', 0)""", (SHA,))
    g.execute("insert into action_run_job (id, run_id, task_id) values (11, 7, 0)")
    g.execute("""insert into action_artifact (id, run_id, run_attempt_id, artifact_name, artifact_path)
                 values (1, 7, 2, 'a', 'f'), (2, 7, 1, 'a', 'f'), (3, 7, 1, 'a', 'g')""")
    ctx = load_ctx(g, "k", Report(), tmp_path, [".gitea/workflows"])
    assert ctx.runs[7].repo_id == 1 and ctx.runs[7].commit_sha == SHA and ctx.runs[7].index == 3
    assert ctx.run_by_index == {(1, 3): 7}
    assert ctx.job_run == {11: 7} and ctx.fold.job_keep == {11: 11}
    assert ctx.artifact_keep == {1}                                              # newest attempt of name 'a' only


def test_load_ctx_project_issue_dups(dbs, tmp_path):
    g, _ = dbs
    g.execute("""insert into project_issue (id, issue_id, project_id, project_board_id, sorting)
                 values (1, 5, 1, 1, 0), (2, 5, 1, 2, 0), (3, 5, 1, 1, 0), (4, 6, 1, 1, 0)""")
    ctx = load_ctx(g, "k", Report(), tmp_path, [".gitea/workflows"])
    assert ctx.scratch["project_issue_dups"] == {2, 3}


def team(g, tid, authorize, members, units, all_repos=False, repos=(1,)):
    g.execute("insert into team (id, org_id, lower_name, name, authorize, includes_all_repositories) values (%s, 2, 't', 't', %s, %s)",
              (tid, authorize, all_repos))
    for uid in members:
        g.execute("insert into team_user (org_id, team_id, uid) values (2, %s, %s)", (tid, uid))
    for rid in repos:
        g.execute("insert into team_repo (org_id, team_id, repo_id) values (2, %s, %s)", (tid, rid))
    for typ, mode in units:
        g.execute("insert into team_unit (org_id, team_id, type, access_mode) values (2, %s, %s, %s)", (tid, typ, mode))


def test_load_ctx_team_unit_gaps(dbs, tmp_path):
    g, _ = dbs
    user(g, 1, "a")
    user(g, 2, "org")
    for rid in (1, 2):
        g.execute("insert into repository (id, owner_id, lower_name, name) values (%s, 2, %s, %s)", (rid, f"r{rid}", f"r{rid}"))
        for typ in (1, 5):
            g.execute("insert into repo_unit (repo_id, type, everyone_access_mode) values (%s, %s, 2)", (rid, typ))
    team(g, 1, 1, [1], [(1, 1), (5, 0)])                  # repo 1: code read, wiki none -> gap on wiki
    team(g, 2, 1, [], [])                                  # no members: no gap
    team(g, 3, 3, [1], [])                                 # admin team: no gap
    team(g, 4, 1, [1], [(1, 2), (5, 1)], all_repos=True, repos=())   # all repos, full read: no gap
    ctx = load_ctx(g, "k", Report(), tmp_path, [".gitea/workflows"])
    assert ctx.team_unit_gaps == {(1, 5)}
    team(g, 5, 1, [1], [(1, 1)], all_repos=True, repos=())            # all repos, no wiki: gaps on both repos
    ctx = load_ctx(g, "k", Report(), tmp_path, [".gitea/workflows"])
    assert ctx.team_unit_gaps == {(1, 5), (2, 5)}


def test_gitea_workflow_dirs():
    assert gitea_workflow_dirs({}) == [".gitea/workflows", ".github/workflows"]
    assert gitea_workflow_dirs({"actions": {"WORKFLOW_DIRS": ""}}) == [".gitea/workflows", ".github/workflows"]
    assert gitea_workflow_dirs({"actions": {"WORKFLOW_DIRS": r" .github/workflows/ , ,a\b"}}) == [".github/workflows", "a/b"]
    with pytest.raises(ConvertError, match="WORKFLOW_DIRS"):
        gitea_workflow_dirs({"actions": {"WORKFLOW_DIRS": " , ,"}})


def test_post_check_job_without_task(dbs):
    _, f = dbs
    assert post_checks(f, Report(), {}) == []
    f.execute("insert into action_run_job (id, run_id, task_id) values (1, 1, 5)")
    assert any("missing action_task" in e for e in post_checks(f, Report(), {}))


def test_post_check_task_without_job(dbs):
    _, f = dbs
    f.execute("insert into action_task (id, job_id) values (1, 7)")
    assert any("missing action_run_job" in e for e in post_checks(f, Report(), {}))


def test_post_check_counts(dbs):
    _, f = dbs
    f.execute("insert into repo_unit (id, repo_id, type) values (1, 1, 1)")
    r = Report()
    r.count("repo_unit", 3, 1, 2)
    r.drop_row("repo_unit", 2, "repository does not exist")
    r.skip_row("repo_unit", 3, "nothing lost")
    assert post_checks(f, r, {"repo_unit": ["repo_unit"]}) == []
    r.count("repo_unit", 4, 1, 3)                                       # one row neither copied nor reported
    assert any("report accounts for 2" in e for e in post_checks(f, r, {"repo_unit": ["repo_unit"]}))
    r.count("repo_unit", 3, 2, 1)                                       # Forgejo holds fewer rows than copied
    assert any("1 rows in Forgejo, but 2 rows were copied" in e for e in post_checks(f, r, {"repo_unit": ["repo_unit"]}))
    r.count("repo_unit", 3, 1, 2)
    r.count("repo_unit (new)", 0, 1, 0)                                 # generated rows count for their table
    assert any("but 2 rows were copied" in e for e in post_checks(f, r, {"repo_unit": ["repo_unit"]}))


def test_convert_lost_row_fails_check(scratch_pg, dbs, tmp_path, monkeypatch):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    copy = convert_mod._copy
    monkeypatch.setattr(convert_mod, "_copy", lambda fc, t, rows: copy(fc, t, rows[:-1] if t == "repo_unit" else rows))
    with pytest.raises(ConvertError, match="repo_unit: 1 rows in Forgejo, but 2 rows were copied"):
        run(scratch_pg, dbs, tmp_path)
    assert filled_tables(f) == []


def test_convert_unreported_drop_fails_check(scratch_pg, dbs, tmp_path, monkeypatch):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    monkeypatch.setattr(RULES["two_factor"], "transform", lambda row, ctx: None)
    with pytest.raises(ConvertError, match="two_factor: 1 rows were not copied, but the report accounts for 0"):
        run(scratch_pg, dbs, tmp_path)
    assert filled_tables(f) == []


def test_convert_rule_for_missing_target_stops(scratch_pg, dbs, tmp_path, monkeypatch):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    monkeypatch.setitem(RULES, "access", Rule("access", target="no_such_table"))
    with pytest.raises(ConvertError, match="names Forgejo table no_such_table"):
        run(scratch_pg, dbs, tmp_path)


LEAK = "leak-me@example.org"


def test_database_error_hides_row_values(scratch_pg, dbs, tmp_path, monkeypatch):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    g.execute('update "user" set email = %s', (LEAK,))
    real = convert_mod.convert_row

    def null_name(rule, row, *a):
        new = real(rule, row, *a)
        return {**new, "lower_name": None} if rule.source == "user" else new
    monkeypatch.setattr(convert_mod, "convert_row", null_name)       # NOT NULL violation in the COPY of "user"
    with pytest.raises(ConvertError) as e:
        run(scratch_pg, dbs, tmp_path)
    msg = str(e.value)
    assert LEAK not in msg and "23502" in msg and "copying user into user" in msg and "column lower_name" in msg
    assert e.value.__suppress_context__ and LEAK in str(e.value.__context__)     # psycopg itself quotes the row
    assert filled_tables(f) == []


def test_cli_failure_prints_one_clean_line(scratch_pg, dbs, tmp_path, monkeypatch, capsys):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    g.execute('update "user" set email = %s', (LEAK,))
    real = convert_mod.convert_row
    monkeypatch.setattr(convert_mod, "convert_row", lambda rule, row, *a: (
        {**real(rule, row, *a), "lower_name": None} if rule.source == "user" else real(rule, row, *a)))
    dsn = {"gitea": g.info.dsn + f" password={scratch_pg.password}",
           "forgejo": f.info.dsn + f" password={scratch_pg.password}"}
    monkeypatch.setattr("g2f.prepare.pg_from_state", lambda work: type("PG", (), {"dsn": staticmethod(dsn.get)})())
    ini = tmp_path / "app.ini"
    ini.write_text("[security]\nSECRET_KEY = g2f-test-key-1\n")
    work = tmp_path / "work"
    assert main(["--work", str(work), "convert", "--app-ini", str(ini), "--repo-root", str(tmp_path / "repos")]) == 1
    out = capsys.readouterr()
    assert LEAK not in out.out + out.err and "Traceback" not in out.err
    assert out.err.startswith("g2f convert failed, nothing was committed") and out.err.count("\n") == 1
    assert not (work / "report.md").exists() and not (work / "forgejo.pgdump").exists()


def test_failed_convert_leaves_no_outputs_and_moves_stale_ones(scratch_pg, dbs, tmp_path):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    (tmp_path / "report.md").write_text("old report")
    (tmp_path / "forgejo.pgdump").write_text("old dump")
    with pytest.raises(DecryptError):
        run(scratch_pg, dbs, tmp_path, key="wrong-key")
    assert not (tmp_path / "report.md").exists() and not (tmp_path / "forgejo.pgdump").exists()
    stale = sorted(p.name for p in tmp_path.glob("*.stale-*"))
    assert [n.split(".stale-")[0] for n in stale] == ["forgejo.pgdump", "report.md"]
    assert (tmp_path / stale[1]).read_text() == "old report"


def test_report_file_is_written_before_commit(scratch_pg, dbs, tmp_path, monkeypatch):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    monkeypatch.setattr(convert_mod, "REPORT_TMP", "missing-dir/report.md.tmp")   # the report cannot be written
    with pytest.raises(FileNotFoundError):
        run(scratch_pg, dbs, tmp_path)
    assert filled_tables(f) == [] and not (tmp_path / "report.md").exists()


def test_convert_post_check_failure_rolls_back(scratch_pg, dbs, tmp_path, monkeypatch):
    g, f = dbs
    seed(g, "g2f-test-key-1")
    monkeypatch.setattr("g2f.convert.post_checks", lambda *a: ["forced failure"])
    with pytest.raises(ConvertError, match="forced failure"):
        run(scratch_pg, dbs, tmp_path)
    assert filled_tables(f) == []


def test_cli_convert_writes_report_and_dump(scratch_pg, forgejo_template, tmp_path):
    scratch_pg.create_db("gitea")
    scratch_pg.exec(["psql", "-q", "-v", "ON_ERROR_STOP=1", "-U", scratch_pg.user, "-d", "gitea"],
                    stdin_path=FIX / "gitea-1.27.3-schema.sql")
    scratch_pg.create_db("forgejo", template=forgejo_template)
    with psycopg.connect(scratch_pg.dsn("gitea"), autocommit=True) as g:
        seed(g, "g2f-test-key-1")
    work = WorkDir(tmp_path / "work")
    work.save_state({"container": scratch_pg.name, "port": scratch_pg.port, "image": scratch_pg.image,
                     "password": scratch_pg.password})
    ini = tmp_path / "app.ini"
    ini.write_text("[security]\nSECRET_KEY = g2f-test-key-1\n")
    assert main(["--work", str(work.path), "convert", "--app-ini", str(ini), "--repo-root", str(tmp_path / "repos")]) == 0
    assert "## Rows per table" in (work.path / "report.md").read_text()
    assert (work.path / "forgejo.pgdump").read_bytes().startswith(b"PGDMP")
    assert stat.S_IMODE((work.path / "forgejo.pgdump").stat().st_mode) == 0o600
    assert not list(work.path.glob("*.tmp"))
