import subprocess

import pytest

from g2f.gitrepo import find_workflow_dir, repo_git_dir

def make_repo(tmp_path, path):
    work = tmp_path / "w"; work.mkdir()
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    (work / path).parent.mkdir(parents=True)
    (work / path).write_text("on: push\n")
    subprocess.run(["git", "-C", str(work), "add", "."], check=True)
    subprocess.run(["git", "-C", str(work), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"], check=True)
    bare = tmp_path / "root" / "op" / "x.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True)
    sha = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    return bare, sha

def test_finds_github_dir(tmp_path):
    bare, sha = make_repo(tmp_path, ".github/workflows/ci.yml")
    assert find_workflow_dir(bare, sha, "ci.yml", [".gitea/workflows", ".github/workflows"]) == ".github/workflows"

def test_first_listed_dir_wins(tmp_path):
    bare, sha = make_repo(tmp_path, ".github/workflows/ci.yml")
    assert find_workflow_dir(bare, sha, "ci.yml", [".github/workflows", ".gitea/workflows"]) == ".github/workflows"

def test_workflow_file_absent(tmp_path):
    bare, sha = make_repo(tmp_path, ".github/workflows/ci.yml")
    assert find_workflow_dir(bare, sha, "other.yml", [".gitea/workflows", ".github/workflows"]) is None

def test_workflow_dir_missing_commit(tmp_path):
    bare, _ = make_repo(tmp_path, ".github/workflows/ci.yml")
    assert find_workflow_dir(bare, "0" * 40, "ci.yml", [".github/workflows"]) is None

def test_workflow_dir_empty_sha(tmp_path):
    bare, _ = make_repo(tmp_path, ".github/workflows/ci.yml")
    assert find_workflow_dir(bare, "", "ci.yml", [".github/workflows"]) is None

def test_repo_git_dir_lowercases(tmp_path):
    assert repo_git_dir(tmp_path, "OP", "Repo") == tmp_path / "op" / "repo.git"

def test_workflow_dir_missing_repo(tmp_path):
    assert find_workflow_dir(tmp_path / "nope.git", "a" * 40, "ci.yml", [".gitea/workflows"]) is None

def test_invalid_sha(tmp_path):
    bare, _ = make_repo(tmp_path, ".github/workflows/ci.yml")
    for bad in ("abc", "--batch", "HEAD", "G" * 40):
        assert find_workflow_dir(bare, bad, "ci.yml", [".github/workflows"]) is None

def test_non_repo_dir_raises(tmp_path):
    d = tmp_path / "empty.git"; d.mkdir()
    with pytest.raises(RuntimeError):
        find_workflow_dir(d, "a" * 40, "ci.yml", [".github/workflows"])

def test_corrupt_repo_raises(tmp_path):
    bare, sha = make_repo(tmp_path, ".github/workflows/ci.yml")
    (bare / "HEAD").write_text("garbage\n")
    with pytest.raises(RuntimeError):
        find_workflow_dir(bare, sha, "ci.yml", [".github/workflows"])
