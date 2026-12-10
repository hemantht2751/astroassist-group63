import re
from datetime import datetime, timedelta

from src.core.contracts import ChatResult
from src.core.entities import DATE_PATTERN, DURATION_PATTERN, TIME_PATTERN, parse_slot
from src.core.time_slots import Interval, local_datetime, window_text
from src.modules.booking.service import NIGHT_END_HOUR
from src.modules.reservations import service


BOOKING_ID = re.compile(r"\bres-[a-z0-9]+(?:-[a-z0-9]+)*\b")
RESERVATION_WORD = re.compile(r"\b(?:bookings?|reservations?)\b")
LIST_REQUEST = re.compile(r"\b(?:my |(?:list|show|view|see) (?:my |the )?)(?:bookings?|reservations?)\b")
CANCEL_REQUEST = re.compile(r"\b(?:cancel|delete)\b")
MOVE_REQUEST = re.compile(r"\b(?:reschedule|move|modify|change)\b")
FOLLOW_UP = re.compile(r"^(?:(?:what|how) about\b|try\b|(?:on|at|to|for)\b)")
NEW_REQUEST = re.compile(r"\b(?:book|reserve|observe|visible|visibility|telescopes?|show|list|find)\b")
CONTROLS = {
    "confirm cancellation": "CONFIRM_CANCELLATION",
    "confirm reschedule": "CONFIRM_RESCHEDULE",
    "discard reservation change": "DISCARD_RESERVATION_CHANGE",
}


def detect_intent(text, context):
    command = text.strip(" .!?")
    if command in CONTROLS:
        return CONTROLS[command]
    booking_id = BOOKING_ID.search(text)
    change = context.get("reservation_change", {})
    selected = context.get("selected_reservation_id")
    refers_to_reservation = booking_id or RESERVATION_WORD.search(text) or (
        selected and re.search(r"\b(?:it|that|this)\b", text)
    )
    if refers_to_reservation and CANCEL_REQUEST.search(text):
        return "CANCEL_RESERVATION"
    if re.search(r"\breschedule\b", text) or (refers_to_reservation and MOVE_REQUEST.search(text)):
        return "RESCHEDULE_RESERVATION"
    if booking_id:
        if BOOKING_ID.fullmatch(command) and change and not change.get("original"):
            return change["intent"]
        return "VIEW_RESERVATION"
    if LIST_REQUEST.search(text):
        return "LIST_RESERVATIONS"
    if change.get("intent") == "RESCHEDULE_RESERVATION" and not NEW_REQUEST.search(text):
        if FOLLOW_UP.match(text) or any(pattern.search(text) for pattern in (DATE_PATTERN, TIME_PATTERN, DURATION_PATTERN)):
            return "RESCHEDULE_RESERVATION"
    return None


def reply(status, message, *, error_code=None, **data):
    return ChatResult("reservations", status, message, data, error_code)


def reject(issue):
    code, message = issue
    return reply("REJECTED", message, error_code=code)


def move_fields(change, text, now):
    fields = change.get("fields", {}).copy()
    unresolved = change.get("issues", {}).copy()
    entities, issues = parse_slot(BOOKING_ID.sub("", text), now.date())
    if "date" in entities:
        fields["tonight"] = bool(re.search(r"\btonight\b", text))
        if fields["tonight"]:
            entities["date"] = now.date()
    fields.update(entities)
    for key in entities:
        unresolved.pop(key, None)
    unresolved.update(issues)
    return {"fields": fields, "issues": unresolved}


def preview_move(connection, context, change, now):
    original = change["original"]
    fields = change["fields"]
    issues = change["issues"]
    context["reservation_change"] = change
    if issues:
        return reply("NEEDS_INPUT", next(iter(issues.values())))
    if not fields:
        return reply("NEEDS_INPUT", "What is the new start time? Try 8:30 PM or 6 Dec at 12 AM.")

    old_start = datetime.fromisoformat(original["start_time"])
    old_end = datetime.fromisoformat(original["end_time"])
    day = fields.get("date", old_start.date())
    clock = fields.get("time", old_start.time())
    try:
        if fields.get("tonight") and clock.hour < NIGHT_END_HOUR:
            day += timedelta(days=1)
        start = local_datetime(day, clock)
        duration = old_end - old_start
        if "duration_minutes" in fields:
            duration = timedelta(minutes=fields["duration_minutes"])
        end = start + duration
    except (OverflowError, ValueError):
        return reply("NEEDS_INPUT", "Please give a valid local date, time, and duration.")
    if (start, end) == (old_start, old_end):
        return reply("NEEDS_INPUT", "That is the current slot. What new time would you like?")
    slot = service.validate_move(connection, original, start.isoformat(), end.isoformat())
    if slot.get("status") == "REJECTED":
        return reject((slot["code"], slot["message"]))

    proposed = {key: slot[key] for key in ("start_time", "end_time")}
    context["reservation_change"].update(ready=True, proposed=proposed)
    old = window_text(Interval(old_start, old_end))
    new = window_text(Interval(start, end))
    return reply("NEEDS_CONFIRMATION", f"Move {original['booking_id']} from {old} to {new}?",
                 reservation=original, proposed=proposed, action="reschedule")


