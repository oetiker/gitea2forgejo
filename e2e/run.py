"""Podman end-to-end test: seed a real Gitea 1.27.3, convert it, run Forgejo 16.0.5 on the result."""
import argparse
import contextlib
import os
import subprocess
import sys
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from g2f.prepare import prepare
from g2f.scratchpg import ScratchPG
from g2f.workdir import WorkDir

GITEA_IMAGE = "docker.gitea.com/gitea:1.27.3"
FORGEJO_IMAGE = "code.forgejo.org/forgejo/forgejo:16.0.5"
ACT_RUNNER_TAG = "0.6.1"
FJ_RUNNER_TAG = "13.2.0"
ACT_RUNNER_IMAGE = f"docker.io/gitea/act_runner:{ACT_RUNNER_TAG}"
FJ_RUNNER_IMAGE = f"code.forgejo.org/forgejo/runner:{FJ_RUNNER_TAG}"

PG_NAME, PG_PORT = "g2f-e2e-pg", 35450
GITEA_HOST, FORGEJO_HOST, PREP_PORT = "http://127.0.0.1:35451", "http://127.0.0.1:35452", 35455
SECRET_KEY = "g2f-e2e-key"
ADMIN, ADMIN_PASS, ADMIN_MAIL = "admin", "Adm1n-pass!", "a@e2e.test"
CPU_MEM = ["--cpus", "1", "--memory", "2g"]
# Cron tasks that reach outside: mirror syncs, Actions schedules, LDAP/OAuth user sync, the release check.
# Neither product reads a [cron] ENABLED; each task reads [cron.<task>] ENABLED ("_0X2E_" is the ".").
OUTWARD_CRON = ("update_mirrors", "start_schedule_tasks", "sync_external_users", "update_checker")
# no e-mail; [mirror] ENABLED=false also stops pull, push and sync-on-push mirror syncs outside cron
ISOLATE = {"GITEA__mailer__ENABLED": "false", "GITEA__mirror__ENABLED": "false",
           **{f"GITEA__cron_0X2E_{task}__ENABLED": "false" for task in OUTWARD_CRON}}
# own uv project: soft-webauthn needs cryptography older than the g2f pin
WEBAUTHN = ["uv", "run",
            "--project", str(Path(__file__).parent / "webauthn"), "python", str(Path(__file__).parent / "webauthn" / "webauthn_cli.py")]


@dataclass
class Env:
    work: Path
    pg: ScratchPG
    started: list[str]


def sh(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    """Run a command; a failure shows its stderr, which never holds a secret of the real system."""
    r = subprocess.run(cmd, capture_output=True, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, cmd[:6]))} ... failed (exit {r.returncode}): "
                           f"{r.stderr.decode(errors='replace')[-2000:]}{r.stdout.decode(errors='replace')[-1000:]}")
    return r


def podman_run(env: Env, name: str, image: str, args: list[str], cmd: list[str] = ()) -> None:
    sh(["podman", "run", "-d", "--rm", "--name", name, "--network", f"container:{PG_NAME}", *CPU_MEM, *args, image, *cmd])
    env.started.append(name)


def stop(env: Env, name: str) -> None:
    subprocess.run(["podman", "stop", "-t", "20", name], capture_output=True)
    if name in env.started:
        env.started.remove(name)


def logs(name: str) -> str:
    return subprocess.run(["podman", "logs", "--tail", "60", name], capture_output=True, text=True).stdout


def wait_http(url: str, name: str, timeout: int = 180) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with contextlib.suppress(httpx.HTTPError):
            if httpx.get(url, timeout=3).status_code == 200:
                return
        time.sleep(2)
    raise RuntimeError(f"{name} did not answer {url} in {timeout}s; log tail:\n{logs(name)}")


def start_pg(env: Env) -> None:
    env.pg.start()
    env.started.append(PG_NAME)
    for db in ("gitea", "forgejo_target"):
        env.pg.create_db(db)


