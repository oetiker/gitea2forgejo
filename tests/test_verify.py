import httpx
import psycopg
import pytest

from g2f.db import rows
from g2f.verify import PAGE, VerifyError, _SignInRequired, _fetch, _run_link_path, compare_instances, crosscheck_bytea, status_links


def world(**over):
    """A small instance as API data: path -> payload (a callable gets the request and returns the payload)."""
    d = {
        "/api/v1/admin/users": [{"login": "a"}, {"login": "b"}],
        "/api/v1/admin/orgs": [{"username": "o"}],
        "/api/v1/orgs/o/teams": [{"id": 7, "name": "Owners"}],
        "/api/v1/teams/7/members": [{"login": "a"}],
        "/api/v1/repos/search": {"data": [{"full_name": "o/r", "open_issues_count": 2, "open_pr_counter": 1, "internal_tracker": {"x": 1}, "has_releases": True, "has_actions": True, "has_issues": True, "has_pull_requests": True}]},
        "/api/v1/repos/o/r/releases": [{"id": 1}],
        "/api/v1/repos/o/r/labels": [{"name": "bug"}],
        "/api/v1/repos/o/r/collaborators": [{"login": "b"}],
        "/api/v1/repos/o/r/collaborators/a/permission": {"permission": "admin"},
        "/api/v1/repos/o/r/collaborators/b/permission": {"permission": "write"},
        "/api/v1/repos/o/r/issues": lambda req: ([{"number": 1}] if req.url.params["type"] == "issues"
                                                  else [{"number": 2}]),
        "/api/v1/repos/o/r/issues/1/comments": [{"id": 1}, {"id": 2}],
        "/api/v1/repos/o/r/issues/2/comments": [{"id": 3}],
        "/api/v1/repos/o/r/actions/runs": {"total_count": 4, "workflow_runs": []},
    }
    d.update(over)
    return d


def client(data, cap=PAGE):
    """A server like the real ones: lists are cut at the page size (cap, [api] MAX_RESPONSE_ITEMS) and carry
    X-Total-Count; the issue comments endpoint ignores page and limit."""
    def handler(req):
        body = data.get(req.url.path)
        if body is None:
            return httpx.Response(404, json={})
        if callable(body):
            body = body(req)
        if isinstance(body, httpx.Response):
            return body
        headers = {}
        key = body["data"] if isinstance(body, dict) and "data" in body else body
        if isinstance(key, list) and not req.url.path.endswith("/comments"):
            limit, page = min(int(req.url.params["limit"]), cap), int(req.url.params["page"])
            headers["X-Total-Count"] = str(len(key))
            window = key[(page - 1) * limit: page * limit]
            body = {"data": window} if isinstance(body, dict) else window
        return httpx.Response(200, json=body, headers=headers)
    return httpx.Client(base_url="http://x", transport=httpx.MockTransport(handler))


def differs(name, **over):
    out = compare_instances(client(world()), client(world(**over)))
    assert [line.split(":")[0] for line in out] == [name], out


def test_equal():
    assert compare_instances(client(world()), client(world())) == []


def test_users():
    differs("users", **{"/api/v1/admin/users": [{"login": "a"}]})


def test_users_are_paged():
    many = [{"login": f"u{i}"} for i in range(120)]
    assert compare_instances(client(world(**{"/api/v1/admin/users": many})),
                             client(world(**{"/api/v1/admin/users": many}))) == []
    out = compare_instances(client(world(**{"/api/v1/admin/users": many})),
                            client(world(**{"/api/v1/admin/users": many[:-1]})))
    assert "u119" in out[0]       # the last page is compared too


def test_server_cap_below_page_size_is_followed():
    many = [{"login": f"u{i}"} for i in range(100)]
    g = client(world(**{"/api/v1/admin/users": many}), cap=30)
    f = client(world(**{"/api/v1/admin/users": many[:-1]}), cap=30)
    out = compare_instances(g, f)
    assert len(out) == 1 and "u99" in out[0]


