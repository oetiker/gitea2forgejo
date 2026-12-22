"""g2f files."""
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from g2f.db import dicts

COPY_DIRS = ["data/attachments", "data/avatars", "data/repo-avatars", "data/packages", "data/lfs",
             "data/actions_log", "data/actions_artifacts", "data/jwt", "data/gitea-repositories", "data/ssh"]
SKIP_DIRS = ["data/queues", "data/sessions", "data/indexers", "data/repo-archive", "data/tmp"]
ARTIFACTS_DIR = "data/actions_artifacts"
CUSTOM_DIR = "custom"
# Forgejo stores a log in DBFS under "<number of slashes>:" + "actions_log/<log_filename>"
# (models/dbfs/dbfile.go buildPath, modules/actions/log.go DBFSPrefix).
DBFS_PREFIX = "actions_log/"
# Artifact statuses with a file on disk: upload pending, confirmed, error (models/actions/artifact.go).
ARTIFACT_FILE_STATUSES = (1, 2, 3)


class FilesError(Exception):
    pass


def artifact_paths(fconn) -> set[str]:
    """storage_path of every artifact row; it is relative to the artifact storage root, data/actions_artifacts."""
    return {r["storage_path"] for r in dicts(fconn, "SELECT storage_path FROM action_artifact")
            if r["storage_path"]}


@dataclass
class CopyResult:
    copied: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)       # files inside copied dirs, relative to the work dir
    not_present: list[str] = field(default_factory=list)    # COPY_DIRS entries absent from the source
    skipped: list[str] = field(default_factory=list)        # SKIP_DIRS entries found in the source
    not_copied: list[str] = field(default_factory=list)     # data/ entries in neither list


def copy_work_dir(gitea: Path, forgejo: Path, custom: Path | None = None,
                  artifacts: set[str] | None = None) -> CopyResult:
    """Copy the work directory and report what was not copied.

    custom: Gitea custom directory (default gitea/custom), copied to forgejo/custom without conf/app.ini
    (the unconverted Gitea config; g2f config writes the Forgejo one).
    artifacts: storage paths referenced by the Forgejo action_artifact table; files under
    data/actions_artifacts that are not in this set are left out. None copies them all.
    """
    res = CopyResult()
    plan = [(gitea / d, forgejo / d, d) for d in COPY_DIRS]
    plan.append((custom if custom is not None else gitea / CUSTOM_DIR, forgejo / CUSTOM_DIR, CUSTOM_DIR))
    res.not_present = [d for src, _, d in plan if not src.exists()]
    plan = [p for p in plan if p[0].exists()]
    clash = [d for _, dst, d in plan if dst.exists() or dst.is_symlink()]
    if clash:
        raise FilesError("refusing to overwrite existing target: " + ", ".join(clash))
    known = {Path(d).name for d in COPY_DIRS + SKIP_DIRS}
    data = gitea / "data"
    if data.is_dir():
        for e in sorted(data.iterdir()):
            if f"data/{e.name}" in SKIP_DIRS:
                res.skipped.append(f"data/{e.name}")
            elif e.name not in known:
                res.not_copied.append(f"data/{e.name}")
    for src, dst, d in plan:
        ignore = None
        if d == ARTIFACTS_DIR and artifacts is not None:
            def ignore(directory, names, src=src, d=d):
                rel = Path(directory).relative_to(src)
                skipped = [n for n in names
                           if not (Path(directory) / n).is_dir() and (rel / n).as_posix() not in artifacts]
                res.left_out.extend(f"{d}/{(rel / n).as_posix()}" for n in skipped)
                return skipped
        elif d == CUSTOM_DIR:
            def ignore(directory, names, src=src):
                if Path(directory) == src / "conf" and "app.ini" in names:
                    res.left_out.append(f"{CUSTOM_DIR}/conf/app.ini")
                    return ["app.ini"]
                return []
        try:
            shutil.copytree(src, dst, symlinks=True, ignore=ignore)
        except (OSError, shutil.Error) as e:
            done = ", ".join(res.copied) or "none"
            raise FilesError(f"copying {d} failed: {e}; {dst} is incomplete, remove it before a rerun "
                             f"(complete: {done})") from e
        res.copied.append(d)
    res.left_out.sort()
    return res


def missing_files(fconn, data: Path) -> list[str]:
    out = []
    for r in dicts(fconn, "SELECT id, uuid FROM attachment"):
        u = str(r["uuid"]); rel = f"attachments/{u[0]}/{u[1]}/{u}"
        if not (data / rel).exists():
            out.append(f"attachment {r['id']}: {rel}")
    for r in dicts(fconn, "SELECT id, oid FROM lfs_meta_object"):
        o = r["oid"]; rel = f"lfs/{o[0:2]}/{o[2:4]}/{o[4:]}"
        if not (data / rel).exists():
            out.append(f"lfs_meta_object {r['id']}: {rel}")
    for r in dicts(fconn, "SELECT id, hash_sha256 FROM package_blob"):
        h = r["hash_sha256"]; rel = f"packages/{h[0:2]}/{h[2:4]}/{h}"
        if not (data / rel).exists():
            out.append(f"package_blob {r['id']}: {rel}")
    dbfs = {r["full_path"] for r in dicts(fconn, "SELECT full_path FROM dbfs_meta")}
    for r in dicts(fconn, "SELECT id, log_filename, log_in_storage, log_expired FROM action_task WHERE log_filename <> ''"):
        if r["log_expired"]:
            continue
        if r["log_in_storage"]:
            rel = f"actions_log/{r['log_filename']}"
            if not (data / rel).exists():
                out.append(f"action_task {r['id']}: {rel}")
        else:
            name = DBFS_PREFIX + r["log_filename"]
            if f"{name.count('/')}:{name}" not in dbfs:
                out.append(f"action_task {r['id']}: DBFS {name}")
    for r in dicts(fconn, "SELECT id, status, storage_path FROM action_artifact WHERE status = ANY(%s)",
                   list(ARTIFACT_FILE_STATUSES)):
        rel = f"actions_artifacts/{r['storage_path']}"
        if not r["storage_path"]:
            if r["status"] == 2:      # confirmed without a stored file
                out.append(f"action_artifact {r['id']}: no storage_path")
        elif not (data / rel).exists():
            out.append(f"action_artifact {r['id']}: {rel}")
    return out


def list_custom(gitea: Path, custom: Path | None = None) -> list[str]:
    root = custom if custom is not None else gitea / CUSTOM_DIR
    if not root.exists():
        return []
    return sorted(f"{CUSTOM_DIR}/{p.relative_to(root).as_posix()}" for p in root.rglob("*") if p.is_file())
