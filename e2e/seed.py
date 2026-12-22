"""Seed the running Gitea with the data the end-to-end checks need.

Everything goes through the API with admin basic auth; the web UI is used where Gitea has no endpoint.
Gitea 1.27 has no CSRF token: it refuses cross-origin requests by their Origin and Sec-Fetch-Site
headers, which httpx does not send.
"""
import base64
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

import httpx
import pyotp

ADMIN, ADMIN_PASS = "admin", "Adm1n-pass!"
PASSWORDS = {"alice": "Al1ce-pass-word!", "bob": "B0b-pass-word!", "carol": "Car0l-pass-word!"}
ROOT_ORIGIN = "http://127.0.0.1:3000"
HOOK_URL = "http://127.0.0.1:3002/hook"
SECRET_VALUE = "a\r\nb"
WORKFLOW = Path(__file__).parent / "workflows" / "two-jobs.yml"
WORKFLOW_PATH = ".gitea/workflows/two-jobs.yml"
ASSET_CONTENT = b"release asset\n"
PACKAGE_CONTENT = b"package file\n"
LFS_CONTENT = b"large file content for the e2e test\n" * 100


class SeedError(Exception):
    pass


def b64(data: bytes | str) -> str:
    return base64.b64encode(data.encode() if isinstance(data, str) else data).decode()


class Web:
    """A browser-like session: cookie jar, form posts, no redirects followed."""

    def __init__(self, base: str, user: str, password: str):
        self.c = httpx.Client(base_url=base, timeout=60)
        page = self.c.post("/user/login", data={"user_name": user, "password": password})
        if page.status_code not in (302, 303):
            raise SeedError(f"web login of {user} failed: HTTP {page.status_code}")

    def get(self, path: str) -> httpx.Response:
        return self.c.get(path)

    def post(self, path: str, data: dict, ok=(200, 302, 303)) -> httpx.Response:
        r = self.c.post(path, data=data)
        if r.status_code not in ok:
            raise SeedError(f"POST {path} answered HTTP {r.status_code}: {r.text[:300]}")
        return r


