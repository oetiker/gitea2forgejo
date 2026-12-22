"""Compare the running Gitea and Forgejo through the API, and check the converted commit status links."""
import re
import subprocess
import sys
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
import psycopg

from g2f.db import dicts, rows
from g2f.rules.status import ANY_RUN_LINK
from g2f.scratchpg import ScratchPG

PAGE = 50   # [api] MAX_RESPONSE_ITEMS defaults to 50 in both; a larger limit is silently capped

# Both servers expose these paths with the same response shape (checked in the v1.27.3 and v16.0.5 sources);
# {repo} is "owner/name".
CHECKS = [
    ("users", "/api/v1/admin/users"),
    ("organisations", "/api/v1/admin/orgs"),
    ("teams", "/api/v1/orgs/{org}/teams"),
    ("team members", "/api/v1/teams/{id}/members"),
    ("repositories", "/api/v1/repos/search"),
    ("releases", "/api/v1/repos/{repo}/releases"),
    ("labels", "/api/v1/repos/{repo}/labels"),
    ("collaborators", "/api/v1/repos/{repo}/collaborators"),
    ("repository permissions", "/api/v1/repos/{repo}/collaborators/{user}/permission"),
    ("issues", "/api/v1/repos/{repo}/issues"),
    ("issue comments", "/api/v1/repos/{repo}/issues/{number}/comments"),
    ("actions runs", "/api/v1/repos/{repo}/actions/runs"),
]
_PATH = dict(CHECKS)


class VerifyError(Exception):
    """A server answer that cannot be compared; the message holds paths and counts only."""


# Collects count problems of paged endpoints while compare_instances runs; they are differences, never a stop.
_PROBLEMS: ContextVar[list[str] | None] = ContextVar("verify_problems", default=None)


def _pages(c: httpx.Client, path: str, key: str | None = None, params: dict | None = None,
           trust_total: bool = True):
    """All items of a paged list endpoint. The server may cap limit below PAGE ([api] MAX_RESPONSE_ITEMS), so the
    loop runs until X-Total-Count items were read, and not until a short page. A missing or wrong header is
    reported as a problem. trust_total=False (team members: the header is a cached counter) pages until an empty
    page and does not read the header."""
    got, total, page = 0, None, 1
    while trust_total is False or total is None or got < total:
        r = c.get(path, params={**(params or {}), "page": page, "limit": PAGE})
        r.raise_for_status()
        if trust_total and total is None:
            if "X-Total-Count" in r.headers:
                total = int(r.headers["X-Total-Count"])
            else:
                _problem(c, path, "the server sent no X-Total-Count header")
                trust_total = False
        items = r.json()[key] if key else r.json()
        if not items:
            break
        yield from items
        got += len(items)
        page += 1
    if trust_total and got != total:
        _problem(c, path, f"{got} items read, X-Total-Count says {total}")


def _problem(c: httpx.Client, path: str, what: str) -> None:
    line = f"{c.base_url.netloc.decode()}{path}: {what}"
    problems = _PROBLEMS.get()
    if problems is None:
        raise VerifyError(line)
    if line not in problems:
        problems.append(line)


def _diff(name, a, b):
    return [] if a == b else [f"{name}: only in Gitea {sorted(a - b)[:20]}, only in Forgejo {sorted(b - a)[:20]}"]


def _q(*parts: str) -> list[str]:
    return [quote(p, safe="") for p in parts]


def _repo_path(template: str, full_name: str, **kw) -> str:
    owner, name = _q(*full_name.split("/", 1))
    return _PATH[template].format(repo=f"{owner}/{name}", **{k: quote(str(v), safe="") for k, v in kw.items()})


def _runs_count(c: httpx.Client, full_name: str) -> int:
    r = c.get(_repo_path("actions runs", full_name), params={"limit": 1})
    r.raise_for_status()
    return r.json()["total_count"]     # same field in Gitea's and Forgejo's run list


