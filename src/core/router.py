import re
import sqlite3
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from flask import request, session

from src.core.contracts import ChatRequest, ChatResult
from src.core.database import get_db_connection
from src.core.entities import (
    DATE_PATTERN,
    DURATION_PATTERN,
    TIME_PATTERN,
    TIME_RANGE_PATTERN,
    extract_entities,
    find_time_range,
    normalize_text,
    parse_slot,
    time_range_clocks,
)
from src.core.llm import FILTER_FIELDS
from src.core.memory import ConversationMemory
from src.core.time_slots import now_local
from src.modules.astronomy import handler as astronomy
from src.modules.astronomy.service import find_targets, resolve_target
from src.modules.booking import handle_booking_turn, handle_find_slots
from src.modules.booking.service import (
    NIGHT_END_HOUR,
    NIGHT_START_HOUR,
    find_booking_alternatives,
    list_observable_targets_with_windows,
    next_target_observing_night,
)
from src.modules.reservations import handler as reservations
from src.modules.telescopes import handler as telescopes
from src.modules.telescopes.service import catalog

IST = ZoneInfo("Asia/Kolkata")

TELESCOPE_LIST = re.compile(r"\b(?:telescopes|reflectors|refractors|which telescope)\b")
TARGET_LIST = re.compile(r"\b(?:visible targets|what(?: targets)? (?:is|are) visible|which targets|what can i (?:see|observe))\b")
UNKNOWN_TARGET = re.compile(
    r"\b(?:observe|see|watch) (?:(?:the|an?) )?(\w+)|"
    r"\bis (?:the )?(\w+)(?: \w+){0,5} visible\b"
)
TARGET_REFERENCES = {"it", "that", "this", "target", "something", "anything", "at", "for", "tonight", "tomorrow", "today"}
PRONOUN_WORDS = {"this", "it", "that", "telescope", "target"}
RESET_MESSAGES = {"reset", "start over", "new chat"}
UNKNOWN_TARGET_MESSAGE = "Which demo target? Try Jupiter, Moon, Orion Nebula (M42), or Saturn."

BOOKING_CREATE_RE = re.compile(r"\b(?:book|reserve|simulate|dry[\s-]?run)\b")
BOOKING_CONFIRM_RE = re.compile(r"(?:yes[, ]+)?confirm(?: (?:the |this |my )?booking)?")
BOOKING_DISCARD_RE = re.compile(r"(?:discard|cancel) (?:the |this |my )?(?:booking )?draft")
OTHER_TELESCOPE_RE = re.compile(r"\b(?:other|another|different|alternative)\b.*\btelescopes?\b")
FIND_SLOTS_RE = re.compile(
    r"\b(?:available|open|free)\s+(?:observation\s+)?slots?\b|"
    r"\b(?:find|show|check|what|which)\b.*\bslots?\b"
)
TONIGHT_RE = re.compile(r"\btonight\b")
CLEAR_EQUIPMENT_RE = re.compile(r"\b(?:no|without) (?:extra |additional )?equipment\b")
EQUIPMENT_UPDATE_RE = re.compile(r"^(?:with|using|use|add)\b")
EQUIPMENT_CLAUSE_RE = re.compile(
    r"\b(?:with|using|use|add)\s+(.+?)(?=\s+(?:at|on|for|under|today|tonight|tomorrow|instead)\b|[.!?]|$)"
)
EQUIPMENT_KIND_RE = re.compile(r"\b(?:camera|filter|lens|receiver|spectrometer|autoguider|eyepiece|detector|interferometer)\b")
OBSERVER_RE = re.compile(
    r"\b(?:under|observer(?:\s+name)?(?:\s+is)?|for\s+observer|name\s+is|by)\s+([a-z][a-z .'-]{1,40})\b"
)
OBSERVER_STOPWORDS = {
    "tonight", "tomorrow", "today", "jupiter", "moon", "saturn", "mars", "orion",
    "nebula", "telescope", "t01", "t02", "t03", "t04", "t05", "t06", "t07", "t08",
    "t09", "t10", "observe", "observing", "booking", "reservation", "hour", "hours",
    "minute", "minutes", "ist", "this", "that", "it", "with",
    "change", "update", "switch", "move", "set", "make", "to", "from", "at", "for",
    "by", "on", "in", "am", "pm", "time", "slot", "book", "reserve", "confirm",
    "cancel", "yes", "no", "ok", "okay", "sure", "thanks", "thank", "show", "select",
}
TARGET_PARTIAL_STOPWORDS = {
    "book", "reserve", "confirm", "from", "until", "till", "tonight", "tomorrow",
    "today", "hours", "hour", "mins", "minutes", "telescope", "with", "that", "this",
    "change", "update", "slot", "time",
}