class Seed:
    def __init__(self, base: str, work: Path, webauthn_cmd: list[str]):
        self.base, self.work, self.webauthn_cmd = base, work, webauthn_cmd
        self.api = httpx.Client(base_url=f"{base}/api/v1", auth=(ADMIN, ADMIN_PASS), timeout=120)
        self.state: dict = {}

    def call(self, method: str, path: str, ok=(200, 201, 204), **kw) -> httpx.Response:
        r = self.api.request(method, path, **kw)
        if r.status_code not in ok:
            raise SeedError(f"{method} {path} answered HTTP {r.status_code}: {r.text[:300]}")
        return r

    def json(self, method: str, path: str, ok=(200, 201), **kw):
        return self.call(method, path, ok=ok, **kw).json()

    # --- users ---------------------------------------------------------------------------------------------

    def users(self) -> None:
        for name, password in PASSWORDS.items():
            self.call("POST", "/admin/users", json={"username": name, "password": password,
                                                    "email": f"{name}@e2e.test", "must_change_password": False})
        # alice's token first: with TOTP enrolled, basic auth would need an OTP header
        r = httpx.post(f"{self.base}/api/v1/users/alice/tokens", auth=("alice", PASSWORDS["alice"]),
                       json={"name": "e2e", "scopes": ["write:repository", "read:user"]}, timeout=60)
        if r.status_code != 201:
            raise SeedError(f"alice token: HTTP {r.status_code}")
        self.state["alice_token"] = r.json()["sha1"]
        self.call("POST", "/user/applications/oauth2", json={"name": "e2e-app", "redirect_uris": ["http://127.0.0.1:9/cb"],
                                                              "confidential_client": True})
        self.enroll_totp()
        self.enroll_webauthn()

    def enroll_totp(self) -> None:
        web = Web(self.base, "alice", PASSWORDS["alice"])
        page = web.get("/user/settings/security/two_factor/enroll").text
        m = re.search(r'alt="([A-Z2-7]{16,})"', page)
        if not m:
            raise SeedError("TOTP secret not found on the enrolment page")
        secret = m.group(1)
        r = web.post("/user/settings/security/two_factor/enroll", {"passcode": pyotp.TOTP(secret).now()})
        if "two_factor/enroll" in r.headers.get("location", ""):
            raise SeedError("Gitea rejected the TOTP passcode")
        self.state["alice_totp_secret"] = secret

    def enroll_webauthn(self) -> None:
        device = self.work / "bob-webauthn.json"
        r = subprocess.run([*self.webauthn_cmd, self.base, ROOT_ORIGIN, "bob", PASSWORDS["bob"], str(device), "register"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise SeedError(f"WebAuthn registration failed: {r.stdout}{r.stderr}")
        self.state["bob_device"] = str(device)

    # --- organisation and repository ---------------------------------------------------------------------------

    def org(self) -> None:
        self.call("POST", "/orgs", json={"username": "acme", "visibility": "public"})
        web = Web(self.base, ADMIN, ADMIN_PASS)
        for name, vis in (("devs", "private"), ("ops", "public")):
            web.post("/org/acme/teams/new", {"team_name": name, "description": f"{name} team", "permission": "write",
                                             "repo_access": "on", "visibility": vis, "can_create_org_repo": "on"})
        teams = {t["name"]: t["id"] for t in self.json("GET", "/orgs/acme/teams")}
        self.state["teams"] = teams
        self.call("PUT", f"/teams/{teams['devs']}/members/alice")
        self.call("PUT", f"/teams/{teams['ops']}/members/bob")
        self.call("POST", "/orgs/acme/repos", json={"name": "app", "auto_init": True, "default_branch": "main",
                                                    "readme": "Default", "private": False})
        repo = self.json("GET", "/repos/acme/app")
        self.state["repo_id"] = repo["id"]
        self.call("PUT", "/repos/acme/app/collaborators/carol", json={"permission": "write"})

    def repo_content(self) -> None:
        r = "/repos/acme/app"
        bug = self.json("POST", f"{r}/labels", json={"name": "bug", "color": "ee0701"})
        self.json("POST", f"{r}/labels", json={"name": "feature", "color": "0e8a16"})
        ms = self.json("POST", f"{r}/milestones", json={"title": "v1", "description": "first", "due_on": "2027-01-01T00:00:00Z"})
        i1 = self.json("POST", f"{r}/issues", json={"title": "first issue", "body": "something broke",
                                                    "labels": [bug["id"]], "milestone": ms["id"]})
        i2 = self.json("POST", f"{r}/issues", json={"title": "second issue", "body": "estimate me"})
        self.json("POST", f"{r}/issues/{i1['number']}/comments", json={"body": "a comment"})
        web = Web(self.base, ADMIN, ADMIN_PASS)
        web.post(f"/acme/app/issues/{i2['number']}/time_estimate", {"time_estimate": "1h 30m"})
        self.state["time_estimate_issue"] = i2["number"]
        # a pull request with a review
        self.json("POST", f"{r}/contents", json={"branch": "main", "new_branch": "feature", "message": "feature work",
                                                 "files": [{"operation": "create", "path": "feature.txt", "content": b64("feature\n")}]})
        pr = self.json("POST", f"{r}/pulls", json={"title": "add feature", "head": "feature", "base": "main", "body": "please review"})
        self.state["pr"] = pr["number"]
        self.json("POST", f"{r}/pulls/{pr['number']}/reviews", params={"sudo": "carol"},
                  json={"event": "COMMENT", "body": "looks fine", "comments": [{"path": "feature.txt", "body": "nice", "new_position": 1}]})
        # release with an attachment
        rel = self.json("POST", f"{r}/releases", json={"tag_name": "v1.0", "name": "one", "body": "first release", "target_commitish": "main"})
        self.json("POST", f"{r}/releases/{rel['id']}/assets", params={"name": "asset.txt"},
                  files={"attachment": ("asset.txt", ASSET_CONTENT, "text/plain")})
        self.lfs_object()
        # generic package
        pkg = httpx.put(f"{self.base}/api/packages/acme/generic/p/1.0/f.txt", auth=(ADMIN, ADMIN_PASS), content=PACKAGE_CONTENT, timeout=60)
        if pkg.status_code not in (200, 201):
            raise SeedError(f"package upload: HTTP {pkg.status_code}")
        # Actions secret and variable, webhook, protection, watch, wiki access
        self.call("PUT", f"{r}/actions/secrets/S", json={"data": SECRET_VALUE})
        self.call("POST", f"{r}/actions/variables/V", json={"value": "v-value"})
        hook = self.json("POST", f"{r}/hooks", json={"type": "gitea", "active": True, "events": ["push"],
                                                     "authorization_header": "Bearer e2e",
                                                     "config": {"url": HOOK_URL, "content_type": "json"}})
        self.state["hook_id"] = hook["id"]
        self.call("PUT", f"{r}/subscription", params={"sudo": "alice"}, ok=(200, 201))
        web.post("/acme/app/settings/public_access", {"repo-unit-access-5": "everyone-read"})

    def lfs_object(self) -> None:
        """Push one LFS object over the LFS HTTP API; the host has no git-lfs."""
        oid = hashlib.sha256(LFS_CONTENT).hexdigest()
        hdr = {"Accept": "application/vnd.git-lfs+json", "Content-Type": "application/vnd.git-lfs+json"}
        r = httpx.post(f"{self.base}/acme/app.git/info/lfs/objects/batch", auth=(ADMIN, ADMIN_PASS), headers=hdr, timeout=60,
                       json={"operation": "upload", "transfers": ["basic"], "objects": [{"oid": oid, "size": len(LFS_CONTENT)}]})
        if r.status_code != 200:
            raise SeedError(f"LFS batch: HTTP {r.status_code}: {r.text[:300]}")
        actions = r.json()["objects"][0].get("actions", {})
        for step in ("upload", "verify"):
            if step not in actions:
                raise SeedError(f"LFS batch offered no {step} action: {r.text[:300]}")
        up = actions["upload"]
        r = httpx.put(self.local(up["href"]), auth=(ADMIN, ADMIN_PASS), headers=up.get("header", {}), content=LFS_CONTENT, timeout=60)
        if r.status_code not in (200, 201):
            raise SeedError(f"LFS upload: HTTP {r.status_code}")
        v = actions["verify"]
        r = httpx.post(self.local(v["href"]), auth=(ADMIN, ADMIN_PASS), headers=hdr, timeout=60,
                       json={"oid": oid, "size": len(LFS_CONTENT)})
        if r.status_code != 200:
            raise SeedError(f"LFS verify: HTTP {r.status_code}")
        pointer = f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {len(LFS_CONTENT)}\n"
        self.json("POST", "/repos/acme/app/contents", json={"branch": "main", "message": "add LFS file",
                                                            "files": [{"operation": "create", "path": "big.bin", "content": b64(pointer)}]})
        self.state["lfs_oid"] = oid

    def local(self, url: str) -> str:
        """The LFS hrefs carry Gitea's ROOT_URL (port 3000 in the container); the host reaches it on another port."""
        return url.replace(ROOT_ORIGIN, self.base)

    # --- Actions -----------------------------------------------------------------------------------------------

    def runs(self) -> list[dict]:
        return self.json("GET", "/repos/acme/app/actions/runs", params={"limit": 50}).get("workflow_runs", [])

    def wait_run(self, run_id: int, attempt: int, want: str, timeout: int = 300) -> dict:
        """Wait until the given attempt of a run has finished with conclusion 'want'."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            run = self.json("GET", f"/repos/acme/app/actions/runs/{run_id}")
            if run["status"] == "completed" and run.get("run_attempt", 1) >= attempt:
                if run["conclusion"] != want:
                    raise SeedError(f"run {run_id} attempt {attempt} ended {run['conclusion']}, expected {want}")
                return run
            time.sleep(3)
        raise SeedError(f"run {run_id} attempt {attempt} did not finish in {timeout}s")

    def run_for(self, sha: str, timeout: int = 120) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = [r for r in self.runs() if r["head_sha"] == sha]
            if found:
                return found[0]
            time.sleep(2)
        raise SeedError(f"no run for commit {sha}")

    def warmup(self, wf: str) -> None:
        """One run in another repository first, so that the run IDs of acme/app differ from their per-repository
        indexes (Gitea links runs by ID, Forgejo by index)."""
        self.call("POST", "/orgs/acme/repos", json={"name": "warmup", "auto_init": True, "default_branch": "main"}, ok=(201,))
        sha = self.json("POST", "/repos/acme/warmup/contents", json={"branch": "main", "message": "workflow", "files": [
            {"operation": "create", "path": WORKFLOW_PATH, "content": b64(wf)}]})["commit"]["sha"]
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            runs = self.json("GET", "/repos/acme/warmup/actions/runs").get("workflow_runs", [])
            if runs and all(x["status"] == "completed" for x in runs) and any(x["head_sha"] == sha for x in runs):
                return
            time.sleep(3)
        raise SeedError("the warm-up run did not finish")

    def actions(self) -> None:
        r = "/repos/acme/app"
        wf = WORKFLOW.read_text()
        self.warmup(wf)
        # Gitea queues push events and reads the workflow from the branch head when it handles one; a push event
        # of an earlier commit that is still queued would start a run of the new workflow on the wrong commit.
        time.sleep(15)
        c1 = self.json("POST", f"{r}/contents", json={"branch": "main", "message": "workflow and FAIL", "files": [
            {"operation": "create", "path": WORKFLOW_PATH, "content": b64(wf)},
            {"operation": "create", "path": "FAIL", "content": b64("fail\n")}]})["commit"]["sha"]
        run_a = self.run_for(c1)
        self.wait_run(run_a["id"], 1, "failure")
        fail_sha = self.json("GET", f"{r}/contents/FAIL", params={"ref": "main"})["sha"]
        c2 = self.json("POST", f"{r}/contents", json={"branch": "main", "message": "remove FAIL", "files": [
            {"operation": "delete", "path": "FAIL", "sha": fail_sha}]})["commit"]["sha"]
        run_b = self.run_for(c2)
        self.wait_run(run_b["id"], 1, "success")
        self.call("POST", f"{r}/actions/runs/{run_a['id']}/rerun-failed-jobs")
        self.wait_run(run_a["id"], 2, "success")
        self.call("POST", f"{r}/actions/runs/{run_b['id']}/rerun")
        self.wait_run(run_b["id"], 2, "success")
        stray = [x["head_sha"] for x in self.runs() if x["head_sha"] not in (c1, c2)]
        if stray or len(self.runs()) != 2:
            raise SeedError(f"acme/app must have exactly the runs of c1 and c2; found {len(self.runs())}, other commits: {stray}")
        if run_a["id"] == run_a["run_number"]:
            raise SeedError("run A has the same ID and index; the warm-up run did not shift the IDs")
        self.state.update(c1=c1, c2=c2, run_a_id=run_a["id"], run_a_index=run_a["run_number"],
                          run_b_id=run_b["id"], run_b_index=run_b["run_number"])

    def protect_main(self) -> None:
        """After the workflow commits: a protected main would refuse the admin's pushes through the API."""
        self.json("POST", "/repos/acme/app/branch_protections",
                  json={"rule_name": "main", "branch_name": "main", "enable_push": True, "enable_force_push": True,
                        "enable_force_push_allowlist": True, "force_push_allowlist_usernames": ["carol"]})

    def disabled_runner(self) -> None:
        runners = self.json("GET", "/admin/actions/runners")["runners"]
        spare = [x for x in runners if x["name"] == "e2e-spare"]
        if not spare:
            raise SeedError("the spare runner did not register")
        web = Web(self.base, ADMIN, ADMIN_PASS)
        web.post("/-/admin/actions/runners/bulk", {"ids": str(spare[0]["id"]), "action": "disable"})
        if not self.json("GET", f"/admin/actions/runners/{spare[0]['id']}")["disabled"]:
            raise SeedError("the spare runner is not disabled")

    def restrict_tokens(self) -> None:
        web = Web(self.base, ADMIN, ADMIN_PASS)
        web.post("/acme/app/settings/actions/general/token_permissions",
                 {"override_owner_config": "on", "token_permission_mode": "restricted"})

    def run(self) -> dict:
        self.users()
        self.org()
        self.repo_content()
        self.actions()
        self.protect_main()
        self.disabled_runner()
        self.restrict_tokens()
        fd = os.open(self.work / "seed.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.state, f, indent=2)
        return self.state