def _comments_count(c: httpx.Client, full_name: str, number: int) -> int:
    # Not paged in either server: the handler has no list options and returns every comment.
    r = c.get(_repo_path("issue comments", full_name, number=number))
    r.raise_for_status()
    return len(r.json())


def compare_instances(g: httpx.Client, f: httpx.Client, notes: list[str] | None = None) -> list[str]:
    """Differences between Gitea (g) and Forgejo (f); the per-repository checks run over the repositories in both.

    A check whose repository unit is switched off on either side is not compared; notes gets one line for it."""
    problems: list[str] = []
    token = _PROBLEMS.set(problems)
    try:
        return _compare(g, f, [] if notes is None else notes) + problems
    finally:
        _PROBLEMS.reset(token)


def _compare(g: httpx.Client, f: httpx.Client, notes: list[str]) -> list[str]:
    out = []

    def logins(c):
        return {u["login"] for u in _pages(c, _PATH["users"])}

    out += _diff("users", logins(g), logins(f))

    def orgs(c):
        return {o["username"] for o in _pages(c, _PATH["organisations"])}

    og, of = orgs(g), orgs(f)
    out += _diff("organisations", og, of)

    def teams(c, org):
        return {t["name"]: t["id"] for t in _pages(c, _PATH["teams"].format(org=_q(org)[0]))}

    def team_sets(c, tmap):
        names = {(o, n) for o, ts in tmap.items() for n in ts}
        members = {(o, n, m["login"]) for o, ts in tmap.items() for n, i in ts.items()
                   for m in _pages(c, _PATH["team members"].format(id=i), trust_total=False)}
        return names, members

    common_orgs = sorted(og & of)
    tg, tf = {o: teams(g, o) for o in common_orgs}, {o: teams(f, o) for o in common_orgs}
    (tng, mg), (tnf, mf) = team_sets(g, tg), team_sets(f, tf)
    out += _diff("teams", tng, tnf)
    out += _diff("team members", mg, mf)

    def repos(c):
        # sort=id: the default order (name) is not unique, so LIMIT/OFFSET could skip or repeat a repository
        return {r["full_name"]: r for r in _pages(c, _PATH["repositories"], "data", {"sort": "id"})}

    rg, rf = repos(g), repos(f)
    out += _diff("repositories", set(rg), set(rf))
    common = sorted(set(rg) & set(rf))
    out += _diff("open issue counts", {(n, rg[n]["open_issues_count"]) for n in common},
                 {(n, rf[n]["open_issues_count"]) for n in common})
    out += _diff("open pull request counts", {(n, rg[n]["open_pr_counter"]) for n in common},
                 {(n, rf[n]["open_pr_counter"]) for n in common})

    # The server answers a disabled unit with 404 for a normal user and, in Gitea, with data for an admin; so a
    # unit that is off on either side is not compared.
    def issues_on(r):      # has_issues is also true for an external tracker, which has no API issue list
        return bool(r.get("internal_tracker"))

    def pulls_on(r):
        return bool(r.get("has_pull_requests")) and not r.get("mirror") and not r.get("empty")

    kinds = {"issues": issues_on, "pulls": pulls_on}
    names = {"releases": "has_releases", "Actions runs": "has_actions"}
    skipped = {(check, n) for check, flag in names.items() for n in common
               if not rg[n].get(flag) or not rf[n].get(flag)}
    skipped |= {(kind, n) for kind, on in kinds.items() for n in common if not on(rg[n]) or not on(rf[n])}
    notes += [f"not compared (unit disabled): {check} {n}" for check, n in sorted(skipped)]

    def comparable(check, n):
        return (check, n) not in skipped

    # A site administrator may ask for the permission of any user, so team, organisation and "everyone" access
    # shows up here and not only the explicit collaborators. The answer is the repository-level mode; what a
    # single unit allows is not compared.
    users_both = sorted(set(logins(g)) & set(logins(f)))

    def permission(c, n, login):
        r = c.get(_repo_path("repository permissions", n, user=login))
        if r.status_code == 404:
            return "(404)"
        r.raise_for_status()
        return r.json()["permission"]

    def per_repo(c):
        rel, lab, col, perm, com, runs, missing = set(), set(), set(), set(), set(), set(), set()
        for i, n in enumerate(common, 1):
            if i % 10 == 0 or i == len(common):
                print(f"verify: permissions on {c.base_url}: repository {i} of {len(common)}", file=sys.stderr)
            if comparable("releases", n):
                rel.add((n, sum(1 for _ in _pages(c, _repo_path("releases", n)))))
            if comparable("Actions runs", n):
                runs.add((n, _runs_count(c, n)))
            lab |= {(n, x["name"]) for x in _pages(c, _repo_path("labels", n))}
            col |= {(n, u["login"]) for u in _pages(c, _repo_path("collaborators", n))}
            perm |= {(n, login, permission(c, n, login)) for login in users_both}
            for kind in kinds:
                if not comparable(kind, n):
                    continue
                try:
                    items = list(_pages(c, _repo_path("issues", n), params={"state": "all", "type": kind}))
                except httpx.HTTPStatusError as e:
                    if e.response.status_code != 404:
                        raise
                    missing.add((kind, n))
                    continue
                com |= {(n, kind, i["number"], _comments_count(c, n, i["number"])) for i in items}
        return rel, lab, col, perm, com, runs, missing

    rel_g, lab_g, col_g, perm_g, com_g, runs_g, miss_g = per_repo(g)
    rel_f, lab_f, col_f, perm_f, com_f, runs_f, miss_f = per_repo(f)
    for kind, n in sorted(miss_g & miss_f):
        notes.append(f"not compared (list answered 404 on both): {kind} {n}")
    only = {"Gitea": miss_g - miss_f, "Forgejo": miss_f - miss_g}
    for side, items in only.items():
        out += [f"issue and pull request comments: {kind} list of {n} answered 404 only in {side}"
                for kind, n in sorted(items)]
    for name, a, b in (("releases", rel_g, rel_f), ("labels", lab_g, lab_f), ("collaborators", col_g, col_f),
                       ("repository permissions", perm_g, perm_f),
                       ("issue and pull request comments", com_g, com_f), ("Actions runs", runs_g, runs_f)):
        out += _diff(name, a, b)
    return out