def booking_active(context):
    return context.get("module") == "booking" and context.get("intent") == "BOOKING" and context.get("awaiting_input")


def booking_intent(text, context):
    command = text.strip(" .!?")
    if BOOKING_CONFIRM_RE.fullmatch(command):
        return "booking", "CONFIRM_BOOKING"
    if BOOKING_DISCARD_RE.fullmatch(command):
        return "booking", "DISCARD_DRAFT"
    find_slots = FIND_SLOTS_RE.search(text)
    if find_slots and reservations.reschedule_active(context):
        return "reservations", "FIND_RESCHEDULE_SLOTS"
    reservation_intent = reservations.detect_intent(text, context)
    if reservation_intent:
        return "reservations", reservation_intent
    if booking_active(context) and OTHER_TELESCOPE_RE.search(text):
        return "booking", "BOOKING_ALTERNATIVES"
    if find_slots:
        return "booking", "FIND_SLOTS"
    if BOOKING_CREATE_RE.search(text) or (booking_active(context) and text.startswith("select ")):
        return "booking", "BOOKING"
    if booking_active(context) and (
        DATE_PATTERN.fullmatch(command) or TIME_PATTERN.fullmatch(command.removeprefix("at "))
        or EQUIPMENT_UPDATE_RE.match(command) or CLEAR_EQUIPMENT_RE.search(command)
    ):
        return "booking", "BOOKING"
    return None


def detect_intent(text, entities, issues, context, target_ids, telescope_ids):
    previous = context.get("intent")
    prior_module = context.get("module")
    has_slot = bool(entities or issues)

    booking = booking_intent(text, context)
    if booking:
        return booking
    if re.search(r"\b(?:specs|specifications)\b", text):
        return "telescopes", "GET_TELESCOPE"
    if TARGET_LIST.search(text):
        return "astronomy", "LIST_VISIBLE_TARGETS"
    if TELESCOPE_LIST.search(text) and not telescope_ids:
        return "telescopes", "LIST_TELESCOPES"
    if booking_active(context):
        return "booking", "BOOKING"
    if prior_module == "booking" and previous == "FIND_SLOTS" and (has_slot or context.get("awaiting_input")):
        return "booking", "FIND_SLOTS"
    if telescope_ids or re.search(r"\b(?:telescope|equipment|maintenance|aperture)\b", text):
        if has_slot or re.search(r"\b(?:available|maintenance|support|supports|compatible|use|observe|equipment)\b", text):
            return "telescopes", "CHECK_EQUIPMENT"
        if telescope_ids and previous == "CHECK_EQUIPMENT" and context.get("awaiting_input"):
            return "telescopes", "CHECK_EQUIPMENT"
        return "telescopes", "GET_TELESCOPE"
    if re.search(r"\b(?:when|what time|another time|alternative|other times?)\b", text):
        if prior_module == "telescopes" and not target_ids and not re.search(r"\b(?:see|observe|visible)\b", text):
            return "telescopes", "CHECK_EQUIPMENT"
        return "astronomy", "FIND_VISIBILITY_WINDOWS"
    if re.search(r"\b(?:observe|visible|visibility|see|watch)\b", text):
        return "astronomy", "CHECK_VISIBILITY"
    if prior_module == "telescopes" and (has_slot or re.search(r"\b(?:with|use|available|compatible)\b", text)):
        if has_slot and previous == "LIST_TELESCOPES":
            return "telescopes", previous
        return "telescopes", "CHECK_EQUIPMENT"
    if target_ids or (prior_module == "astronomy" and has_slot):
        if has_slot:
            if previous == "LIST_VISIBLE_TARGETS" and not target_ids:
                return "astronomy", previous
            return "astronomy", "CHECK_VISIBILITY"
        if previous in {"CHECK_VISIBILITY", "FIND_VISIBILITY_WINDOWS"} and context.get("awaiting_input"):
            return "astronomy", previous
        return "astronomy", "LOOKUP_TARGET"
    if re.search(r"\b(?:target|astronomical object)\b", text):
        return "astronomy", "LOOKUP_TARGET"
    return "system", "HELP"


