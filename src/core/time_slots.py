from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from flask import current_app


DEMO_DATE = date(2026, 12, 11)


@dataclass(frozen=True)
class Interval:
    start: datetime
    end: datetime

    def __post_init__(self):
        if not all(isinstance(value, datetime) and value.utcoffset() is not None for value in (self.start, self.end)):
            raise ValueError("Use timezone-aware start and end times.")
        start, end = self.start.astimezone(UTC), self.end.astimezone(UTC)
        if start >= end:
            raise ValueError("The end time must be after the start time.")
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)

    def sql_bounds(self):
        return (
            self.start.isoformat(timespec="microseconds"),
            self.end.isoformat(timespec="microseconds"),
        )


def observatory_timezone():
    return current_app.config["OBSERVATORY_TIMEZONE"]


def local_datetime(day, clock_time):
    zone = observatory_timezone()
    wall_time = datetime.combine(day, clock_time)
    candidates = set()
    for fold in (0, 1):
        utc_time = wall_time.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        if utc_time.astimezone(zone).replace(tzinfo=None) == wall_time:
            candidates.add(utc_time)
    if len(candidates) != 1:
        raise ValueError("That local time is ambiguous or unavailable. Try another time.")
    return candidates.pop()


def now_local():
    clock = current_app.config["CLOCK"]
    instant = clock() if clock else local_datetime(DEMO_DATE, time(18))
    if instant.utcoffset() is None:
        raise ValueError("The configured clock must return a timezone-aware datetime.")
    return instant.astimezone(observatory_timezone())


def day_start(day):
    return local_datetime(day, time.min)


def requested_interval(fields, now, *, require_duration=True):
    if "date" not in fields:
        raise ValueError("Which date? Try “tonight”, “tomorrow”, or YYYY-MM-DD.")
    if "time" not in fields:
        raise ValueError("What time? Try 9 PM or 21:00.")
    if require_duration and "duration_minutes" not in fields:
        raise ValueError("How long is the observation? Try “one hour”.")
    start = local_datetime(fields["date"], fields["time"])
    if start <= now:
        raise ValueError("Please choose a date and time after the demo clock.")
    try:
        duration = timedelta(minutes=fields["duration_minutes"]) if "duration_minutes" in fields else timedelta(seconds=1)
        return Interval(start, start + duration)
    except OverflowError as error:
        raise ValueError("Please choose a shorter duration or an earlier date.") from error


def window_data(interval):
    zone = observatory_timezone()
    return {
        "start": interval.start.astimezone(zone).isoformat(timespec="seconds"),
        "end": interval.end.astimezone(zone).isoformat(timespec="seconds"),
    }


def window_text(interval):
    zone = observatory_timezone()
    start = interval.start.astimezone(zone)
    end = interval.end.astimezone(zone)
    end_format = "%H:%M" if start.date() == end.date() else "%d %b %H:%M"
    return f"{start:%d %b %H:%M}–{end:{end_format}} {end:%Z}"