def test_missing_total_count_is_a_difference_not_a_stop():
    users = [{"login": f"u{i}"} for i in range(120)]
    plain = world(**{"/api/v1/admin/users": users})

    def no_header(req):
        r = client(plain).get(req.url.path, params=dict(req.url.params))
        return httpx.Response(200, json=r.json())          # same body, no X-Total-Count
    f = httpx.Client(base_url="http://x", transport=httpx.MockTransport(
        lambda r: no_header(r) if r.url.path == "/api/v1/admin/users" else client(world())._transport.handle_request(r)))
    out = compare_instances(client(plain), f)
    assert [x for x in out if "no X-Total-Count" in x] == ["x/api/v1/admin/users: the server sent no X-Total-Count header"]
    assert any(x.startswith("users:") for x in out) is False      # all 120 users were still read


def test_wrong_total_count_is_a_difference_not_a_stop():
    def lying(req):
        return httpx.Response(200, json=[{"login": "a"}] if req.url.params["page"] == "1" else [],
                              headers={"X-Total-Count": "5"})
    f = httpx.Client(base_url="http://x", transport=httpx.MockTransport(
        lambda r: lying(r) if r.url.path == "/api/v1/admin/users" else client(world())._transport.handle_request(r)))
    out = compare_instances(client(world(**{"/api/v1/admin/users": [{"login": "a"}]})), f)
    assert out == ["x/api/v1/admin/users: 1 items read, X-Total-Count says 5"]


def test_team_member_counter_is_not_trusted():
    # the header of /teams/{id}/members is the cached team.num_members
    def members(req):
        return httpx.Response(200, json=[{"login": "a"}] if req.url.params["page"] == "1" else [],
                              headers={"X-Total-Count": "9"})
    for side in (0, 1):
        handlers = [client(world()), client(world())]
        handlers[side] = httpx.Client(base_url="http://x", transport=httpx.MockTransport(
            lambda r: members(r) if r.url.path == "/api/v1/teams/7/members"
            else client(world())._transport.handle_request(r)))
        assert compare_instances(*handlers) == []


def test_repositories_are_listed_in_id_order():
    seen = []

    def search(req):
        seen.append(req.url.params.get("sort"))
        return {"data": []}
    compare_instances(client(world(**{"/api/v1/repos/search": search})), client(world()))
    assert seen[0] == "id"


def test_organisations():
    differs("organisations", **{"/api/v1/admin/orgs": [{"username": "o"}, {"username": "p"}]})


def test_teams():
    differs("teams", **{"/api/v1/orgs/o/teams": [{"id": 7, "name": "Owners"}, {"id": 8, "name": "Dev"}],
                        "/api/v1/teams/8/members": []})


def test_team_members():
    differs("team members", **{"/api/v1/teams/7/members": [{"login": "a"}, {"login": "b"}]})


def test_repositories():
    differs("repositories", **{"/api/v1/repos/search": {"data": []}})


def test_open_issue_count():
    differs("open issue counts", **{"/api/v1/repos/search": {"data": [
        {"full_name": "o/r", "open_issues_count": 3, "open_pr_counter": 1, "internal_tracker": {"x": 1}, "has_releases": True, "has_actions": True, "has_issues": True, "has_pull_requests": True}]}})


def test_open_pr_count():
    differs("open pull request counts", **{"/api/v1/repos/search": {"data": [
        {"full_name": "o/r", "open_issues_count": 2, "open_pr_counter": 0, "internal_tracker": {"x": 1}, "has_releases": True, "has_actions": True, "has_issues": True, "has_pull_requests": True}]}})


def test_releases():
    differs("releases", **{"/api/v1/repos/o/r/releases": []})


def test_labels():
    differs("labels", **{"/api/v1/repos/o/r/labels": [{"name": "bug"}, {"name": "ui"}]})


