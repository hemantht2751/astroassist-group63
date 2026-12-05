from datetime import UTC, timedelta

from src.core.contracts import ChatResult
from src.core.entities import update_slot
from src.core.time_slots import Interval, day_start, requested_interval, window_data, window_text
from src.modules.astronomy.service import (
    check_visibility,
    find_visibility_windows,
    get_target,
    visibility_by_target,
)


def reply(status, message, data=None, error_code=None):
    return ChatResult("astronomy", status, message, {"simulated": True, **(data or {})}, error_code)


def list_visible(connection, fields, now):
    if "time" in fields:
        interval = requested_interval({**fields, "date": fields.get("date", now.date())}, now, require_duration=False)
    else:
        day = fields.get("date", now.date())
        end = day_start(day + timedelta(days=1))
        if end <= now:
            raise ValueError("Choose today or a later date for a visibility search.")
        interval = Interval(max(now, day_start(day)), end)
    windows = visibility_by_target(connection, interval)
    duration = timedelta(minutes=fields.get("duration_minutes", 0))
    targets = []
    for identifier, periods in windows.items():
        matches = [
            window_data(period) for period in periods
            if (period == interval if "time" in fields else period.end - period.start >= duration)
        ]
        if matches:
            target = get_target(connection, identifier)
            targets.append({"id": identifier, "name": target["name"], "windows": matches})
    names = ", ".join(target["name"] for target in targets)
    message = f"Visible in the demo data: {names}." if names else "No demo targets match that visibility request."
    return reply("COMPLETED", message, {"targets": targets})


def alternatives(connection, target, fields, now):
    if "duration_minutes" not in fields:
        raise ValueError("How long do you want to observe? Try “one hour”.")
    day = fields.get("date", now.date())
    day_end = day_start(day + timedelta(days=1))
    if day_end <= now:
        raise ValueError("Choose today or a later date for an alternative.")
    next_minute = now.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
    start = max(day_start(day), next_minute)
    if start >= day_end:
        raise ValueError("Choose a later date for an alternative.")
    search = Interval(start, day_start(day + timedelta(days=2)))
    duration = timedelta(minutes=fields["duration_minutes"])
    windows = [
        window for window in find_visibility_windows(target["id"], search, connection=connection)
        if window.start < day_end and window.end - window.start >= duration
    ]
    if not windows:
        return reply(
            "REJECTED", f"No demo visibility window for {target['name']} fits that duration on {day:%d %b}.",
            {"target": target, "windows": []}, "TARGET_NOT_VISIBLE",
        )
    slots = [Interval(window.start, window.start + duration) for window in windows]
    periods = ", ".join(window_text(slot) for slot in slots)
    return reply(
        "COMPLETED",
        f"Suggested demo times for {target['name']} ({fields['duration_minutes']} minutes): {periods}.",
        {
            "target": target,
            "windows": [window_data(window) for window in windows],
            "suggested_slots": [window_data(slot) for slot in slots],
        },
    )


def handle(request, context, connection, now):
    intent = request.intent
    fields = context["slot"]
    update_slot(fields, request)
    if "target" in request.issues:
        context.pop("target", None)
        return reply("NEEDS_INPUT", request.issues["target"])
    if "target" in request.entities:
        context["target"] = request.entities["target"]
    for field in ("date", "time", "duration_minutes"):
        if field in request.issues:
            return reply("NEEDS_INPUT", request.issues[field])
    try:
        if intent == "LIST_VISIBLE_TARGETS":
            context.pop("target", None)
            return list_visible(connection, fields, now)
        target = get_target(connection, context.get("target"))
        if target is None:
            return reply("NEEDS_INPUT", "Which target? Try Jupiter, Moon, Orion Nebula (M42), or Saturn.")
        if intent == "LOOKUP_TARGET":
            return reply("COMPLETED", f"{target['name']}. {target['description']}", {"target": target})
        if intent == "FIND_VISIBILITY_WINDOWS":
            return alternatives(connection, target, fields, now)
        interval = requested_interval(fields, now)
    except OverflowError:
        return reply("NEEDS_INPUT", "Please choose a date within the supported calendar.")
    except ValueError as error:
        return reply("NEEDS_INPUT", str(error))
    result = check_visibility(target["id"], interval.start, interval.end, connection=connection)
    data = {"target": target, "observation": window_data(interval), "visible": result.ok}
    if result.ok:
        return reply("COMPLETED", f"{target['name']} is visible in the demo for {window_text(interval)}.", data)
    return reply(
        "REJECTED",
        f"The demo data doesn't show {target['name']} visible for that full interval. You can ask for another time.",
        data, result.error_code,
    )
