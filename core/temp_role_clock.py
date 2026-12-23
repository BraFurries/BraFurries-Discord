"""One clock for user_temp_roles.expiring_date: UTC (Database V20261223_003/004).

Rows carry expiry_clock: 'UTC', or NULL = by origin (as before the change):
LEGACY rows hold America/Sao_Paulo wall time (core.time_functions, fixed UTC-3)
and MANUAL rows hold UTC. Every reader uses ``expiry_utc_sql`` so each row is
read with its own clock; once V20261223_004 converts the old rows they are all
UTC and the expression is a no-op.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from core.time_functions import timezone_offset

# Legacy wall time = UTC + offset (offset is -3), so UTC = wall time - offset.
LEGACY_TO_UTC_HOURS = int(-timezone_offset)


def expiry_utc_sql(alias: str = "") -> str:
    """SQL expression with the row's expiry in UTC."""

    p = f"{alias}." if alias else ""
    return (
        f"(CASE WHEN COALESCE({p}expiry_clock, IF({p}grant_source = 'MANUAL', 'UTC', 'LOCAL')) = 'UTC' "
        f"THEN {p}expiring_date ELSE {p}expiring_date + INTERVAL {LEGACY_TO_UTC_HOURS} HOUR END)"
    )


def local_to_utc(value: datetime) -> datetime:
    """Naive Coddy wall time (core.time_functions.now) -> naive UTC."""

    if value.tzinfo is not None:  # aware values carry their own offset
        return (value - value.utcoffset()).replace(tzinfo=None)
    return value + timedelta(hours=LEGACY_TO_UTC_HOURS)
