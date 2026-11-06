"""Time zones. Stored timestamps (traces, proposals) are always UTC; this is only for showing them
and for deciding where a "day" starts. The zone comes from the deployment's config (``timezone``).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def zone(name: str) -> tzinfo:
    """A zone by IANA name (``Asia/Jerusalem``, ``UTC``). Raises ValueError if there is none."""
    if name == "UTC":
        return UTC
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError("unknown time zone") from None


def zone_name(tz: tzinfo) -> str:
    return getattr(tz, "key", None) or "UTC"


def _parse(ts: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)  # no offset: stored as UTC


# An unreadable timestamp is shown as it is (or sliced the same way a UTC one would be): a bad
# line in a trace file must not take a page down.


def local_stamp(ts: str, tz: tzinfo) -> str:
    """``YYYY-MM-DD HH:MM:SS`` in ``tz``."""
    parsed = _parse(ts)
    return ts if parsed is None else parsed.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")


def local_day(ts: str, tz: tzinfo) -> str:
    """The calendar day (``YYYY-MM-DD``) the timestamp falls on in ``tz``."""
    parsed = _parse(ts)
    return ts[:10] if parsed is None else parsed.astimezone(tz).strftime("%Y-%m-%d")


def local_hhmm(ts: str, tz: tzinfo) -> str:
    parsed = _parse(ts)
    return ts[11:16] if parsed is None else parsed.astimezone(tz).strftime("%H:%M")


def today_in(tz: tzinfo) -> date:
    return datetime.now(tz).date()
