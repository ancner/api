"""Bound temporary setup credential; only prepare may deliver it to operator logs."""

import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import sys
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from appliance.storage import atomic, locked, parse_state, read, require

SOURCE = "generated_v1"
FILENAME = "setup-code.json"
PREFIX = "API_INITIAL_SETUP_CODE="
PENDING = {"CONFIGURED", "DEPENDENCIES_READY", "SCHEMA_READY", "KEYS_BOUND", "SETUP_PENDING"}


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value = dict(pairs)
    require(len(value) == len(pairs))
    return value


def read_code(directory: Path) -> dict[str, Any]:
    descriptor = os.open(
        directory / FILENAME,
        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
    )
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 1024)
        require(stat.S_IMODE(info.st_mode) == 0o400 and info.st_uid == 10001)
        value: dict[str, Any] = json.loads(source.read(1025), object_pairs_hook=unique_object)
    require(isinstance(value, dict))
    require(set(value) == {"version", "installation_id", "code"})
    require(type(value["version"]) is int and value["version"] == 1)
    identifier, code = value["installation_id"], value["code"]
    require(isinstance(identifier, str) and str(UUID(identifier)) == identifier)
    require(UUID(identifier).version == 4)
    require(isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_-]{64}", code))
    require(len(set(code)) >= 12)
    require(
        not any(word in code.lower() for word in ("replace", "change_me", "example", "placeholder"))
    )
    return value


def create_or_recover(directory: Path) -> dict[str, Any]:
    if not os.path.lexists(directory / FILENAME):
        while True:
            code = secrets.token_urlsafe(48)
            if len(set(code)) >= 12 and not any(
                word in code.lower() for word in ("replace", "change_me", "example", "placeholder")
            ):
                break
        atomic(
            directory / FILENAME,
            {"version": 1, "installation_id": str(uuid4()), "code": code},
            10001,
        )
    return read_code(directory)


def bound_code(directory: Path, public: dict[str, Any]) -> str:
    value = read_code(directory)
    require(value["installation_id"] == public["installation_id"])
    require(
        hmac.compare_digest(
            hashlib.sha256(value["code"].encode()).hexdigest(), public["setup_hash"]
        )
    )
    return str(value["code"])


def validate_pending(directory: Path, public: dict[str, Any]) -> None:
    if "setup_source" not in public:
        return
    require(public["setup_source"] == SOURCE)
    state = parse_state(read(directory / "state.json", 10001))
    if not state["consumed"]:
        bound_code(directory, public)


def deliver(directory: Path, public: dict[str, Any]) -> None:
    if "setup_source" not in public:
        return
    require(public["setup_source"] == SOURCE)
    try:
        with locked(directory, ".setup.lock", owner=10001):
            state = parse_state(read(directory / "state.json", 10001))
            if state["phase"] not in PENDING:
                return
            code = bound_code(directory, public)
            # Approved narrow exception: this exact line is only emitted by prepare.
            print(PREFIX + code, flush=True)
            print(
                "First administrator setup only; keep this code private. It expires on consumption."
            )
    except BlockingIOError:
        print("Automatic setup delivery deferred; setup in progress; private values suppressed.")


def cleanup(directory: Path, public: dict[str, Any]) -> bool:
    if public.get("setup_source") != SOURCE:
        return True
    confirmed = False
    try:
        state = parse_state(read(directory / "state.json", 10001))
        require(state == {"phase": "READY", "consumed": True})
        confirmed = True
        if os.path.lexists(directory / FILENAME):
            bound_code(directory, public)
            (directory / FILENAME).unlink(missing_ok=True)
            descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        return True
    except FileNotFoundError:
        if confirmed:
            return True  # Another completed-status reader removed the fixed file.
        print(
            "Automatic setup credential cleanup pending; private values suppressed.",
            file=sys.stderr,
        )
        return False
    except (OSError, ValueError):
        print(
            "Automatic setup credential cleanup pending; private values suppressed.",
            file=sys.stderr,
        )
        return False
