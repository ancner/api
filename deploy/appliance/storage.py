"""Private bounded files, atomic state, and Linux process locks."""

import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4


def require(condition: object) -> None:
    if not condition:
        raise ValueError("Deployment state rejected; values suppressed")


def parse_state(raw: bytes | str) -> dict[str, Any]:
    value: dict[str, Any] = json.loads(raw)
    require(isinstance(value, dict) and set(value) == {"phase", "consumed"})
    require(
        value["phase"]
        in {
            "CONFIGURED",
            "DEPENDENCIES_READY",
            "SCHEMA_READY",
            "KEYS_BOUND",
            "SETUP_PENDING",
            "CREATING_ADMIN",
            "READY",
        }
    )
    require(type(value["consumed"]) is bool)
    require(value["consumed"] == (value["phase"] == "READY"))
    return value


def read(path: str | Path, owner: int | None = None) -> bytes:
    path = Path(path)
    descriptor = os.open(
        path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    )
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 262144)
        require(info.st_mode & 0o077 == 0)
        if owner is not None and os.name == "posix":
            require(info.st_uid == owner)
        value = source.read(262145)
        require(len(value) <= 262144)
        return value


def atomic(path: str | Path, value: object, owner: int | None = None) -> None:
    path = Path(path)
    require(path.parent.is_dir() and not path.parent.is_symlink())
    require(not path.is_symlink())
    temporary = path.parent / (".next-" + uuid4().hex)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as target:
            target.write(json.dumps(value, sort_keys=True).encode())
            target.flush()
            os.fsync(target.fileno())
            os.fchmod(target.fileno(), 0o400)
            if owner is not None:
                os.fchown(target.fileno(), owner, owner)
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def locked(directory: Path, name: str = ".lock", owner: int | None = None) -> Iterator[None]:
    import fcntl

    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(Path(directory) / name, flags | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
    except FileExistsError:
        descriptor = os.open(Path(directory) / name, flags)
        created = False
    try:
        if created and owner is not None:
            os.fchown(descriptor, owner, owner)
        info = os.fstat(descriptor)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_mode & 0o077 == 0)
        if owner is not None:
            require(info.st_uid == owner and stat.S_IMODE(info.st_mode) == 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)
