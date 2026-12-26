"""Exclusive local input lease shared by all live entry points."""
import os
from pathlib import Path
from functools import wraps


class InputBusy(RuntimeError):
    pass


class InputLease:
    def __init__(self, path=None):
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".config")
        self.path = Path(path) if path else root / "GBF-RaidDesk" / "input.lock"
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open("a+b")
        try:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            stream.close()
            raise InputBusy("另一個 GBF 入口正在操作，請先停止它。") from exc
        self.file = stream
        return self

    def __exit__(self, *exc):
        if self.file is not None:
            self.file.close()
            self.file = None


def exclusive_input(func):
    @wraps(func)
    def wrapped(*args, **kwargs):
        with InputLease():
            return func(*args, **kwargs)
    return wrapped
