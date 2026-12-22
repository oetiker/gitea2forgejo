"""The 0700 work directory that holds dumps, secrets and state."""
import json
import os
import stat
from pathlib import Path


class WorkDirError(Exception):
    pass


class WorkDir:
    def __init__(self, path: Path):
        self.path = Path(path).resolve()
        for parent in [self.path, *self.path.parents]:
            if (parent / ".git").exists():
                raise WorkDirError(f"{self.path} is inside a git repository ({parent}); work data must never be committed")
        if not self.path.exists():
            self.path.mkdir(parents=True, mode=0o700)
            os.chmod(self.path, 0o700)
        mode = stat.S_IMODE(os.stat(self.path).st_mode)
        if mode != 0o700:
            raise WorkDirError(f"{self.path} has mode {mode:o}; it must be 0700")
        self.state_file = self.path / "state.json"

    @classmethod
    def default(cls) -> "WorkDir":
        if not (path := os.environ.get("G2F_WORK")):
            raise WorkDirError("no work directory given; use --work DIR or set G2F_WORK")
        return cls(Path(path))

    def load_state(self) -> dict:
        try:
            return json.loads(self.state_file.read_text())
        except FileNotFoundError:
            raise WorkDirError(f"{self.state_file} does not exist; run g2f prepare first") from None
        except json.JSONDecodeError:
            raise WorkDirError(f"{self.state_file} is damaged; run g2f prepare again") from None

    def save_state(self, data: dict) -> None:
        fd = os.open(self.state_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o600)        # O_CREAT mode does not apply to an existing file
            json.dump(data, f, indent=2)