def test_collaborator_permission():
    differs("repository permissions", **{"/api/v1/repos/o/r/collaborators/b/permission": {"permission": "read"}})


def test_permission_of_a_user_who_is_not_a_collaborator():
    # "a" owns the repository through a team, so the collaborator list does not name them
    out = compare_instances(client(world()),
                            client(world(**{"/api/v1/repos/o/r/collaborators/a/permission": {"permission": "write"}})))
    assert [x.split(":")[0] for x in out] == ["repository permissions"] and "a" in out[0]


def test_permission_answered_404_on_both_sides_is_not_a_difference():
    gone = {"/api/v1/repos/o/r/collaborators/a/permission": httpx.Response(404, json={})}
    assert compare_instances(client(world(**gone)), client(world(**gone))) == []
    differs("repository permissions", **gone)


def test_collaborators():
    differs("collaborators", **{"/api/v1/repos/o/r/collaborators": []})


def test_issue_comments():
    differs("issue and pull request comments", **{"/api/v1/repos/o/r/issues/1/comments": [{"id": 1}]})


def test_many_comments_are_counted_once():
    many = [{"id": i} for i in range(130)]
    out = compare_instances(client(world(**{"/api/v1/repos/o/r/issues/1/comments": many})),
                            client(world(**{"/api/v1/repos/o/r/issues/1/comments": many[:-1]})))
    assert [x.split(":")[0] for x in out] == ["issue and pull request comments"]


def test_pull_request_comments():
    differs("issue and pull request comments", **{"/api/v1/repos/o/r/issues/2/comments": []})


def test_actions_runs():
    differs("Actions runs", **{"/api/v1/repos/o/r/actions/runs": {"total_count": 5, "workflow_runs": []}})


def repo_data(**flags):
    r = {"full_name": "o/r", "open_issues_count": 2, "open_pr_counter": 1, "internal_tracker": {"x": 1},
         "has_releases": True, "has_actions": True, "has_issues": True, "has_pull_requests": True}
    r.update(flags)
    return {"/api/v1/repos/search": {"data": [r]}}


def test_disabled_units_are_not_compared():
    # Gitea answers an admin for a disabled unit, Forgejo answers 404: no false difference, one note each
    forgejo_data = world(**repo_data(has_releases=False, has_actions=False))
    del forgejo_data["/api/v1/repos/o/r/actions/runs"], forgejo_data["/api/v1/repos/o/r/releases"]
    notes = []
    assert compare_instances(client(world()), client(forgejo_data), notes) == []
    assert notes == ["not compared (unit disabled): Actions runs o/r", "not compared (unit disabled): releases o/r"]


def test_labels_are_compared_whatever_the_units():
    off = repo_data(has_issues=False, has_pull_requests=False, internal_tracker=None)
    g, f = world(**off), world(**off, **{"/api/v1/repos/o/r/labels": []})
    out = compare_instances(client(g), client(f), [])
    assert [x.split(":")[0] for x in out] == ["labels"]


@pytest.mark.parametrize("flags, skipped", [
    ({"has_pull_requests": False}, ["pulls o/r"]),
    ({"internal_tracker": None}, ["issues o/r"]),                    # external tracker
    ({"mirror": True}, ["pulls o/r"]),
    ({"empty": True}, ["pulls o/r"]),
])
def test_issue_kinds_are_decided_one_by_one(flags, skipped):
    data = world(**repo_data(**flags))
    kind = skipped[0].split()[0]
    data["/api/v1/repos/o/r/issues"] = lambda req: (
        httpx.Response(404) if req.url.params["type"] == kind
        else ([{"number": 1}] if kind == "pulls" else [{"number": 2}]))
    notes = []
    other = world(**repo_data(**flags))
    other["/api/v1/repos/o/r/issues"] = data["/api/v1/repos/o/r/issues"]
    assert compare_instances(client(data), client(other), notes) == []
    assert notes == [f"not compared (unit disabled): {skipped[0]}"]


