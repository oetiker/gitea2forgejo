"""Checks of the end-to-end run. Every check records a failure with a clear message; the run fails at the end."""
import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

import httpx
import psycopg
import pyotp

from g2f.crypto import forgejo_decrypt
from g2f.verify import _fetch

ORIGIN_FORGEJO = "http://127.0.0.1:3001"
EVENT = "(push)"

# Phase D: every line of 'g2f verify' that is expected, derived from the seed. Matched as regular expressions
# against the whole line; any other line fails the run.
EXPECTED_VERIFY: list[str] = [
    # notes, not differences: the status links of the converted runs were all checked
    r"status links checked: [1-9]\d* paths, [1-9]\d* statuses",
    r"status links not checked: 0",
]


class Checker:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.passed = 0

    def check(self, cond: bool, msg: str) -> bool:
        if cond:
            self.passed += 1
        else:
            self.failures.append(msg)
            print(f"e2e: FAIL: {msg}", flush=True)
        return bool(cond)

    def guard(self, name: str, fn) -> None:
        """Run one check group; an exception counts as a failure of that group, the others still run."""
        try:
            fn()
        except Exception as e:      # noqa: BLE001 - reported, the run fails at the end
            self.check(False, f"{name}: {type(e).__name__}: {e}")

    def finish(self) -> None:
        if self.failures:
            raise AssertionError(f"{len(self.failures)} e2e checks failed ({self.passed} passed):\n  " + "\n  ".join(self.failures))


class Session:
    """A browser-like session on Forgejo: cookies, no redirect following, no CSRF token (Forgejo 16 has none)."""

    def __init__(self, base: str):
        self.c = httpx.Client(base_url=base, timeout=60)

    def login(self, user: str, password: str) -> httpx.Response:
        return self.c.post("/user/login", data={"user_name": user, "password": password})


def run_view(c: httpx.Client, run_index: int, job: int, attempt: int) -> dict:
    r = c.post(f"/acme/app/actions/runs/{run_index}/jobs/{job}/attempt/{attempt}", json={"logCursors": []})
    r.raise_for_status()
    return r.json()["state"]


