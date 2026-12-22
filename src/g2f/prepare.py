"""g2f prepare: restore the Gitea dump, let Forgejo create its schema."""
import os
import subprocess
from pathlib import Path

from g2f.scratchpg import ScratchPG, dump_major_version
from g2f.workdir import WorkDir

# codeberg.org has deleted the image of this version; code.forgejo.org is the mirror of the Forgejo project.
FORGEJO_IMAGE = "code.forgejo.org/forgejo/forgejo:16.0.5"
# This app.ini only serves "forgejo migrate" on the empty scratch database. SECRET_KEY and INTERNAL_TOKEN are
# dummies; nothing is encrypted or signed with them.
APP_INI = """APP_NAME = g2f-schema
RUN_MODE = prod
[database]
DB_TYPE = postgres
HOST = 127.0.0.1:5432
NAME = {db}
USER = {user}
PASSWD = {password}
[security]
INSTALL_LOCK = true
SECRET_KEY = g2f-schema-only
INTERNAL_TOKEN = eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJuYmYiOjE3MDAwMDAwMDB9.g2fschemaonlyg2fschemaonlyg2fschema
[log]
LEVEL = Warn
"""


class ForgejoMigrateError(Exception):
    pass


def create_forgejo_schema(pg: ScratchPG, db: str, work: Path, image: str = FORGEJO_IMAGE) -> None:
    d = work / f"forgejo-migrate-{db}"
    (d / "data").mkdir(parents=True, exist_ok=True)
    os.chmod(d / "data", 0o777)  # the image runs as uid 1000; the 0700 work dir still protects it
    ini = d / "app.ini"
    ini.write_text(APP_INI.format(db=db, user=pg.user, password=pg.password))
    os.chmod(ini, 0o600)
    # the image runs as uid 1000, which is a sub-uid on the host; give it the file, keep everyone else out
    subprocess.run(["podman", "unshare", "chown", "1000:1000", str(ini)], check=True, capture_output=True)
    try:
        subprocess.run(
            ["podman", "run", "--rm", "--network", f"container:{pg.name}", "--cpus", "1", "--memory", "2g",
             "--user", "1000:1000", "-v", f"{ini}:/etc/fj/app.ini:Z", "-v", f"{d / 'data'}:/data:Z",
             "--entrypoint", "/usr/local/bin/forgejo", image,
             "migrate", "--config", "/etc/fj/app.ini", "--work-path", "/data"],
            check=True, capture_output=True)
    except subprocess.CalledProcessError as e:
        raise ForgejoMigrateError(
            f"forgejo migrate failed (exit {e.returncode}): {(e.stderr or b'').decode(errors='replace')}") from e
    finally:
        # Forgejo wrote files as a sub-uid; only 'podman unshare' may delete them.
        subprocess.run(["podman", "unshare", "rm", "-rf", str(d / "data")], check=False)
        subprocess.run(["podman", "unshare", "rm", "-f", str(ini)], check=False)     # holds the scratch DB password
        (d / "data").mkdir(exist_ok=True)


def prepare(dump: Path, work: WorkDir, name: str = "g2f-pg", port: int = 35440,
            image: str = FORGEJO_IMAGE) -> ScratchPG:
    major = dump_major_version(dump)
    pg = ScratchPG(name=name, port=port, image=f"docker.io/library/postgres:{major}",
                   secret_dir=work.path)
    pg.start()
    try:
        pg.create_db("gitea")
        pg.create_db("forgejo")
        pg.exec(["pg_restore", "--no-owner", "--no-acl", "-U", pg.user, "-d", "gitea"], stdin_path=dump)
        create_forgejo_schema(pg, "forgejo", work.path, image)
        work.save_state({"container": pg.name, "port": pg.port, "image": pg.image, "major": major,
                         "dump": str(dump), "password": pg.password})
    except BaseException:
        pg.stop(check=False)
        raise
    return pg


def pg_from_state(work: WorkDir) -> ScratchPG:
    s = work.load_state()
    return ScratchPG(name=s["container"], port=s["port"], image=s["image"], password=s["password"])
