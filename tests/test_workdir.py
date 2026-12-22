import os, stat
import pytest
from g2f.workdir import WorkDir, WorkDirError

def test_creates_0700(tmp_path):
    wd = WorkDir(tmp_path / "w")
    assert stat.S_IMODE(os.stat(wd.path).st_mode) == 0o700

def test_refuses_loose_permissions(tmp_path):
    p = tmp_path / "loose"; p.mkdir(mode=0o755); os.chmod(p, 0o755)
    with pytest.raises(WorkDirError, match="0700"):
        WorkDir(p)

def test_refuses_inside_git_repo(tmp_path):
    (tmp_path / ".git").mkdir()
    with pytest.raises(WorkDirError, match="git"):
        WorkDir(tmp_path / "w")

def test_state_roundtrip(tmp_path):
    wd = WorkDir(tmp_path / "w")
    wd.save_state({"container": "g2f-pg", "port": 35440})
    assert wd.load_state()["port"] == 35440
    assert stat.S_IMODE(os.stat(wd.state_file).st_mode) == 0o600


def test_save_state_tightens_an_existing_loose_file(tmp_path):
    wd = WorkDir(tmp_path / "w")
    wd.state_file.write_text("{}")
    os.chmod(wd.state_file, 0o644)
    wd.save_state({"password": "x"})
    assert stat.S_IMODE(os.stat(wd.state_file).st_mode) == 0o600
