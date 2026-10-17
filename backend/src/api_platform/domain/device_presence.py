"""Pure observation rules; presence never authorizes business operations."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal


@dataclass(frozen=True)
class PresenceObservation:
    state: Literal["unreported", "online", "offline", "unknown"]
    last_heartbeat_at: datetime | None
    reason: Literal["device_disabled", "clock_anomaly"] | None = None


def observe_presence(
    *,
    status: str,
    auth_epoch: int,
    heartbeat_epoch: int | None,
    last_heartbeat_at: datetime | None,
    checked_at: datetime,
    offline_after_seconds: int = 180,
) -> PresenceObservation:
    if (
        status not in {"active", "disabled"}
        or type(auth_epoch) is not int
        or not 1 <= auth_epoch <= 9223372036854775807
        or type(offline_after_seconds) is not int
        or not 30 <= offline_after_seconds <= 3600
        or checked_at.utcoffset() is None
        or (heartbeat_epoch is None) != (last_heartbeat_at is None)
        or (
            heartbeat_epoch is not None
            and (
                type(heartbeat_epoch) is not int or not 1 <= heartbeat_epoch <= 9223372036854775807
            )
        )
        or (last_heartbeat_at is not None and last_heartbeat_at.utcoffset() is None)
    ):
        raise ValueError("Invalid presence observation facts")
    recent = (
        last_heartbeat_at.astimezone(UTC)
        if last_heartbeat_at is not None and heartbeat_epoch == auth_epoch
        else None
    )
    if status == "disabled":
        return PresenceObservation("unknown", recent, "device_disabled")
    if recent is None:
        return PresenceObservation("unreported", None)
    elapsed = (checked_at - recent).total_seconds()
    if elapsed < 0:
        return PresenceObservation("unknown", recent, "clock_anomaly")
    return PresenceObservation("online" if elapsed < offline_after_seconds else "offline", recent)
