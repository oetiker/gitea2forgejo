from g2f.fkorder import NULL_ON_MISSING, FKFilter, insert_order
from g2f.report import Report
from g2f.schema import FK, Column, Table


def t(name, cols, fks=()):
    return Table(name, {c: Column(c, "bigint", n, None) for c, n in cols}, set(), set(), list(fks))


S = {
    "user": t("user", [("id", False)]),
    "repository": t("repository", [("id", False)]),
    "access": t("access", [("id", False), ("user_id", True), ("repo_id", True)],
                [FK("access", "user_id", "user", "id"), FK("access", "repo_id", "repository", "id")]),
    "action_runner_token": t("action_runner_token", [("id", False), ("owner_id", True), ("repo_id", True)],
                             [FK("action_runner_token", "owner_id", "user", "id"),
                              FK("action_runner_token", "repo_id", "repository", "id")]),
}


def test_order_parents_first():
    order = insert_order(S)
    assert order.index("user") < order.index("access") and order.index("repository") < order.index("access")


def test_orphan_dropped():
    f = FKFilter(S)
    f.kept("user", 1)
    assert f.check("access", {"id": 1, "user_id": 2, "repo_id": None}) == "orphan: access.user_id refers to a missing user"


def test_zero_becomes_null():
    f = FKFilter(S)
    f.kept("repository", 5)
    row = {"id": 1, "owner_id": 0, "repo_id": 5}
    assert f.check("action_runner_token", row) is None
    assert row["owner_id"] is None


def test_tracked_time_of_deleted_user_kept_with_null_user():
    s = {**S, "issue": t("issue", [("id", False)]),
         "tracked_time": t("tracked_time", [("id", False), ("issue_id", True), ("user_id", True)],
                           [FK("tracked_time", "issue_id", "issue", "id"), FK("tracked_time", "user_id", "user", "id")])}
    r = Report()
    f = FKFilter(s, r)
    f.kept("issue", 1)
    row = {"id": 4, "issue_id": 1, "user_id": 99}
    assert f.check("tracked_time", row) is None and row["user_id"] is None  # Forgejo legacy migration v41
    orphan = {"id": 5, "issue_id": 2, "user_id": 99}
    assert f.check("tracked_time", orphan) == "orphan: tracked_time.issue_id refers to a missing issue"
    assert orphan["user_id"] == 99  # dropped rows are not rewritten
    assert r.col_drops == {("tracked_time", "user_id", NULL_ON_MISSING[("tracked_time", "user_id")]): [4]}
