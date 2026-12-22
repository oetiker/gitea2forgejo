"""Throw-away PostgreSQL in podman, and the pg_dump custom-format header."""
import os
import re
import secrets
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import psycopg


class ScratchPGError(Exception):
    pass


@dataclass
class ScratchPG:
    name: str
    port: int
    image: str = "docker.io/library/postgres:16"
    user: str = "g2f"
    password: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    cpus: str = "1"
    publish: tuple[str, ...] = ()
    secret_dir: Path | None = None      # 0700 directory that receives the password file

    def start(self) -> None:
        exists = subprocess.run(["podman", "container", "exists", self.name])
        if exists.returncode == 0:
            raise ScratchPGError(f"container {self.name} already exists; stop it with 'podman stop {self.name}'")
        if self.secret_dir is None:
            raise ScratchPGError("secret_dir is required: the password goes to a file there, never to a command line")
        pwfile = Path(self.secret_dir) / f"{self.name}.pgpass"
        fd = os.open(pwfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(self.password)
        subprocess.run(
            ["podman", "run", "-d", "--rm", "--name", self.name, "--cpus", self.cpus, "--memory", "2g",
             "-p", f"127.0.0.1:{self.port}:5432", *[a for p in self.publish for a in ("-p", p)],
             "-e", f"POSTGRES_USER={self.user}", "-e", "POSTGRES_PASSWORD_FILE=/run/g2f-pgpass",
             "-v", f"{pwfile}:/run/g2f-pgpass:ro,Z", "-e", "POSTGRES_DB=postgres", self.image],
            check=True, capture_output=True)
        try:
            self.wait_ready()
        except BaseException:
            self.stop(check=False)
            raise

    def wait_ready(self, timeout: int = 90) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with psycopg.connect(self.dsn("postgres"), connect_timeout=2) as c:
                    c.execute("select 1")
                    return
            except psycopg.OperationalError:
                time.sleep(1)
        raise ScratchPGError(f"{self.name} did not become ready in {timeout}s")

    def stop(self, check: bool = True) -> None:
        subprocess.run(["podman", "stop", self.name], check=check, capture_output=True)

    def dsn(self, db: str) -> str:
        return f"host=127.0.0.1 port={self.port} user={self.user} password={self.password} dbname={db}"

    def exec(self, args: list[str], stdin_path: Path | None = None) -> bytes:
        # "-e PGPASSWORD" without a value takes it from our environment, so it stays out of 'ps'
        cmd = ["podman", "exec", "-i", "-e", "PGPASSWORD", self.name, *args]
        env = {**os.environ, "PGPASSWORD": self.password}
        if stdin_path is None:
            return subprocess.run(cmd, check=True, capture_output=True, env=env).stdout
        with open(stdin_path, "rb") as f:
            return subprocess.run(cmd, check=True, capture_output=True, stdin=f, env=env).stdout

    def create_db(self, db: str, template: str | None = None) -> None:
        self.exec(["createdb", "-U", self.user, *(["-T", template] if template else []), db])

    def pg_dump(self, db: str, out: Path) -> None:
        with os.fdopen(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            os.fchmod(f.fileno(), 0o600)        # O_CREAT mode does not apply to an existing file
            subprocess.run(["podman", "exec", self.name, "pg_dump", "-Fc", "--no-owner", "--no-acl",
                            "-U", self.user, db], check=True, stdout=f)


def dump_major_version(path: Path) -> int:
    """Major version of the PostgreSQL server that a custom-format dump comes from."""
    try:
        return _dump_major_version(path)
    except (IndexError, UnicodeDecodeError):
        raise ValueError(f"{path} is not a complete pg_dump custom format archive") from None


def _dump_major_version(path: Path) -> int:
    """Read 'Dumped from database version' from a custom-format archive header
    (pg_backup_archiver.c ReadHead, archive versions 1.10 to 1.16)."""
    with open(path, "rb") as f:
        head = f.read(4096)
    if head[:5] != b"PGDMP":
        raise ValueError(f"{path} is not a pg_dump custom format archive")
    vmaj, vmin = head[5], head[6]
    int_size = head[8]
    pos = 11  # magic(5) vmaj vmin vrev intSize offSize format

    def read_int() -> int:
        nonlocal pos
        sign = head[pos]
        val = int.from_bytes(head[pos + 1:pos + 1 + int_size], "little")
        pos += 1 + int_size
        return -val if sign else val

    def read_str() -> str:
        nonlocal pos
        n = read_int()
        if n < 0:
            return ""
        s = head[pos:pos + n].decode()
        pos += n
        return s

    if (vmaj, vmin) >= (1, 15):
        pos += 1  # compression algorithm byte
    else:
        read_int()  # compression level
    for _ in range(7):  # creation time struct tm
        read_int()
    read_str()  # database name
    remote = read_str()  # server version, e.g. "16.15 (Ubuntu 16.15-1.pgdg22.04+2)"
    m = re.match(r"(\d+)", remote)
    if not m:
        raise ValueError(f"{path} is not a complete pg_dump custom format archive")
    return int(m.group(1))
