"""Identity input rules; passwords are never normalized or echoed in errors."""

import re


class InvalidPassword(ValueError):
    def __init__(self) -> None:
        super().__init__("Password does not satisfy policy")


def normalize_username(value: str) -> str:
    username = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,63}", username, flags=re.ASCII):
        raise ValueError("Invalid username")
    return username


def validate_password(value: str, username: str, blocked: frozenset[str]) -> None:
    if not 15 <= len(value) <= 128:
        raise InvalidPassword
    folded = value.casefold()
    if folded in blocked or normalize_username(username) in folded or "api" in folded:
        raise InvalidPassword