# --- commit status links -----------------------------------------------------------------------------------------

# Forgejo's form (models/actions): /{owner}/{repo}/actions/runs/{index}[/jobs/{job_index}[/attempt/{n}]]
_RUN_PATH = re.compile(r"^/(?P<owner>[^/]+)/(?P<repo>[^/]+)/actions/runs/(?P<run>\d+)"
                       r"(?:/jobs/(?P<job>\d+)(?:/attempt/(?P<attempt>\d+))?)?/?$")
_REDIRECTS = 3


def _origin(u) -> tuple[str | None, int | None]:
    """Host and effective port; userinfo and the default port do not make a different host."""
    return (u.hostname or "").lower(), u.port or {"http": 80, "https": 443}.get(u.scheme)


def _run_link_path(url: str, root_url: str | None) -> str | None:
    """The path of a run link to check: relative, or on the host of Gitea's ROOT_URL; None for anything else."""
    if not url or not ANY_RUN_LINK.search(url):
        return None
    u = urlsplit(url)
    root = urlsplit(root_url or "")
    if u.scheme or u.netloc:
        if not root.netloc or _origin(u) != _origin(root):
            return None
    elif not u.path.startswith("/"):
        return None
    path = u.path
    prefix = root.path.rstrip("/")
    if prefix and path.startswith(prefix + "/"):
        path = path[len(prefix):]
    return path if _RUN_PATH.match(path) else None


