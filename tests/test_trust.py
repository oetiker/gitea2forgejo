import pytest
from g2f.report import Report
from g2f.rules.base import Ctx, EXTRA_ROWS
from g2f.rules.trust import action_user_rows

pytestmark = pytest.mark.pg


def ctx():
    return Ctx(secret_key="k", report=Report())


def seed(g, prs, runs=()):
    """User 1 and repository 1; prs are (issue_id, poster_id, is_pull, has_merged); runs are (id, trigger_user_id, approved_by)."""
    g.execute("""INSERT INTO "user" (id, lower_name, name, email, passwd, avatar, avatar_email)
                 VALUES (1, 'a', 'a', 'a@x', 'p', '', '')""")
    g.execute("INSERT INTO repository (id, owner_id, lower_name, name) VALUES (1, 1, 'r', 'r')")
    for iid, poster, is_pull, merged in prs:
        g.execute('INSERT INTO issue (id, repo_id, "index", poster_id, is_pull) VALUES (%s, 1, %s, %s, %s)',
                  (iid, iid, poster, is_pull))
        g.execute("INSERT INTO pull_request (id, issue_id, has_merged) VALUES (%s, %s, %s)", (iid, iid, merged))
    for rid, trigger, approved in runs:
        g.execute('INSERT INTO action_run (id, repo_id, trigger_user_id, approved_by, "index") VALUES (%s, 1, %s, %s, %s)',
                  (rid, trigger, approved, rid))


def test_registered():
    assert action_user_rows in EXTRA_ROWS


def test_merged_pr_poster_trusted(dbs):
    g, _ = dbs
    seed(g, [(1, 1, True, True)])
    out = list(action_user_rows(ctx(), g))
    assert len(out) == 1 and out[0][0] == "action_user"
    assert {k: v for k, v in out[0][1].items() if k != "last_access"} == \
        {"user_id": 1, "repo_id": 1, "trusted_with_pull_requests": True}
    assert out[0][1]["last_access"] > 0


def test_approved_run_without_merged_pr_gives_no_row(dbs):
    g, _ = dbs
    seed(g, [(1, 1, True, False)], runs=[(1, 1, 2)])
    assert list(action_user_rows(ctx(), g)) == []


def test_issue_with_merged_flag_but_not_a_pull_gives_no_row(dbs):
    g, _ = dbs
    seed(g, [(1, 1, False, True)])
    assert list(action_user_rows(ctx(), g)) == []


def test_one_row_per_user_and_repo(dbs):
    g, _ = dbs
    seed(g, [(1, 1, True, True), (2, 1, True, True)])
    assert len(list(action_user_rows(ctx(), g))) == 1


def test_missing_poster_skipped(dbs):
    g, _ = dbs
    seed(g, [(1, 1, True, True), (2, 77, True, True), (3, 0, True, True)])
    assert [r["user_id"] for _, r in action_user_rows(ctx(), g)] == [1]