def start_gitea(env: Env) -> None:
    pg = env.pg
    e = {"GITEA__database__DB_TYPE": "postgres", "GITEA__database__HOST": "127.0.0.1:5432",
         "GITEA__database__NAME": "gitea", "GITEA__database__USER": pg.user, "GITEA__database__PASSWD": pg.password,
         "GITEA__security__INSTALL_LOCK": "true", "GITEA__security__SECRET_KEY": SECRET_KEY,
         "GITEA__server__ROOT_URL": "http://127.0.0.1:3000/", "GITEA__server__APP_DATA_PATH": "/data/gitea/data",
         "GITEA__repository__ROOT": "/data/gitea/data/gitea-repositories", "GITEA__actions__ENABLED": "true",
         "GITEA__webhook__ALLOWED_HOST_LIST": "loopback",
         # the instance must not act on the outside world, whatever hook_task rows, mirrors or schedules the data holds
         **ISOLATE, "GITEA__server__LFS_START_SERVER": "true",
         # the image defaults put these outside data/, where g2f files does not look
         "GITEA__attachment__PATH": "/data/gitea/data/attachments", "GITEA__lfs__PATH": "/data/gitea/data/lfs",
         "GITEA__picture__AVATAR_UPLOAD_PATH": "/data/gitea/data/avatars",
         "GITEA__picture__REPOSITORY_AVATAR_UPLOAD_PATH": "/data/gitea/data/repo-avatars",
         "GITEA__log__LEVEL": "info"}
    podman_run(env, "g2f-e2e-gitea", GITEA_IMAGE,
               ["-v", f"{env.work / 'gitea-data'}:/data:Z", *[a for k, v in e.items() for a in ("-e", f"{k}={v}")]])
    wait_http(f"{GITEA_HOST}/api/healthz", "g2f-e2e-gitea")


def create_admin(env: Env) -> None:
    sh(["podman", "exec", "-u", "git", "g2f-e2e-gitea", "gitea", "admin", "user", "create", "--admin",
        "--username", ADMIN, "--password", ADMIN_PASS, "--email", ADMIN_MAIL])


def gitea_cli(*args: str) -> str:
    return sh(["podman", "exec", "-u", "git", "g2f-e2e-gitea", "gitea", *args]).stdout.decode().strip()


def runner_token() -> str:
    return gitea_cli("actions", "generate-runner-token")


def start_act_runner(env: Env) -> None:
    podman_run(env, "g2f-e2e-runner", ACT_RUNNER_IMAGE,
               ["-e", "GITEA_INSTANCE_URL=http://127.0.0.1:3000", "-e", f"GITEA_RUNNER_REGISTRATION_TOKEN={runner_token()}",
                "-e", "GITEA_RUNNER_NAME=e2e-runner", "-e", "GITEA_RUNNER_LABELS=self-hosted:host"])


def register_spare_runner(env: Env) -> None:
    """A runner that registers and exits; seed.py disables it through the admin UI."""
    sh(["podman", "run", "--rm", "--network", f"container:{PG_NAME}", *CPU_MEM, "--entrypoint", "act_runner",
        "-w", "/tmp", ACT_RUNNER_IMAGE, "register", "--no-interactive", "--instance", "http://127.0.0.1:3000",
        "--token", runner_token(), "--name", "e2e-spare", "--labels", "spare:host"])


def dump_gitea(env: Env) -> None:
    w = env.work
    gitea_cli("dump", "--skip-repository", "--skip-log", "--type", "tar", "--file", "/data/gitea-dump.tar")
    sh(["podman", "cp", "g2f-e2e-gitea:/data/gitea-dump.tar", str(w) + "/"])
    with tarfile.open(w / "gitea-dump.tar") as t:
        member = t.extractfile("gitea-db.sql")
        (w / "gitea-db.sql").write_bytes(member.read())
    env.pg.pg_dump("gitea", w / "gitea.pgdump")
    sh(["podman", "cp", "g2f-e2e-gitea:/data/gitea", str(w / "gitea-work")])