def handle(connection, user_id, intent, text, context, now):
    change = context.get("reservation_change", {})
    if intent == "DISCARD_RESERVATION_CHANGE":
        context.pop("reservation_change", None)
        return reply("COMPLETED", "Reservation change discarded.")
    if intent in {"CONFIRM_CANCELLATION", "CONFIRM_RESCHEDULE"}:
        expected = "CANCEL_RESERVATION" if intent == "CONFIRM_CANCELLATION" else "RESCHEDULE_RESERVATION"
        if change.get("intent") != expected or not change.get("ready"):
            return reply("NEEDS_INPUT", "There is no matching reservation change ready to confirm.")
        updated, issue = service.confirm_change(connection, user_id, change["original"], change.get("proposed"), now)
        context.pop("reservation_change", None)
        if issue:
            if expected == "RESCHEDULE_RESERVATION" and not issue[0].startswith("RESERVATION_"):
                context["reservation_change"] = {**change, "ready": False}
            return reject(issue)
        if expected == "CANCEL_RESERVATION":
            message = f"Reservation {updated['booking_id']} cancelled. The slot is free."
        else:
            start, end = (datetime.fromisoformat(updated[field]) for field in ("start_time", "end_time"))
            message = f"Reservation {updated['booking_id']} moved to {window_text(Interval(start, end))}."
        return reply("COMPLETED", message, reservation=updated)

    if intent == "LIST_RESERVATIONS":
        context.pop("reservation_change", None)
        context.pop("selected_reservation_id", None)
        reservations = service.list_reservations(connection, user_id)
        if len(reservations) == 1:
            context["selected_reservation_id"] = reservations[0]["booking_id"]
        message = "Here are your reservations." if reservations else "You have no saved reservations yet."
        return reply("COMPLETED", message, reservations=reservations)

    # A new proposal supersedes the previous preview, even if the new input is rejected.
    context.pop("reservation_change", None)
    ids = {value.upper() for value in BOOKING_ID.findall(text)}
    if len(ids) > 1:
        return reply("NEEDS_INPUT", "Please choose one reservation ID.")
    booking_id = next(iter(ids), None) or context.get("selected_reservation_id")
    if booking_id:
        reservation = service.get_reservation(connection, user_id, booking_id)
        if reservation is None:
            context.pop("selected_reservation_id", None)
            return reject(service.change_issue(None, now))
    else:
        reservations = service.list_reservations(connection, user_id)
        if intent != "VIEW_RESERVATION":
            reservations = [item for item in reservations if item["status"] == "CONFIRMED"]
        if len(reservations) != 1:
            if not reservations:
                return reply("REJECTED", "You have no matching saved reservations.", error_code="RESERVATION_NOT_FOUND")
            pending = move_fields(change, text, now) if intent == "RESCHEDULE_RESERVATION" else {}
            context["reservation_change"] = {"intent": intent, **pending}
            return reply("NEEDS_INPUT", "Which reservation? Select one or give its ID.", reservations=reservations)
        reservation = reservations[0]

    context["selected_reservation_id"] = reservation["booking_id"]
    if intent == "VIEW_RESERVATION":
        return reply("COMPLETED", f"Reservation {reservation['booking_id']}.", reservation=reservation)
    if issue := service.change_issue(reservation, now):
        return reject(issue)
    if intent == "CANCEL_RESERVATION":
        context["reservation_change"] = {"intent": intent, "original": reservation, "ready": True}
        return reply("NEEDS_CONFIRMATION", f"Cancel reservation {reservation['booking_id']}?",
                     reservation=reservation, action="cancel")

    previous = change if change.get("intent") == intent and change.get("original") in (None, reservation) else {}
    draft = {"intent": intent, "original": reservation, **move_fields(previous, text, now)}
    return preview_move(connection, context, draft, now)