def test_404_on_both_sides_is_a_note_and_on_one_side_a_difference():
    def issues(pulls_404):
        return lambda req: (httpx.Response(404) if pulls_404 and req.url.params["type"] == "pulls"
                            else [{"number": 1 if req.url.params["type"] == "issues" else 2}])
    both = world(**{"/api/v1/repos/o/r/issues": issues(True)})
    notes = []
    assert compare_instances(client(both), client(both), notes) == []
    assert notes == ["not compared (list answered 404 on both): pulls o/r"]
    out = compare_instances(client(world(**{"/api/v1/repos/o/r/issues": issues(False)})), client(both))
    assert "issue and pull request comments: pulls list of o/r answered 404 only in Forgejo" in out


def test_http_error_propagates():
    bad = world()
    del bad["/api/v1/admin/users"]
    with pytest.raises(httpx.HTTPStatusError):
        compare_instances(client(world()), client(bad))


# --- run link shape ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url, root, path", [
    ("/o/r/actions/runs/3", None, "/o/r/actions/runs/3"),
    ("/o/r/actions/runs/3/jobs/1/attempt/2?x=1", None, "/o/r/actions/runs/3/jobs/1/attempt/2"),
    ("https://git.example/o/r/actions/runs/3", None, None),
    ("https://git.example/o/r/actions/runs/3", "https://git.example/", "/o/r/actions/runs/3"),
    ("https://GIT.example/o/r/actions/runs/3#x", "https://git.example", "/o/r/actions/runs/3"),
    ("https://git.example/sub/o/r/actions/runs/3", "https://git.example/sub/", "/o/r/actions/runs/3"),
    ("https://ci.example/o/r/actions/runs/3", "https://git.example", None),
    ("https://git.example:443/o/r/actions/runs/3", "https://git.example", "/o/r/actions/runs/3"),
    ("https://git.example:8443/o/r/actions/runs/3", "https://git.example", None),
    ("https://u:p@git.example/o/r/actions/runs/3", "https://git.example", "/o/r/actions/runs/3"),
    ("https://ci.example/build/1", "https://git.example", None),
    ("/o/r/actions/runs/3/logs", None, None),
    ("", None, None),
])
def test_run_link_path(url, root, path):
    assert _run_link_path(url, root) == path


# --- status links against the converted database ------------------------------------------------------------------

def forgejo(codes, calls=None):
    def handler(req):
        if calls is not None:
            calls.append((req.url.path, req.headers.get("Authorization")))
        code = codes.get(req.url.path, 200)
        if isinstance(code, str):
            return httpx.Response(307, headers={"Location": f"https://forgejo.example{code}?q=1"})
        return httpx.Response(code)
    return httpx.Client(base_url="http://x", headers={"Authorization": "token SECRET"},
                        transport=httpx.MockTransport(handler))


def seed(fc, urls):
    fc.execute("insert into \"user\" (id, lower_name, name, email, passwd, visibility, type, avatar, avatar_email) "
               "values (1, 'o', 'o', 'o@x', '', 0, 0, '', ''), (2, 'lim', 'lim', 'l@x', '', 1, 0, '', '')")
    for i, (name, private, owner) in enumerate((("r", False, 1), ("priv", True, 1), ("limrepo", False, 2)), start=1):
        fc.execute("insert into repository (id, owner_id, owner_name, lower_name, name, is_private, topics) "
                   "values (%s, %s, %s, %s, %s, %s, '[]')", (i, owner, "o" if owner == 1 else "lim", name, name, private))
        fc.execute('insert into action_run (id, repo_id, "index", workflow_id, commit_sha) '
                   "values (%s, %s, 3, 'w', 'sha')", (i, i))
        fc.execute("insert into action_run_job (id, run_id, repo_id, attempt) values (%s, %s, %s, 2), (%s, %s, %s, 0)",
                   (i * 10, i, i, i * 10 + 1, i, i))
        fc.execute("insert into action_task (id, job_id, attempt) values (%s, %s, 1)", (i, i * 10 + 1))
    for n, url in enumerate(urls, start=1):
        fc.execute("insert into commit_status (id, index, repo_id, state, sha, target_url, context) "
                   "values (%s, %s, 1, 'success', 'sha', %s, 'c')", (n, n, url))
    fc.commit()


