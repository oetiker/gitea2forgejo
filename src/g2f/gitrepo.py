"""Workflow file lookup in bare repositories."""
import re
import subprocess
from pathlib import Path

_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")


def repo_git_dir(repo_root: Path, owner: str, name: str) -> Path:
    return Path(repo_root) / owner.lower() / f"{name.lower()}.git"


def _git(git_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "--git-dir", str(git_dir), *args],
                          capture_output=True, stdin=subprocess.DEVNULL)


def find_workflow_dir(git_dir: Path, sha: str, workflow_id: str, dirs: list[str]) -> str | None:
    """First entry of dirs that holds workflow_id at sha.

    None when the repository directory or the commit is missing, or the file is in none of dirs.
    Raises RuntimeError when git cannot use an existing directory (not a repository, dubious
    ownership, corruption): that affects every run and must not look like "file not found".
    """
    if not Path(git_dir).is_dir() or not _SHA.fullmatch(sha or ""):
        return None
    r = _git(git_dir, "rev-parse", "--git-dir")
    if r.returncode != 0:
        raise RuntimeError(f"git cannot use {git_dir}: {r.stderr.decode(errors='replace').strip()}")
    if _git(git_dir, "cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
        return None
    for d in dirs:
        if _git(git_dir, "cat-file", "-e", f"{sha}:{d}/{workflow_id}").returncode == 0:
            return d
    return None
