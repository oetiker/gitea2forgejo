"""The scratch PostgreSQL password is random and never appears on a command line."""
import stat
import subprocess

import pytest

from g2f.scratchpg import ScratchPG, ScratchPGError


def test_password_is_random_per_instance():
    a, b = ScratchPG("a", 1), ScratchPG("b", 2)
    assert a.password != b.password and len(a.password) >= 24 and a.password != "g2f"


def test_start_passes_the_password_by_file(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 1 if cmd[:3] == ["podman", "container", "exists"] else 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    pg = ScratchPG("g2f-x", 35999, secret_dir=tmp_path)
    monkeypatch.setattr(pg, "wait_ready", lambda: None)
    pg.start()
    run_cmd = next(c for c, _ in calls if c[:2] == ["podman", "run"])
    assert pg.password not in " ".join(run_cmd)
    assert any(a.startswith("POSTGRES_PASSWORD_FILE=") for a in run_cmd)
    pwfile = tmp_path / "g2f-x.pgpass"
    assert pwfile.read_text() == pg.password and stat.S_IMODE(pwfile.stat().st_mode) == 0o600


def test_exec_keeps_the_password_off_the_command_line(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw.get("env")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    pg = ScratchPG("g2f-x", 35999)
    pg.exec(["psql", "-c", "select 1"])
    assert pg.password not in " ".join(seen["cmd"]) and seen["env"]["PGPASSWORD"] == pg.password


def test_start_without_secret_dir_is_refused(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, b"", b""))
    with pytest.raises(ScratchPGError, match="secret_dir"):
        ScratchPG("g2f-x", 35999).start()
