"""Timezone helpers. Canonical storage is UTC; local display uses the location timezone."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc


class LocalTimeError(ValueError):
    pass


@dataclass
class ParsedTime:
    utc: datetime
    ambiguous: bool = False


def utcnow() -> datetime:
    return datetime.now(UTC)


def localize(naive: datetime, tz_name: str, *, ambiguous: str = "earlier") -> ParsedTime:
    """Attach a timezone to a naive local wall-clock time, detecting DST problems.

    - Non-existent times (inside a spring-forward gap) raise LocalTimeError: we refuse to guess.
    - Ambiguous times (repeated hour at the end of DST) resolve to the earlier (DST) instant by
      default, or the later (standard time) instant with ambiguous="later"; flagged as ambiguous.
    """
    if naive.tzinfo is not None:
        return ParsedTime(naive.astimezone(UTC))
    tz = ZoneInfo(tz_name)
    a = naive.replace(tzinfo=tz, fold=0)
    b = naive.replace(tzinfo=tz, fold=1)
    # Non-existent: round-tripping through UTC does not give back the same wall time.
    if a.astimezone(UTC).astimezone(tz).replace(tzinfo=None) != naive and \
            b.astimezone(UTC).astimezone(tz).replace(tzinfo=None) != naive:
        raise LocalTimeError(f"{naive.isoformat()} does not exist in {tz_name} (daylight saving gap)")
    is_ambiguous = a.utcoffset() != b.utcoffset()
    chosen = b if (is_ambiguous and ambiguous == "later") else a
    return ParsedTime(chosen.astimezone(UTC), ambiguous=is_ambiguous)


_FORMATS = [
    "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y %I:%M:%S %p", "%d/%m/%Y %I:%M %p",
]


def parse_timestamp(value: str, tz_name: str, fmt: str | None = None, *, ambiguous: str = "earlier") -> ParsedTime:
    """Parse a POS timestamp string. Naive values are interpreted in tz_name (default Australian DD/MM/YYYY)."""
    s = (value or "").strip()
    if not s:
        raise LocalTimeError("empty timestamp")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    formats = [fmt] if fmt else _FORMATS
    for f in formats:
        try:
            dt = datetime.strptime(s, f)
        except ValueError:
            continue
        return localize(dt, tz_name, ambiguous=ambiguous)
    try:
        dt = datetime.fromisoformat(s)
        return localize(dt, tz_name, ambiguous=ambiguous)
    except ValueError as exc:
        raise LocalTimeError(f"unrecognised timestamp format: {value!r}") from exc


def local_day_bounds_utc(day: date, tz_name: str) -> tuple[datetime, datetime]:
    """UTC [start, end) for a local calendar day. Handles 23h and 25h DST days."""
    tz = ZoneInfo(tz_name)
    start = datetime.combine(day, time(0), tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=tz)
    return start.astimezone(UTC), end.astimezone(UTC)


def to_local(dt: datetime, tz_name: str) -> datetime:
    return dt.astimezone(ZoneInfo(tz_name))


def format_au(dt: datetime | None, tz_name: str) -> str:
    if dt is None:
        return ""
    return to_local(dt, tz_name).strftime("%d/%m/%Y %I:%M:%S %p %Z")