@pytest.mark.pg
def test_status_links(dbs, scratch_pg):
    _, fc = dbs
    urls = ["/o/r/actions/runs/3", "/o/r/actions/runs/3", "/o/r/actions/runs/3/jobs/1/attempt/1",
            "/o/r/actions/runs/3/jobs/0/attempt/2",           # attempt of the job row itself
            "/o/r/actions/runs/3/jobs/5",                     # job index out of range
            "/o/r/actions/runs/3/jobs/0/attempt/9",
            "/o/r/actions/runs/9",
            "/o/gone/actions/runs/3",
            "/o/priv/actions/runs/3/jobs/1/attempt/1",        # private: database only
            "/o/priv/actions/runs/4",
            "/lim/limrepo/actions/runs/3",                    # owner not public: database only
            "https://elsewhere.example/o/r/actions/runs/3",
            "https://git.example/o/r/actions/runs/3?secret=1",
            "https://ci.example/other/1", "", "/o/r/actions/runs/3/odd"]
    seed(fc, urls)
    dsn = scratch_pg.dsn(fc.info.dbname)
    calls, notes = [], []
    out = status_links(dsn, forgejo({"/o/r/actions/runs/3/jobs/1/attempt/1": 404}, calls),
                       "https://git.example/", notes)
    assert out == [
        "status link /o/gone/actions/runs/3: repository not found (1 statuses)",
        "status link /o/priv/actions/runs/4: run not found (1 statuses)",
        "status link /o/r/actions/runs/3/jobs/0/attempt/9: attempt not found (1 statuses)",
        "status link /o/r/actions/runs/3/jobs/1/attempt/1: HTTP 404 (1 statuses)",
        "status link /o/r/actions/runs/3/jobs/5: job index out of range (1 statuses)",
        "status link /o/r/actions/runs/9: run not found (1 statuses)",
    ]
    # the repeated link is fetched once; private and limited-visibility repositories are not fetched
    assert sorted(p for p, _ in calls) == ["/o/r/actions/runs/3", "/o/r/actions/runs/3/jobs/0/attempt/2",
                                           "/o/r/actions/runs/3/jobs/1/attempt/1"]
    assert all(a is None for _, a in calls)               # no token on web routes
    assert notes == ["status links checked: 10 paths, 12 statuses", "status links not checked: 4"]
    assert all("secret" not in line and "SECRET" not in line for line in out + notes)


@pytest.mark.pg
def test_status_links_follow_renames(dbs, scratch_pg):
    _, fc = dbs
    seed(fc, ["/oldo/r/actions/runs/3", "/o/oldr/actions/runs/3/jobs/0", "/o/never/actions/runs/3"])
    fc.execute("insert into user_redirect (id, lower_name, redirect_user_id) values (1, 'oldo', 1)")
    fc.execute("insert into repo_redirect (id, owner_id, lower_name, redirect_repo_id) values (1, 1, 'oldr', 1)")
    fc.commit()
    notes = []
    out = status_links(scratch_pg.dsn(fc.info.dbname), forgejo({}), None, notes)
    assert out == ["status link /o/never/actions/runs/3: repository not found (1 statuses)"]
    assert "status links resolved through a renamed owner or repository: 2 paths" in notes