def _find_repo(fconn, owner: str, name: str) -> tuple[dict | None, bool]:
    """The repository of a link like Forgejo's RepoAssignment: by name, else through user_redirect and
    repo_redirect. Returns the row (id, is_private, visibility) and whether a redirect was used."""
    via = False
    users = dicts(fconn, 'select id, visibility from "user" where lower_name = lower(%s)', owner)
    if not users:
        users = dicts(fconn, 'select u.id, u.visibility from user_redirect x join "user" u on u.id = x.redirect_user_id '
                             "where x.lower_name = lower(%s)", owner)
        via = True
    if not users:
        return None, False
    q = ("select id, is_private, %s as visibility from repository where owner_id = %s and lower_name = lower(%s)")
    repo = dicts(fconn, q, users[0]["visibility"], users[0]["id"], name)
    if not repo:
        repo = dicts(fconn, "select r.id, r.is_private, %s as visibility from repo_redirect x "
                            "join repository r on r.id = x.redirect_repo_id "
                            "where x.owner_id = %s and x.lower_name = lower(%s)", users[0]["visibility"],
                     users[0]["id"], name)
        via = True
    return (repo[0] if repo else None), via


def _resolve(fconn, m) -> tuple[str | None, bool, bool]:
    """Look the link up in the converted database: (problem or None, repository reachable without sign-in,
    resolved through a redirect)."""
    repo, via = _find_repo(fconn, m["owner"], m["repo"])
    if repo is None:
        return "repository not found", False, False
    public = not repo["is_private"] and repo["visibility"] == 0
    runs = rows(fconn, 'select id from action_run where repo_id = %s and "index" = %s', repo["id"], int(m["run"]))
    if not runs:
        return "run not found", public, via
    jobs = dicts(fconn, "select id, attempt from action_run_job where run_id = %s order by id", runs[0][0])
    if not jobs:
        return "run has no jobs", public, via       # Forgejo answers 404
    if m["job"] is None:
        return None, public, via
    if int(m["job"]) >= len(jobs):             # the page would silently show the first job
        return "job index out of range", public, via
    if m["attempt"] is not None:
        job = jobs[int(m["job"])]
        attempts = {r[0] for r in rows(fconn, "select attempt from action_task where job_id = %s", job["id"])}
        attempts.add(max(job["attempt"] or 0, 1))
        if int(m["attempt"]) not in attempts:
            return "attempt not found", public, via
    return None, public, via


class _SignInRequired(Exception):
    """An anonymous request was sent to the sign-in page (REQUIRE_SIGNIN_VIEW)."""


def _fetch(c: httpx.Client, path: str) -> str | None:
    """GET path without credentials (the web routes only take a session); a problem description or None.
    Raises _SignInRequired when the page is not open to anonymous visitors."""
    for _ in range(_REDIRECTS + 1):
        req = c.build_request("GET", path)
        req.headers.pop("Authorization", None)
        r = c.send(req)
        if r.status_code in (301, 302, 303, 307, 308) and "location" in r.headers:
            # The target carries Forgejo's own ROOT_URL; only its path is followed, on this client.
            path = urlsplit(r.headers["location"]).path or "/"
            if path.startswith("/user/login"):
                raise _SignInRequired
            continue
        return None if r.status_code == 200 else f"HTTP {r.status_code}"
    return "too many redirects"