def phase_c(base: str, work: Path, seed: dict, files_out: str, dsn: str, secret_key: str, fj_token: str,
            doctor_rc: int, hook_log, webauthn_cmd: list[str], wait_run_done) -> None:
    ck = Checker()
    admin = Session(base)
    admin.login("admin", "Adm1n-pass!")
    api = httpx.Client(base_url=f"{base}/api/v1", headers={"Authorization": f"token {fj_token}"}, timeout=60)
    web = httpx.Client(base_url=base, timeout=60, follow_redirects=True)
    a_idx, b_idx = seed["run_a_index"], seed["run_b_index"]

    def alice_totp():
        from e2e.seed import PASSWORDS  # noqa: PLC0415
        s = Session(base)
        r = s.login("alice", PASSWORDS["alice"])
        ck.check(r.headers.get("location", "").endswith("/user/two_factor"), f"alice password login did not ask for the second factor: {r.status_code} {r.headers.get('location')}")
        r = s.c.post("/user/two_factor", data={"passcode": pyotp.TOTP(seed["alice_totp_secret"]).now()})
        ck.check(r.status_code in (302, 303) and "two_factor" not in r.headers.get("location", ""), f"alice TOTP login refused: HTTP {r.status_code} {r.headers.get('location')}")
        ck.check(s.c.get("/user/settings").status_code == 200, "alice has no session after the TOTP login")

    def bob_webauthn():
        from e2e.seed import PASSWORDS  # noqa: PLC0415
        r = subprocess.run([*webauthn_cmd, base, ORIGIN_FORGEJO, "bob", PASSWORDS["bob"], seed["bob_device"], "login"],
                           capture_output=True, text=True)
        ck.check(r.returncode == 0 and "logged in" in r.stdout, f"bob WebAuthn login on Forgejo failed: {r.stdout}{r.stderr}")

    def old_token():
        r = httpx.get(f"{base}/api/v1/user", headers={"Authorization": f"token {seed['alice_token']}"}, timeout=60)
        ck.check(r.status_code == 200 and r.json().get("login") == "alice", f"alice's old token does not work: HTTP {r.status_code}")

    def webhook():
        r = api.post(f"/repos/acme/app/hooks/{seed['hook_id']}/tests")
        ck.check(r.status_code == 204, f"webhook test delivery refused: HTTP {r.status_code} {r.text[:200]}")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and "authorization: bearer e2e" not in hook_log().lower():
            time.sleep(1)
        ck.check("authorization: bearer e2e" in hook_log().lower(),
                 f"the listener saw no 'Authorization: Bearer e2e' header; it saw:\n{hook_log()}")

    def secret():
        with psycopg.connect(dsn) as c:
            sid, data = c.execute("select id, data from secret where name = 'S'").fetchone()
        plain = forgejo_decrypt(secret_key, "action_secret", "data", sid, bytes(data))
        ck.check(plain == b"a\nb", f"Actions secret S decrypts to {plain!r}, expected b'a\\nb'")

    def files():
        ck.check("referenced files missing from the copy: 0" in files_out, "g2f files lists missing files:\n" + files_out)

    def pages():
        def job_index(state, name):
            return [j["name"] for j in state["run"]["jobs"]].index(name)
        for idx, label in ((a_idx, "run A"), (b_idx, "run B")):
            st = run_view(web, idx, 0, 1)
            names = sorted(j["name"] for j in st["run"]["jobs"])
            ck.check(names == ["flaky", "ok"], f"{label} lists jobs {names}, expected exactly ok and flaky (one set)")
            for name in ("ok", "flaky"):
                ji = job_index(st, name)
                attempts = sorted(a["number"] for a in run_view(web, idx, ji, 1)["currentJob"]["allAttempts"])
                # run A: flaky ran twice, ok was passed through; run B: both jobs ran twice
                want = [1] if (label == "run A" and name == "ok") else [1, 2]
                ck.check(attempts == want, f"{label} job {name} lists attempts {attempts}, expected {want}")
                for n in want:
                    r = web.get(f"/acme/app/actions/runs/{idx}/jobs/{ji}/attempt/{n}/logs")
                    ck.check(r.status_code == 200 and len(r.content) > 0, f"{label} job {name} attempt {n}: logs HTTP {r.status_code}, {len(r.content)} bytes")

    def status_links():
        with psycopg.connect(dsn) as c:
            rows = c.execute("select id, target_url from commit_status where sha = %s and creator_id = -2", (seed["c1"],)).fetchall()
        ck.check(len(rows) > 0, "no commit status of c1 created by the Actions user")
        pat = re.compile(rf"^/acme/app/actions/runs/{a_idx}(/jobs/\d+(/attempt/\d+)?)?$")
        with psycopg.connect(dsn) as c:
            ctxs = dict(c.execute("select id, context from commit_status where sha = %s and creator_id = -2", (seed["c1"],)).fetchall())
        jobs = [j["name"] for j in run_view(web, a_idx, 0, 1)["run"]["jobs"]]
        for sid, url in rows:
            ck.check(bool(pat.match(url)), f"commit_status {sid} has target_url {url}")
            m = re.search(r"/jobs/(\d+)", url)
            name = re.fullmatch(r"two-jobs\.yml / (\w+) \(push\)", ctxs[sid])
            ck.check(bool(m and name and int(m.group(1)) < len(jobs) and jobs[int(m.group(1))] == name.group(1)),
                     f"commit_status {sid} '{ctxs[sid]}' links {url}, which is not that job (jobs: {jobs})")
            # Forgejo redirects to its ROOT_URL, port 3001, which only exists inside the container
            problem = _fetch(httpx.Client(base_url=base, timeout=60), url)
            ck.check(problem is None, f"commit_status {sid}: {url} does not answer 200: {problem}")

    def rerun_replaces_statuses():
        with psycopg.connect(dsn) as c:
            old_max = c.execute("select max(created_unix) from commit_status where sha = %s", (seed["c1"],)).fetchone()[0]
        time.sleep(2)       # created_unix has a resolution of one second
        r = admin.c.post(f"/acme/app/actions/runs/{a_idx}/rerun")
        ck.check(r.status_code == 200, f"re-run of run A refused: HTTP {r.status_code} {r.text[:200]}")
        wait_run_done(a_idx)
        r = api.get(f"/repos/acme/app/commits/{seed['c1']}/status")
        statuses = r.json().get("statuses", [])
        names = sorted(re.sub(r"^.* / ", "", s["context"]) for s in statuses)
        ck.check(names == [f"flaky {EVENT}", f"ok {EVENT}"],
                 f"after the re-run the commit shows statuses {[s['context'] for s in statuses]}; expected one per check name "
                 "(ok, flaky): the new statuses did not replace the converted ones")
        for s in statuses:
            ts = datetime.fromisoformat(s["created_at"].replace("Z", "+00:00")).timestamp()
            ck.check(ts > old_max, f"status '{s['context']}' is not newer than the converted statuses")

    def contents():
        from e2e.seed import ASSET_CONTENT, LFS_CONTENT, PACKAGE_CONTENT  # noqa: PLC0415
        rel = api.get("/repos/acme/app/releases/tags/v1.0").json()
        url = rel["assets"][0]["browser_download_url"]
        got = web.get(re.sub(r"^https?://[^/]+", "", url)).content
        ck.check(got == ASSET_CONTENT, f"release attachment differs: {got[:60]!r}")
        got = web.get("/acme/app/media/branch/main/big.bin").content
        ck.check(got == LFS_CONTENT, f"LFS object differs ({len(got)} bytes, expected {len(LFS_CONTENT)})")
        got = web.get("/api/packages/acme/generic/p/1.0/f.txt").content
        ck.check(got == PACKAGE_CONTENT, f"generic package file differs: {got[:60]!r}")

    def wiki_access():
        with psycopg.connect(dsn) as c:
            v = c.execute("select default_permissions from repo_unit where repo_id = %s and type = 5", (seed["repo_id"],)).fetchone()[0]
        ck.check(v == 0, f"wiki default_permissions is {v}, expected 0")

    ck.guard("alice TOTP", alice_totp)
    ck.guard("bob WebAuthn", bob_webauthn)
    ck.guard("old token", old_token)
    ck.guard("webhook", webhook)
    ck.guard("secret", secret)
    ck.guard("files", files)
    ck.guard("run pages", pages)
    ck.guard("status links", status_links)
    ck.guard("re-run statuses", rerun_replaces_statuses)
    ck.guard("wiki access", wiki_access)
    ck.guard("file contents", contents)
    ck.check(doctor_rc == 0, f"forgejo doctor check --all exited {doctor_rc}")
    ck.finish()


def phase_d(verify_out: str, verify_rc: int) -> None:
    ck = Checker()
    lines = [x for x in verify_out.splitlines() if x.strip() and not x.startswith("differences:")]
    for line in lines:
        ck.check(any(re.fullmatch(p, line) for p in EXPECTED_VERIFY), f"unexpected g2f verify line: {line}")
    ck.check(verify_rc == 0, f"g2f verify exited {verify_rc}")
    ck.finish()