@pytest.mark.pg
def test_sign_in_redirect_skips_the_http_pass(dbs, scratch_pg):
    _, fc = dbs
    seed(fc, ["/o/r/actions/runs/3", "/o/r/actions/runs/3/jobs/0", "/o/r/actions/runs/9"])
    calls, notes = [], []
    c = forgejo({"/o/r/actions/runs/3": "/user/login", "/o/r/actions/runs/3/jobs/0": "/user/login"}, calls)
    out = status_links(scratch_pg.dsn(fc.info.dbname), c, None, notes)
    assert out == ["status link /o/r/actions/runs/9: run not found (1 statuses)"]     # database check stands alone
    assert len(calls) == 1                                                            # no fetch after the first redirect
    assert any("requires a sign-in" in n for n in notes)


def test_fetch_follows_redirects_on_the_given_host():
    calls = []
    c = forgejo({"/o/r/actions/runs/3": "/o/r/actions/runs/3/jobs/0/attempt/1"}, calls)
    assert _fetch(c, "/o/r/actions/runs/3") is None
    assert [p for p, _ in calls] == ["/o/r/actions/runs/3", "/o/r/actions/runs/3/jobs/0/attempt/1"]   # no query kept


def test_fetch_reports_sign_in_redirect_and_loops():
    with pytest.raises(_SignInRequired):
        _fetch(forgejo({"/a/b/actions/runs/1": "/user/login"}), "/a/b/actions/runs/1")
    assert _fetch(forgejo({"/a": "/a"}), "/a") == "too many redirects"
    assert _fetch(forgejo({"/a": 500}), "/a") == "HTTP 500"


# --- bytea cross-check -----------------------------------------------------------------------------------------------

TABLES = """
create table webauthn_credential (id bigint primary key, credential_id bytea, public_key bytea);
create table action_run_job (id bigint primary key, workflow_payload bytea);
create table action_task (id bigint primary key, log_indexes bytea);
"""


@pytest.mark.pg
def test_crosscheck_bytea(scratch_pg, tmp_path, request):
    scratch_pg.create_db("x_pgdump")
    request.addfinalizer(lambda: scratch_pg.exec(["dropdb", "-U", scratch_pg.user, "x_pgdump"]))
    xorm = tmp_path / "gitea-db.sql"
    rest = ("insert into webauthn_credential values (1, '\\x0102', '\\x03'), (2, '\\x04', '\\x05');"
            "insert into action_run_job values (1, '\\x0a0b');")
    xorm.write_text(TABLES + rest + "insert into action_task values (1, '\\x00ff');")
    with psycopg.connect(scratch_pg.dsn("x_pgdump"), autocommit=True) as c:
        c.execute(TABLES + rest + "insert into action_task values (1, '\\x00fe');")      # one byte differs
    out = crosscheck_bytea(scratch_pg, xorm, gitea_db="x_pgdump")
    assert len(out) == 1 and out[0].startswith("bytea action_task.log_indexes: pg_dump (1, '")
    with psycopg.connect(scratch_pg.dsn("postgres"), autocommit=True) as c:      # the temporary database is gone
        assert not rows(c, "select 1 from pg_database where datname = 'gitea_xorm'")


@pytest.mark.pg
def test_crosscheck_bytea_refuses_existing_database(scratch_pg, tmp_path):
    scratch_pg.create_db("gitea_xorm")
    try:
        assert "already" in crosscheck_bytea(scratch_pg, tmp_path / "x.sql")[0]
    finally:
        scratch_pg.exec(["dropdb", "-U", scratch_pg.user, "gitea_xorm"])


@pytest.mark.pg
def test_crosscheck_bytea_reports_unreadable_columns_even_when_both_sides_fail(scratch_pg, tmp_path):
    xorm = tmp_path / "gitea-db.sql"
    xorm.write_text("create table unrelated (id bigint);")          # none of the three tables exists
    scratch_pg.create_db("x_empty")
    try:
        out = crosscheck_bytea(scratch_pg, xorm, gitea_db="x_empty")
    finally:
        scratch_pg.exec(["dropdb", "-U", scratch_pg.user, "x_empty"])
    assert len(out) == 4 and all("cannot read" in line for line in out)
