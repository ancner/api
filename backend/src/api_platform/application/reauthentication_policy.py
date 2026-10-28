"""Whether sensitive actions require a password check made within the last few minutes."""

import os


def reauthentication_required() -> bool:
    """On by default; only an explicit API_REAUTH_REQUIRED=false turns it off.

    The local development launcher disables it so a single developer is not prompted
    repeatedly. The explicit /auth/reauthenticate endpoint itself is unchanged.
    """
    return os.environ.get("API_REAUTH_REQUIRED", "true").strip().lower() != "false"
