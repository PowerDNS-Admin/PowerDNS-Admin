"""UTC timestamps for database columns that store no timezone."""

from datetime import UTC, datetime


def utc_now_naive():
    """Return the current UTC time in the database's timezone-naive format."""
    return datetime.now(UTC).replace(tzinfo=None)