def status_links(fdsn: str, forgejo: httpx.Client, root_url: str | None = None,
                 notes: list[str] | None = None) -> list[str]:
    """Problems with the run links of the converted commit_status and commit_status_summary rows.

    Every checked link is resolved in the converted database; links into public repositories are also fetched
    from Forgejo, unless Forgejo wants a sign-in. Links that are not run links, or not on Gitea's host, are counted
    in notes."""
    paths: dict[str, int] = {}
    not_checked = redirected = 0
    fetch = True
    with psycopg.connect(fdsn) as fconn:
        for url, n in rows(fconn, "select target_url, count(*) from (select target_url from commit_status "
                                  "union all select target_url from commit_status_summary) t group by target_url"):
            path = _run_link_path(url, root_url)
            if path is None:
                not_checked += n
            else:
                paths[path] = paths.get(path, 0) + n
        out = []
        for path in sorted(paths):
            problem, public, via = _resolve(fconn, _RUN_PATH.match(path))
            redirected += via and problem is None
            if problem is None and public and fetch:
                try:
                    problem = _fetch(forgejo, path)
                except _SignInRequired:
                    fetch = False
            if problem:
                out.append(f"status link {path}: {problem} ({paths[path]} statuses)")
    if notes is not None:
        notes.append(f"status links checked: {len(paths)} paths, {sum(paths.values())} statuses")
        notes.append(f"status links not checked: {not_checked}")
        if redirected:
            notes.append(f"status links resolved through a renamed owner or repository: {redirected} paths")
        if not fetch:
            notes.append("status links not fetched over HTTP: Forgejo requires a sign-in; "
                         "the check in the converted database stands alone")
    return out


# --- bytea cross-check ---------------------------------------------------------------------------------------------

BYTEA_COLUMNS = [("webauthn_credential", "credential_id"), ("webauthn_credential", "public_key"),
                 ("action_run_job", "workflow_payload"), ("action_task", "log_indexes")]
XORM_DB = "gitea_xorm"


def _digest(dsn: str) -> dict[tuple[str, str], tuple | str]:
    """(row count, md5 over the per-row md5s) per column; per-row digests keep the aggregate at 33 bytes a row."""
    res = {}
    with psycopg.connect(dsn, autocommit=True) as c:
        for table, col in BYTEA_COLUMNS:
            try:
                res[table, col] = rows(c, f"select count(*), md5(coalesce(string_agg(coalesce(md5({col}::text), 'null'), ',' "
                                          f"order by id), '')) from {table}")[0]
            except psycopg.Error as e:
                res[table, col] = f"cannot read ({type(e).__name__})"
    return res


def crosscheck_bytea(pg: ScratchPG, xorm_sql: Path, gitea_db: str = "gitea", xorm_db: str = XORM_DB) -> list[str]:
    """Compare the bytea columns of the restored pg_dump with a database loaded from the xorm gitea-db.sql.

    Runs inside the scratch PostgreSQL container; the temporary database xorm_db is dropped again."""
    try:
        with psycopg.connect(pg.dsn("postgres"), autocommit=True) as c:
            exists = rows(c, "select 1 from pg_database where datname = %s", xorm_db)
    except psycopg.Error as e:
        return [f"bytea cross-check: cannot reach the scratch PostgreSQL {pg.name} ({type(e).__name__})"]
    if exists:
        return [f"bytea cross-check: database {xorm_db} exists already in {pg.name}; "
                f"drop it with 'podman exec {pg.name} dropdb -U {pg.user} {xorm_db}'"]
    pg.create_db(xorm_db)
    try:
        try:
            pg.exec(["psql", "-q", "-v", "ON_ERROR_STOP=1", "-U", pg.user, "-d", xorm_db], stdin_path=xorm_sql)
        except subprocess.CalledProcessError:
            return [f"bytea cross-check: psql could not load {xorm_sql.name} into {xorm_db}"]
        a, b = _digest(pg.dsn(gitea_db)), _digest(pg.dsn(xorm_db))
    finally:
        try:
            pg.exec(["dropdb", "--if-exists", "-U", pg.user, xorm_db])
        except subprocess.CalledProcessError:       # the next run names the leftover database and how to drop it
            pass
    out = []
    for key in BYTEA_COLUMNS:
        t, c = key
        if a[key] != b[key] or isinstance(a[key], str):      # a failed read never counts as a match
            out.append(f"bytea {t}.{c}: pg_dump {a[key]}, xorm dump {b[key]}")
    return out