def advances_slot(previous, intent):
    slot_intents = {"CHECK_VISIBILITY", "FIND_VISIBILITY_WINDOWS"}
    return previous == intent or {previous, intent} <= slot_intents


def _extract_time_window(entities, day, time_range, booking_slots, *, night_continues):
    previous_start = booking_slots.get("start_time")
    duration = entities.get("duration_minutes", booking_slots.get("duration_minutes", 60))
    if time_range:
        clock, end_clock = time_range_clocks(time_range)
    else:
        clock = entities.get("time")
        if clock is None and previous_start and ({"date", "duration_minutes"} & entities.keys()):
            clock = datetime.fromisoformat(previous_start).time()
        if clock is None:
            return None, None, entities.get("duration_minutes")
        end_clock = None
    if night_continues and clock.hour < NIGHT_END_HOUR:
        day += timedelta(days=1)
    start = datetime.combine(day, clock, IST)
    if end_clock is None:
        end = start + timedelta(minutes=duration)
    else:
        end = datetime.combine(day, end_clock, IST)
        if end < start:
            end += timedelta(days=1)
    return start.isoformat(), end.isoformat(), int((end - start).total_seconds() // 60)


def _extract_target_for_booking(connection, text, entities, context):
    if entities.get("target"):
        val = str(entities["target"]).strip()
        if val.lower() not in PRONOUN_WORDS:
            return val

    cleaned = re.sub(r"[^a-z0-9 ]+", " ", text).strip()
    if cleaned and cleaned not in PRONOUN_WORDS:
        resolved = resolve_target(connection, cleaned)
        if resolved:
            return cleaned
        matched = find_targets(connection, cleaned)
        if len(matched) == 1:
            return str(matched[0])

        tokens = [
            tok for tok in cleaned.split()
            if len(tok) >= 4 and tok not in TARGET_PARTIAL_STOPWORDS
        ]
        if tokens:
            candidates = list_observable_targets_with_windows()
            partial_hits = [
                item["name"]
                for item in candidates
                if any(tok in item["name"].lower().split() for tok in tokens)
            ]
            if len(partial_hits) == 1:
                return partial_hits[0]

    if any(ref in text.split() for ref in ("it", "that", "this")):
        prior_slot = context.get("slot", {})
        fallback = context.get("target") or prior_slot.get("target")
        if fallback:
            return str(fallback).strip()
    return None


def _extract_observer_name(raw_message, text, context, booking_slots, *, has_time_update=False):
    obs_match = OBSERVER_RE.search(text)
    if obs_match:
        candidate = re.split(r"\b(?:with|using)\b", obs_match.group(1), maxsplit=1)[0].strip(" .,:;")
        words = [w for w in candidate.split() if w not in OBSERVER_STOPWORDS]
        if words:
            return " ".join(words).title()

    if has_time_update or re.search(r"\d", raw_message):
        return None

    if context.get("module") == "booking" and context.get("awaiting_input"):
        required = ("telescope_id", "target_name", "start_time", "end_time", "observer_name")
        missing = [k for k in required if not booking_slots.get(k)]
        if missing == ["observer_name"]:
            cleaned = re.sub(r"[^A-Za-z .'-]", "", raw_message).strip()
            tokens = [t.lower() for t in cleaned.split()]
            if 1 <= len(tokens) <= 4 and not any(t in OBSERVER_STOPWORDS for t in tokens):
                return cleaned.title()
    return None


def _extract_booking_inputs(connection, turn, context, booking_slots, now, time_range, issues):
    text = normalize_text(turn.message)
    entities = {key: value for key, value in turn.entities.items() if key not in issues}
    prior_slot = context.get("slot", {})

    telescope_id = entities.get("telescope_id")
    if telescope_id is not None and str(telescope_id).strip().lower() in PRONOUN_WORDS:
        telescope_id = None
    if not telescope_id and "telescope_id" not in issues:
        tid_match = re.search(r"\b(t\d{2}|tel-\d+)\b", text)
        if tid_match:
            telescope_id = tid_match.group(1).upper()
        elif not booking_slots.get("telescope_id") and (
            context.get("module") == "telescopes"
            or any(ref in text.split() for ref in ("it", "that", "this"))
        ):
            if context.get("telescope_id"):
                telescope_id = str(context["telescope_id"])
            elif prior_slot.get("telescope_id"):
                telescope_id = str(prior_slot["telescope_id"])
    if telescope_id is not None:
        telescope_id = str(telescope_id).strip()

    target_name = None if "target" in issues else _extract_target_for_booking(connection, text, entities, context)
    saved_day = booking_slots.get("date")
    explicit_day = entities.get("date")
    observing_night = bool(TONIGHT_RE.search(text)) if explicit_day else booking_slots.get("observing_night", False)
    day = explicit_day or (date.fromisoformat(saved_day) if saved_day else now.date())
    if explicit_day and observing_night:
        # The shared parser already adjusts a same-turn midnight. Keep the evening anchor here.
        day = now.date()
    pending_clock = booking_slots.get("pending_clock") if "time" not in issues else None
    pending_range = booking_slots.get("pending_range") if "time" not in issues else None
    if not issues and pending_clock and "time" not in entities:
        entities["time"] = time.fromisoformat(pending_clock)
    selected_range = time_range or (TIME_RANGE_PATTERN.fullmatch(pending_range) if pending_range else None)
    inferred_night = None
    if turn.intent == "BOOKING" and not (saved_day or explicit_day or issues) and (selected_range or "time" in entities):
        inferred_night = next_target_observing_night(connection, target_name or booking_slots.get("target_name"), now)
        if inferred_night is not None:
            day = inferred_night
    if issues:
        start_time, end_time, duration = None, None, entities.get("duration_minutes")
    else:
        start_time, end_time, duration = _extract_time_window(
            entities, day, selected_range, booking_slots,
            night_continues=observing_night or inferred_night is not None
            or (not saved_day and not explicit_day and now.hour >= NIGHT_START_HOUR),
        )
    observer_name = _extract_observer_name(
        turn.message,
        text,
        context,
        booking_slots,
        has_time_update=bool(start_time or end_time or time_range or "time" in entities or "time" in issues
                             or "equipment" in entities or "equipment" in issues),
    ) or entities.get("observer_name")
    if observer_name is not None:
        observer_name = str(observer_name).strip(" /")

    dry_run = entities.get("dry_run") or re.search(r"\b(?:simulate|simulated|dry[\s-]?run|preview)\b", text)
    draft_day = start_time[:10] if start_time else None
    if observing_night or (explicit_day and not start_time):
        draft_day = day.isoformat()
    incoming = {
        "telescope_id": telescope_id,
        "target_name": target_name,
        "start_time": start_time,
        "end_time": end_time,
        "date": draft_day,
        "observing_night": observing_night if explicit_day else None,
        "duration_minutes": duration,
        "equipment": entities.get("equipment"),
        "pending_clock": entities["time"].isoformat() if issues and "time" in entities and not time_range else None,
        "pending_range": time_range.group() if issues and time_range and "time" not in issues else None,
        "observer_name": observer_name,
        "dry_run": True if dry_run else None,
    }
    return incoming, day.isoformat(), (duration / 60 if duration is not None else 2.0)


def _fmt_ist_window(start_iso: str, end_iso: str) -> str:
    try:
        s_dt = datetime.fromisoformat(str(start_iso)).astimezone(IST)
        e_dt = datetime.fromisoformat(str(end_iso)).astimezone(IST)
        s_time = s_dt.strftime("%I:%M %p").lstrip("0")
        e_time = e_dt.strftime("%I:%M %p").lstrip("0")
        s_day = s_dt.strftime("%d %b").lstrip("0")
        e_day = e_dt.strftime("%d %b").lstrip("0")
        if s_dt.date() == e_dt.date():
            return f"{s_day}, {s_time} – {e_time} IST"
        return f"{s_day}, {s_time} – {e_day}, {e_time} IST"
    except Exception:
        return f"{start_iso} to {end_iso}"


def _format_booking_result(res):
    status = res.get("status", "REJECTED")
    if "draft" in res:
        draft = res["draft"]
        window = _fmt_ist_window(draft["start_time"], draft["end_time"])
        equipment = " with " + ", ".join(draft["equipment"]) if draft.get("equipment") else ""
        return (f"Review your booking for {draft['target_name']} on {draft['telescope_id']} "
                f"({window}) for {draft['observer_name']}{equipment}. Confirm to save it.")
    if status in ("COMPLETED", "SIMULATED") and "reservation" in res:
        r = res["reservation"]
        tag = "Simulated booking preview" if status == "SIMULATED" else f"Booking confirmed ({r['booking_id']})"
        window = _fmt_ist_window(r["start_time"], r["end_time"])
        equipment = " with " + ", ".join(r["equipment"]) if r.get("equipment") else ""
        return (
            f"{tag}: {r['target_name']} on telescope {r['telescope_id']} "
            f"({window}) for {r['observer_name']}{equipment}."
        )
    if status == "COMPLETED" and "available_slots" in res:
        slots = res["available_slots"]
        if not slots:
            return f"No open {res['duration_hours']}h slots available on telescope {res['telescope_id']} for {res['date']}."
        formatted = "; ".join(_fmt_ist_window(s["start_time"], s["end_time"]) for s in slots[:4])
        return f"Available slots on telescope {res['telescope_id']} ({res['date']}): {formatted}."
    msg = res.get("message", "Unable to process booking request.")
    if res.get("conflicts"):
        c = res["conflicts"][0]
        msg += f" Conflicts with {c['booking_id']} ({_fmt_ist_window(c['start_time'], c['end_time'])})."
    return msg


def _booking_result_data(res):
    if res.get("telescopes"):
        return {"telescopes": res["telescopes"], "custom_message": True}
    if res.get("targets"):
        return {"targets": res["targets"], "bookable": True, "custom_message": True}
    data = {key: res[key] for key in ("draft", "reservation", "available_slots") if key in res}
    if res.get("status") == "SIMULATED":
        data["simulated"] = True
    return data


def dispatch(connection, text, context, session_id, user_id, now):
    if text.strip(" .!?") in RESET_MESSAGES:
        context.clear()
        return ChatResult("system", "COMPLETED", "Conversation reset. What would you like to explore?")

    action = booking_intent(text, context)
    if action and action[0] == "reservations":
        return reservations.handle(connection, user_id, action[1], text, context, now)

    entities, issues = parse_slot(text, now.date())
    target_ids = find_targets(connection, text)
    instruments = catalog(connection)
    telescope_ids = telescopes.match_telescopes(text, instruments)
    module, intent = detect_intent(text, entities, issues, context, target_ids, telescope_ids)

    match_entities(text, intent, target_ids, telescope_ids, entities, issues)
    if module == "booking":
        match_booking_equipment(text, instruments, entities, issues)
    turn = ChatRequest(session_id, user_id, intent, text, entities, issues)
    return handle_turn(connection, turn, context, now, instruments, module)


def match_entities(text, intent, target_ids, telescope_ids, entities, issues, *, infer_unknown_target=True):
    if len(target_ids) == 1:
        entities["target"] = target_ids[0]
    elif target_ids:
        issues["target"] = "Which one of those targets would you like to check?"
    elif infer_unknown_target and intent not in {"LIST_VISIBLE_TARGETS", "BOOKING", "FIND_SLOTS"}:
        named_target = UNKNOWN_TARGET.search(text)
        if named_target:
            word = next(word for word in named_target.groups() if word)
            if word not in TARGET_REFERENCES:
                issues["target"] = UNKNOWN_TARGET_MESSAGE
    if len(telescope_ids) == 1:
        entities["telescope_id"] = telescope_ids[0]
    elif telescope_ids:
        issues["telescope_id"] = "Please choose one telescope by its code or name."


def match_booking_equipment(text, instruments, entities, issues, suggested=()):
    known = telescopes.equipment_names(instruments)
    known_filter = {"equipment": known}
    equipment = extract_entities(text, known_filter).get("equipment", [])
    explicit_suggestions = extract_entities(text, {"equipment": suggested}).get("equipment", [])
    known_names = {normalize_text(name) for name in known}
    unknown_equipment = any(normalize_text(name) not in known_names for name in explicit_suggestions)
    for clause in EQUIPMENT_CLAUSE_RE.findall(text):
        for segment in re.split(r"\s+and\s+|,\s*", clause):
            if EQUIPMENT_KIND_RE.search(segment) and not extract_entities(segment, known_filter):
                unknown_equipment = True
    if unknown_equipment:
        issues["equipment"] = telescopes.EQUIPMENT_PROMPT
    elif equipment or CLEAR_EQUIPMENT_RE.search(text):
        entities["equipment"] = tuple(equipment)


def dispatch_tool(connection, text, context, session_id, user_id, now, tool):
    arguments = tool.arguments
    module, intent = tool.module, tool.intent
    direct = booking_intent(text, context)
    if direct:
        module, intent = direct
    elif intent == "FIND_SLOTS" and reservations.reschedule_active(context):
        module, intent = "reservations", "FIND_RESCHEDULE_SLOTS"
    elif booking_active(context) and (
        intent == "HELP" or re.match(r"^(?:what about|how about|try|change)\b", text)
    ):
        module, intent = "booking", "BOOKING"

    if module == "reservations":
        return reservations.handle(connection, user_id, intent, text, context, now)

    duration = arguments.get("duration_minutes")
    slot_text = " ".join((
        arguments.get("date", ""), arguments.get("time", ""), f"{int(duration)} minutes" if duration else "",
    ))
    entities, issues = parse_slot(slot_text, now.date())
    explicit_entities, explicit_issues = parse_slot(text, now.date())
    if module == "booking":
        for field in ("date", "time"):
            if field in explicit_entities:
                entities[field] = explicit_entities[field]
        time_only = TIME_PATTERN.fullmatch(text.strip(" .!?").removeprefix("at "))
        if time_only:
            entities.pop("duration_minutes", None)
        # Booking dates need a user-supplied date. A model default can pin an overnight slot to the wrong day.
        if not DATE_PATTERN.search(text) and (
            intent == "BOOKING" or time_only or context.get("booking_slots", {}).get("observing_night")
        ):
            entities.pop("date", None)
            issues.pop("date", None)
    issues.update({
        field: issue for field, issue in explicit_issues.items()
        if field == "date" or field not in entities
        or (module == "booking" and (
            (field == "duration_minutes" and DURATION_PATTERN.search(text) is not None)
            or (field == "time" and TIME_PATTERN.search(text) is not None)
        ))
    })

    if "target" in arguments:
        raw_target = str(arguments["target"]).strip()
        if raw_target.lower() not in PRONOUN_WORDS:
            target_id = resolve_target(connection, raw_target)
            target_ids = [target_id] if target_id else []
            if target_id is None:
                if module == "booking":
                    entities["target"] = raw_target
                else:
                    issues["target"] = UNKNOWN_TARGET_MESSAGE
        else:
            target_ids = []
    else:
        target_ids = find_targets(connection, text)

    instruments = catalog(connection) if module in ("telescopes", "booking") else []
    if "telescope" in arguments:
        raw_scope = str(arguments["telescope"]).strip()
        if raw_scope.lower() not in PRONOUN_WORDS:
            telescope_ids = telescopes.match_telescopes(normalize_text(raw_scope), instruments)
            if not telescope_ids:
                if module == "booking":
                    entities["telescope_id"] = raw_scope
                else:
                    issues["telescope_id"] = "Which telescope? Give its code or name, such as T03."
        else:
            telescope_ids = []
    else:
        telescope_ids = telescopes.match_telescopes(text, instruments) if instruments else []

    if module == "telescopes":
        entities["filters"] = {field: arguments[field] for field in FILTER_FIELDS if field in arguments}
    if "observer_name" in arguments:
        entities["observer_name"] = str(arguments["observer_name"]).strip()
    if "dry_run" in arguments:
        entities["dry_run"] = bool(arguments["dry_run"])

    match_entities(text, intent, target_ids, telescope_ids, entities, issues,
                   infer_unknown_target="target" not in arguments)
    if module == "booking":
        match_booking_equipment(text, instruments, entities, issues, arguments.get("equipment", ()))
    turn = ChatRequest(session_id, user_id, intent, text, entities, issues)
    return handle_turn(connection, turn, context, now, instruments, module,
                       new_search=arguments.get("new_search"))


def _booking_input_issues(turn, draft, time_range):
    issues = dict(draft.get("input_issues", {}))
    for field in turn.entities:
        issues.pop(field, None)
    issues.update(turn.issues)
    # A complete, supported range legitimately has two times.
    if time_range and issues.get("time", "").startswith("Please give one valid time"):
        issues.pop("time")
    return issues


def _run_booking_turn(connection, turn, context, now):
    draft = context.setdefault("booking_slots", {})
    intent = turn.intent
    if intent == "DISCARD_DRAFT":
        context.pop("booking_slots", None)
        context.update(module="booking", intent=intent, awaiting_input=False)
        return {"status": "COMPLETED", "message": "Booking draft discarded."}

    if intent == "BOOKING_ALTERNATIVES":
        draft.pop("ready_to_confirm", None)
        issues = draft.get("input_issues", {})
        if issues:
            return {"status": "NEEDS_INPUT", "message": next(iter(issues.values()))}
        if not booking_active(context) or not all(draft.get(key) for key in ("target_name", "start_time", "end_time")):
            return {"status": "NEEDS_INPUT", "message": "Provide the target and time to check other telescopes."}
        return find_booking_alternatives(
            draft.get("telescope_id"), draft["target_name"], draft["start_time"], draft["end_time"],
            equipment=draft.get("equipment", ()),
        )

    if intent == "CONFIRM_BOOKING":
        return handle_booking_turn(draft if booking_active(context) else {}, {}, confirm=True, owner_id=turn.user_id)

    search = intent == "FIND_SLOTS"
    active_draft = booking_active(context)
    fields = draft
    if search:
        if active_draft:
            fields = dict(draft)
        else:
            fields = context.get("slot", {}) if context.get("intent") == "FIND_SLOTS" else {}
    time_range = find_time_range(turn.message)
    issues = _booking_input_issues(turn, fields, time_range)
    if "time" in issues or "time" in turn.entities or time_range:
        fields.pop("pending_range", None)
        fields.pop("pending_clock", None)
    try:
        incoming, day, duration = _extract_booking_inputs(connection, turn, context, fields, now, time_range, issues)
    except (ValueError, OverflowError):
        issues["time"] = "Use a valid observation time or range in IST."
        incoming, day, duration = _extract_booking_inputs(connection, turn, context, fields, now, None, issues)
    if issues:
        fields["input_issues"] = issues
        fields.pop("ready_to_confirm", None)
        fields.update({key: value for key, value in incoming.items() if value is not None})
        if search and not active_draft:
            context["slot"] = fields
        return {"status": "NEEDS_INPUT", "message": next(iter(issues.values()))}
    fields.pop("input_issues", None)
    if incoming.get("start_time"):
        fields.pop("pending_range", None)
        fields.pop("pending_clock", None)
    if search:
        fields.update({key: value for key, value in incoming.items() if value is not None})
        if not active_draft:
            context["slot"] = fields
        return handle_find_slots(
            fields.get("telescope_id") or "", day, duration, target_name=fields.get("target_name"),
            equipment=fields.get("equipment", ()),
        )
    return handle_booking_turn(draft, incoming)


def handle_turn(connection, turn, context, now, instruments, module, *, new_search=None):
    intent = turn.intent
    if module == "booking":
        active_draft = booking_active(context)
        res = _run_booking_turn(connection, turn, context, now)
        status = res.get("status", "REJECTED")
        if intent == "CONFIRM_BOOKING" and status == "COMPLETED":
            context["selected_reservation_id"] = res["reservation"]["booking_id"]
        if intent == "FIND_SLOTS":
            if not active_draft:
                context.update(module="booking", intent=intent, awaiting_input=status == "NEEDS_INPUT")
        elif intent != "DISCARD_DRAFT":
            pending = status in ("NEEDS_INPUT", "NEEDS_CONFIRMATION", "REJECTED")
            if intent in ("CONFIRM_BOOKING", "BOOKING_ALTERNATIVES") and not active_draft:
                pending = False
            if status in ("COMPLETED", "SIMULATED"):
                context.pop("telescope_id", None)
                context.pop("target", None)
            context.update(module="booking", intent="BOOKING", awaiting_input=pending)
        return ChatResult(
            "booking", status, _format_booking_result(res), data=_booking_result_data(res),
            error_code=res.get("code"),
        )
    if intent == "HELP":
        return ChatResult(
            "system", "NEEDS_INPUT",
            "Try “Show operational optical telescopes” or “Can I see Jupiter tonight at 9 PM for one hour?”",
        )
    if new_search is None:
        new_search = (intent == "LIST_TELESCOPES" and TELESCOPE_LIST.search(turn.message)) or (
            intent == "LIST_VISIBLE_TARGETS" and TARGET_LIST.search(turn.message)
        )
    if context.get("module") != module or not advances_slot(context.get("intent"), intent) or new_search:
        context["slot"] = {}
    context.update(module=module, intent=intent)
    if module == "telescopes":
        result = telescopes.handle(turn, context, connection, now, instruments)
    else:
        result = astronomy.handle(turn, context, connection, now)
        if intent == "LIST_VISIBLE_TARGETS" and result.data.get("targets"):
            context.pop("booking_slots", None)
            result = replace(result, data={**result.data, "bookable": True})
    context["awaiting_input"] = result.status == "NEEDS_INPUT"
    return result


def register_routes(app, gemini=None):
    memory = ConversationMemory()

    def reject(message, error_code, http_status, session_id=None):
        return ChatResult("system", "REJECTED", message, error_code=error_code).response(session_id, http_status)

    @app.errorhandler(413)
    def too_large(_error):
        return reject("The chat request is too large.", "INVALID_MESSAGE", 413)

    @app.post("/api/chat")
    def chat():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return reject("Send a JSON object with a message.", "INVALID_REQUEST", 400)
        message = payload.get("message")
        if not isinstance(message, str) or not message.strip() or len(message) > 1000:
            return reject("Enter a message between 1 and 1,000 characters.", "INVALID_MESSAGE", 400)
        user_id = session.get("demo_user_id")
        session_id = payload.get("session_id")
        if session_id is None:
            if user_id is None:
                user_id = uuid4().hex
                session["demo_user_id"] = user_id
            session_id, conversation = memory.create(user_id)
        else:
            if not isinstance(session_id, str) or not re.fullmatch(r"[0-9a-f]{32}", session_id):
                return reject("Provide a valid session ID.", "INVALID_SESSION", 400)
            conversation = memory.for_user(session_id, user_id)
            if conversation is None:
                return reject("Start a new chat session and try again.", "SESSION_NOT_FOUND", 404)
        try:
            with conversation.lock:
                context = {
                    **conversation.context,
                    "slot": conversation.context.get("slot", {}).copy(),
                    "booking_slots": conversation.context.get("booking_slots", {}).copy(),
                }
                text = normalize_text(message)
                now = now_local()
                reset = text.strip(" .!?") in RESET_MESSAGES
                action = booking_intent(text, context)
                control = action and action[1] in {"CONFIRM_BOOKING", "DISCARD_DRAFT", *reservations.CONTROLS.values()}
                tool = gemini.route(message.strip(), context, conversation.history, now) if gemini and not reset and not control else None
                with get_db_connection() as connection:
                    if tool is None:
                        result = dispatch(connection, text, context, session_id, user_id, now)
                    else:
                        result = dispatch_tool(connection, text, context, session_id, user_id, now, tool)
                conversation.context = context
                if reset:
                    conversation.history.clear()
                else:
                    conversation.history.append({"user": message.strip(), "assistant": result.message})
                if tool and result.status == "COMPLETED" and result.module not in {"booking", "reservations"}:
                    result = replace(result, message=gemini.wording(tool, result))
        except sqlite3.Error:
            app.logger.exception("Chat database error")
            return reject("The demo database is temporarily unavailable.", "DATABASE_UNAVAILABLE", 503, session_id)
        return result.response(session_id, orchestration="gemini" if tool else "rules")