def run_g2f(env: Env, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run([sys.executable, "-m", "g2f.cli", *args], capture_output=True, text=True,
                       env={**os.environ, "G2F_WORK": str(env.work / "g2f")})
    if check and r.returncode != 0:
        raise RuntimeError(f"g2f {args[0]} failed (exit {r.returncode}):\n{r.stdout}{r.stderr}")
    return r


def hook_listener(env: Env) -> None:
    """A tiny HTTP listener inside the PostgreSQL container's network namespace that records every request header.

    Webhook test deliveries from Forgejo reach it at 127.0.0.1:3002; nothing is exposed on the host."""
    script = r"""use IO::Socket::INET;
my $s = IO::Socket::INET->new(LocalAddr => '127.0.0.1', LocalPort => 3002, Listen => 5, ReuseAddr => 1) or die $!;
while (my $c = $s->accept) {
    my $len = 0;
    open(my $log, '>>', '/tmp/hook.log');
    while (my $l = <$c>) {
        $l =~ s/\r?\n$//;
        last if $l eq '';
        $len = $1 if $l =~ /^content-length:\s*(\d+)/i;
        print $log "$l\n";
    }
    print $log "--\n";
    close $log;
    read($c, my $body, $len) if $len;
    print $c "HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
    close $c;
}
"""
    subprocess.run(["podman", "exec", "-i", PG_NAME, "sh", "-c", "cat > /tmp/hook.pl"], input=script.encode(), check=True)
    sh(["podman", "exec", "-d", PG_NAME, "perl", "/tmp/hook.pl"])


def hook_log() -> str:
    return subprocess.run(["podman", "exec", PG_NAME, "sh", "-c", "cat /tmp/hook.log 2>/dev/null"],
                          capture_output=True, text=True).stdout


def phase_a(env: Env) -> dict:
    """Gitea with a runner, seeded; then dumps of the stopped instance."""
    from e2e.seed import Seed  # noqa: PLC0415
    (env.work / "gitea-data").mkdir()
    os.chmod(env.work / "gitea-data", 0o777)    # the image writes as a sub-uid; 'podman unshare' removes it again
    start_pg(env)
    start_gitea(env)
    create_admin(env)
    register_spare_runner(env)      # exits before the runner starts: at most three containers at once
    start_act_runner(env)
    state = Seed(GITEA_HOST, env.work, WEBAUTHN).run()
    dump_gitea(env)
    stop(env, "g2f-e2e-runner")
    stop(env, "g2f-e2e-gitea")
    return state


def restore_forgejo_db(env: Env) -> None:
    env.pg.exec(["pg_restore", "--no-owner", "--role=g2f", "-U", env.pg.user, "-d", "forgejo_target"],
                stdin_path=env.work / "g2f" / "forgejo.pgdump")


def start_forgejo(env: Env) -> None:
    e = {"GITEA__server__HTTP_PORT": "3001", "GITEA__server__ROOT_URL": "http://127.0.0.1:3001/",
         "GITEA__webhook__ALLOWED_HOST_LIST": "loopback", **ISOLATE}
    podman_run(env, "g2f-e2e-forgejo", FORGEJO_IMAGE,
               ["-v", f"{env.work / 'forgejo-work'}:/data/gitea:Z", *[a for k, v in e.items() for a in ("-e", f"{k}={v}")]])
    wait_http(f"{FORGEJO_HOST}/api/healthz", "g2f-e2e-forgejo")


def forgejo_cli(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["podman", "exec", "-u", "git", "g2f-e2e-forgejo", "forgejo", *args]
    return sh(cmd) if check else subprocess.run(cmd, capture_output=True, text=True)


def repo_id(prep: ScratchPG, full_name: str) -> int:
    import psycopg  # noqa: PLC0415
    with psycopg.connect(prep.dsn("gitea")) as c:
        return c.execute("select id from repository where lower_name = %s and owner_name = %s",
                         (full_name.split("/")[1], full_name.split("/")[0])).fetchone()[0]


def prove_seed(env: Env, prep: ScratchPG, seed: dict, rid: int) -> None:
    """The prepared Gitea database shows that seed steps without a visible effect took effect."""
    import psycopg  # noqa: PLC0415
    with psycopg.connect(prep.dsn("gitea")) as c:
        mode = c.execute("select everyone_access_mode from repo_unit where repo_id = %s and type = 5", (rid,)).fetchone()
        if not mode or mode[0] != 1:
            raise AssertionError(f"the wiki of acme/app has everyone_access_mode {mode}, the seed should set read (1)")
        urls = [u for (u,) in c.execute("select target_url from commit_status where sha = %s and creator_id = -2", (seed["c1"],))]
    if not any(f"/runs/{seed['run_a_id']}/" in u for u in urls) or seed["run_a_id"] == seed["run_a_index"]:
        raise AssertionError(f"Gitea links run A by ID {seed['run_a_id']} (index {seed['run_a_index']}); got {urls}")


def check_report(env: Env, prep: ScratchPG, seed: dict, rid: int) -> None:
    """Data that Forgejo cannot carry must be listed in report.md."""
    import psycopg  # noqa: PLC0415
    report = (env.work / "g2f" / "report.md").read_text()
    with psycopg.connect(prep.dsn("gitea")) as c:
        teams = c.execute("select count(*) from team where visibility <> 0").fetchone()[0]
        pb = c.execute("select id from protected_branch where repo_id = %s", (rid,)).fetchone()[0]
        issue = c.execute("select id from issue where repo_id = %s and index = %s", (rid, seed["time_estimate_issue"])).fetchone()[0]
        comment = c.execute("select id from comment where type = 38").fetchone()[0]
    wanted = [
        (f"{teams} teams were not public in Gitea", "team visibility note"),
        (f"`protected_branch.force_push_allowlist_user_i_ds` — branch protection setting has no Forgejo equivalent: rows {pb}", "force-push allow-list"),
        (f"`issue.time_estimate` — Forgejo has no time estimates: rows {issue}", "time estimate"),
        (f"time estimate change (Forgejo has no time estimates): 1 rows ({comment})", "time estimate comment"),
    ]
    missing = [what for text, what in wanted if text not in report]
    if missing:
        raise AssertionError(f"report.md does not list: {missing}")


def phase_b(env: Env, seed: dict) -> tuple[ScratchPG, str]:
    """prepare, convert (stops at the token restriction, then converts), files, config, bytea cross-check."""
    import psycopg  # noqa: PLC0415
    from g2f.verify import crosscheck_bytea  # noqa: PLC0415
    w = env.work
    g2f_work = WorkDir(w / "g2f")
    prep = prepare(w / "gitea.pgdump", g2f_work, name="g2f-e2e-prep", port=PREP_PORT)
    env.started.append("g2f-e2e-prep")
    app_ini = w / "gitea-work" / "conf" / "app.ini"
    repo_root = w / "gitea-work" / "data" / "gitea-repositories"
    rid = repo_id(prep, "acme/app")
    first = run_g2f(env, "convert", "--app-ini", str(app_ini), "--repo-root", str(repo_root), check=False)
    if not (first.returncode == 1 and f"repo {rid} restricts Actions token permissions" in first.stderr + first.stdout):
        raise AssertionError(f"the first convert must stop at acme/app (repo {rid}) because of its restricted Actions token "
                             f"permissions; exit {first.returncode}\n{first.stdout}{first.stderr}")
    prove_seed(env, prep, seed, rid)
    # stands in for the admin clearing the restriction in Gitea before the migration
    with psycopg.connect(prep.dsn("gitea")) as c:
        c.execute("""update repo_unit set config = ((config::jsonb) - 'token_permission_mode' - 'override_owner_config')::text
                     where repo_id = %s and type = 10""", (rid,))
    run_g2f(env, "convert", "--app-ini", str(app_ini), "--repo-root", str(repo_root))
    files = run_g2f(env, "files", str(w / "gitea-work"), str(w / "forgejo-work")).stdout
    (w / "files.out").write_text(files)
    (w / "forgejo-work" / "conf").mkdir(exist_ok=True)
    pwfile = w / "db-password"
    pwfile.write_text(env.pg.password)
    run_g2f(env, "config", str(app_ini), "--db-host", "127.0.0.1:5432", "--db-name", "forgejo_target",
            "--db-user", "g2f", "--db-passwd-file", str(pwfile), "--out", str(w / "forgejo-work" / "conf" / "app.ini"))
    diffs = crosscheck_bytea(prep, w / "gitea-db.sql")
    if diffs:
        raise AssertionError(f"bytea cross-check found differences: {diffs}")
    check_report(env, prep, seed, rid)
    return prep, files


def start_fj_runner(env: Env) -> None:
    """Old act_runner rows are history, new jobs run on forgejo-runner."""
    token = forgejo_cli("actions", "generate-runner-token").stdout.decode().strip().splitlines()[-1]
    podman_run(env, "g2f-e2e-fjrunner", FJ_RUNNER_IMAGE, ["--user", "0:0", "-w", "/tmp", "--entrypoint", "sh"],
               ["-c", f"forgejo-runner register --no-interactive --instance http://127.0.0.1:3001 --token {token} "
                      "--name e2e-fj --labels self-hosted:host && forgejo-runner daemon"])


def write_token(env: Env, name: str, out: str) -> Path:
    if name == "gitea":
        tok = gitea_cli("admin", "user", "generate-access-token", "--username", ADMIN, "--token-name", "e2e",
                        "--scopes", "all", "--raw").splitlines()[-1]
    else:
        tok = forgejo_cli("admin", "user", "generate-access-token", "--username", ADMIN, "--token-name", "e2e",
                          "--scopes", "all", "--raw").stdout.decode().strip().splitlines()[-1]
    path = env.work / out
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(tok + "\n")
    return path


def assert_cron_off(base: str, name: str, token: str) -> None:
    """No outward cron task is scheduled: a disabled one is not registered (update_mirrors without
    [mirror] ENABLED) or is listed with schedule "-"."""
    r = httpx.get(f"{base}/api/v1/admin/cron", params={"limit": 50}, headers={"Authorization": f"token {token}"},
                  timeout=30)
    r.raise_for_status()
    tasks, total = r.json(), r.headers.get("X-Total-Count")
    if total is None:
        raise AssertionError(f"{name}: admin cron list has no X-Total-Count header")
    if len(tasks) != int(total):
        raise AssertionError(f"{name}: admin cron list is paged ({len(tasks)} of {total})")
    sched = {t["name"]: t["schedule"] for t in tasks}
    # both are registered unconditionally, so a list without them was not read right
    if missing := {"sync_external_users", "update_checker"} - sched.keys():
        raise AssertionError(f"{name}: admin cron list lacks {', '.join(sorted(missing))}")
    if on := [t for t in OUTWARD_CRON if sched.get(t, "-") != "-"]:
        raise AssertionError(f"{name} schedules outward cron tasks: {', '.join(on)}")


def wait_run_done(run_index: int, timeout: int = 300) -> None:
    c = httpx.Client(base_url=FORGEJO_HOST, timeout=60)
    c.post("/user/login", data={"user_name": ADMIN, "password": ADMIN_PASS})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = c.post(f"/acme/app/actions/runs/{run_index}/jobs/0", json={"logCursors": []})
        if r.status_code == 200 and r.json()["state"]["run"]["done"]:
            return
        time.sleep(3)
    raise RuntimeError(f"run {run_index} on Forgejo did not finish in {timeout}s")


def phase_c(env: Env, seed: dict, files: str) -> str:
    from e2e import check  # noqa: PLC0415
    restore_forgejo_db(env)
    start_forgejo(env)
    hook_listener(env)
    doctor = forgejo_cli("doctor", "check", "--all", check=False)
    forgejo_cli("admin", "regenerate", "hooks")
    start_fj_runner(env)
    token_file = write_token(env, "forgejo", "forgejo.token")
    assert_cron_off(FORGEJO_HOST, "Forgejo", token_file.read_text().strip())
    check.phase_c(FORGEJO_HOST, env.work, seed, files, env.pg.dsn("forgejo_target"), SECRET_KEY,
                  token_file.read_text().strip(), doctor.returncode, hook_log, WEBAUTHN, wait_run_done)
    return str(token_file)


def phase_d(env: Env) -> None:
    from e2e import check  # noqa: PLC0415
    stop(env, "g2f-e2e-fjrunner")
    start_gitea(env)
    gitea_token = write_token(env, "gitea", "gitea.token")
    assert_cron_off(GITEA_HOST, "Gitea", gitea_token.read_text().strip())
    r = run_g2f(env, "verify", "--gitea-url", GITEA_HOST, "--forgejo-url", FORGEJO_HOST,
                "--gitea-token-file", str(gitea_token), "--forgejo-token-file", str(env.work / "forgejo.token"),
                "--root-url", "http://127.0.0.1:3000/", "--forgejo-dsn", env.pg.dsn("forgejo_target"), check=False)
    (env.work / "verify.out").write_text(r.stdout + r.stderr)
    if "differences:" not in r.stdout:
        raise AssertionError(f"g2f verify did not finish (exit {r.returncode}):\n{r.stdout}{r.stderr}")
    check.phase_d(r.stdout, r.returncode)


def run_all(env: Env) -> None:
    seed = phase_a(env)
    prep, files = phase_b(env, seed)
    stop(env, "g2f-e2e-prep")
    failed = None
    try:
        phase_c(env, seed, files)
    except AssertionError as e:         # phase D still runs, so one run shows every failure
        failed = e
    phase_d(env)
    if failed:
        raise failed
    print("e2e: all checks passed")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, default=os.environ.get("G2F_E2E_WORK"),
                    help="empty work directory outside any git repository (default: $G2F_E2E_WORK)")
    ap.add_argument("--keep", action="store_true", help="leave the containers running when the run ends")
    args = ap.parse_args()
    if args.work is None:
        ap.error("give --work DIR or set G2F_E2E_WORK")
    work = WorkDir(args.work).path
    if any(work.iterdir()):
        print(f"e2e: {work} is not empty; remove it first (files written by containers need "
              f"'podman unshare rm -rf {work}/*')", file=sys.stderr)
        return 2
    env = Env(work, ScratchPG(PG_NAME, PG_PORT, publish=("127.0.0.1:35451:3000", "127.0.0.1:35452:3001",
                                                         "127.0.0.1:35453:8080"), secret_dir=work), [])
    try:
        run_all(env)
    except BaseException:
        for n in list(env.started):
            print(f"--- log tail of {n}", file=sys.stderr)
            print(logs(n), file=sys.stderr)
        raise
    finally:
        if not args.keep:
            for n in reversed(list(env.started)):
                stop(env, n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
