import re
import sqlite3
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from flask import request, session

from src.core.contracts import ChatRequest, ChatResult
from src.core.database import get_db_connection
from src.core.entities import normalize_text, parse_slot
from src.core.llm import FILTER_FIELDS
from src.core.memory import ConversationMemory
from src.core.time_slots import now_local
from src.modules.astronomy import handler as astronomy
from src.modules.astronomy.service import find_targets, resolve_target
from src.modules.booking import handle_booking_turn, handle_find_slots
from src.modules.booking.handler import handle_alternative_telescopes
from src.modules.booking.service import list_observable_targets_with_windows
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

EXPLICIT_BOOK_RE = re.compile(r"\b(?:book|reserve)\b")
BOOKING_CREATE_RE = re.compile(r"\b(?:book|bookings?|reserve|confirm|simulate|dry[\s-]?run)\b")
CONFIRM_BOOKING_RE = re.compile(r"\b(?:confirm(?:\s+booking)?|yes,?\s*confirm)\b")
ALTERNATIVE_TELESCOPE_RE = re.compile(
    r"\b(?:other|another|alternative|different)\s+telescope|"
    r"\bavailable\s+at\s+the\s+same\s+time\b|"
    r"\bwhich\s+telescope\s+is\s+available\b"
)
BOOKING_M4_RE = re.compile(
    r"\b(?:reschedule|cancel|delete|modify|my bookings?|list bookings?|reservations?)\b"
)
FIND_SLOTS_RE = re.compile(
    r"\b(?:available|open|free)\s+(?:observation\s+)?slots?\b|"
    r"\b(?:find|show|check|what|which)\b.*\bslots?\b"
)
ISO_DT_RANGE_RE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2})[T ](\d{1,2}:\d{2}(?::\d{2})?)\s*(?:to|-|–|until|till)\s*(\d{4}-\d{2}-\d{2})[T ](\d{1,2}:\d{2}(?::\d{2})?)\b"
)
TIME_RANGE_RE = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(?:to|-|–|until|till)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b"
)
SINGLE_TIME_RE = re.compile(r"\b(?:at|from)?\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b")
DURATION_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b|\b(\d+)\s*(?:minutes?|mins?|m)\b")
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


def _has_active_booking_draft(context) -> bool:
    draft = context.get("booking_slots") or {}
    return any(
        draft.get(k)
        for k in (
            "target_name",
            "start_time",
            "end_time",
            "observer_name",
            "last_conflicted_telescope",
            "awaiting_confirmation",
        )
    )


def detect_intent(text, entities, issues, context, target_ids, telescope_ids):
    previous = context.get("intent")
    prior_module = context.get("module")
    has_slot = bool(entities or issues)

    if FIND_SLOTS_RE.search(text):
        return "booking", "FIND_SLOTS"
    if BOOKING_M4_RE.search(text) and not BOOKING_CREATE_RE.search(text):
        return "system", "BOOKING_M4"
    if CONFIRM_BOOKING_RE.search(text) and (
        prior_module == "booking" or (context.get("booking_slots") or {}).get("awaiting_confirmation")
    ):
        return "booking", "BOOKING"
    if (prior_module == "booking" or _has_active_booking_draft(context)) and ALTERNATIVE_TELESCOPE_RE.search(text):
        if not TARGET_LIST.search(text) and not TELESCOPE_LIST.search(text):
            return "booking", "ALTERNATIVE_TELESCOPES"
    if BOOKING_CREATE_RE.search(text):
        return "booking", "BOOKING"
    if prior_module == "booking" and context.get("awaiting_input"):
        if not TARGET_LIST.search(text) and not TELESCOPE_LIST.search(text):
            return "booking", previous or "BOOKING"
    if re.search(r"\b(?:specs|specifications)\b", text):
        return "telescopes", "GET_TELESCOPE"
    if TARGET_LIST.search(text):
        return "astronomy", "LIST_VISIBLE_TARGETS"
    if TELESCOPE_LIST.search(text) and not telescope_ids:
        return "telescopes", "LIST_TELESCOPES"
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


def _to_24h(hour_str, minute_str, meridiem, fallback_meridiem=None):
    hour = int(hour_str)
    minute = int(minute_str or 0)
    mer = meridiem or fallback_meridiem
    if mer == "pm" and hour < 12:
        hour += 12
    elif mer == "am" and hour == 12:
        hour = 0
    return hour, minute


def _parse_local_dt(date_part: str, time_part: str) -> datetime:
    dt = datetime.fromisoformat(f"{date_part}T{time_part}")
    return dt.replace(tzinfo=IST) if dt.tzinfo is None else dt.astimezone(IST)


def _extract_date_str(text, entities, now):
    raw_date = entities.get("date")
    if isinstance(raw_date, datetime):
        return raw_date.date().isoformat()
    if isinstance(raw_date, date):
        return raw_date.isoformat()
    if isinstance(raw_date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date.strip()):
        return raw_date.strip()
    iso_match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    if iso_match:
        return iso_match.group(1)
    if "tomorrow" in text:
        return (now.date() + timedelta(days=1)).isoformat()
    return now.date().isoformat()


def _extract_time_window(text, entities, date_str):
    base_date = date.fromisoformat(date_str)

    if entities.get("start_time") and entities.get("end_time"):
        st, et = entities["start_time"], entities["end_time"]
        st_iso = st.astimezone(IST).isoformat() if isinstance(st, datetime) else str(st)
        et_iso = et.astimezone(IST).isoformat() if isinstance(et, datetime) else str(et)
        return st_iso, et_iso

    iso_rng = ISO_DT_RANGE_RE.search(text)
    if iso_rng:
        d1, t1, d2, t2 = iso_rng.groups()
        start_dt = _parse_local_dt(d1, t1)
        end_dt = _parse_local_dt(d2, t2)
        if end_dt <= start_dt:
            end_dt += timedelta(days=1)
        return start_dt.isoformat(), end_dt.isoformat()

    rng = TIME_RANGE_RE.search(text)
    if rng:
        h1, m1, mer1, h2, m2, mer2 = rng.groups()
        i1, i2 = int(h1), int(h2)
        if mer1 is None and mer2 is None:
            if 6 <= i1 <= 11:
                mer1 = "pm"
            if 6 <= i2 <= 11:
                mer2 = "pm"
            elif i2 == 12 and mer1 == "pm":
                mer2 = "am"
        sh, sm = _to_24h(h1, m1, mer1, mer2 if i1 <= i2 else None)
        eh, em = _to_24h(h2, m2, mer2, mer1 if i1 <= i2 else None)
        start_dt = datetime(base_date.year, base_date.month, base_date.day, sh, sm, tzinfo=IST)
        end_dt = datetime(base_date.year, base_date.month, base_date.day, eh, em, tzinfo=IST)
        if end_dt <= start_dt:
            end_dt += timedelta(days=1)
        return start_dt.isoformat(), end_dt.isoformat()

    start_dt = None
    ent_time = entities.get("time")
    if isinstance(ent_time, time):
        start_dt = datetime(base_date.year, base_date.month, base_date.day, ent_time.hour, ent_time.minute, tzinfo=IST)
    elif isinstance(ent_time, datetime):
        start_dt = ent_time.replace(tzinfo=IST) if ent_time.tzinfo is None else ent_time.astimezone(IST)
    else:
        st_match = SINGLE_TIME_RE.search(text)
        if st_match:
            sh, sm = _to_24h(*st_match.groups())
            start_dt = datetime(base_date.year, base_date.month, base_date.day, sh, sm, tzinfo=IST)

    if start_dt:
        dur_mins = entities.get("duration_minutes")
        if not dur_mins:
            dur_match = DURATION_RE.search(text)
            if dur_match:
                hrs, mins = dur_match.groups()
                dur_mins = int(float(hrs) * 60) if hrs else int(mins)
        dur_mins = int(dur_mins) if dur_mins else 60
        end_dt = start_dt + timedelta(minutes=dur_mins)
        return start_dt.isoformat(), end_dt.isoformat()

    return None, None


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
        candidate = obs_match.group(1).strip(" .,:;")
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


def _extract_booking_inputs(connection, turn, context, booking_slots, now):
    text = normalize_text(turn.message)
    entities = turn.entities
    prior_slot = context.get("slot", {})

    telescope_id = entities.get("telescope_id")
    if telescope_id is not None and str(telescope_id).strip().lower() in PRONOUN_WORDS:
        telescope_id = None
    if not telescope_id:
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

    target_name = _extract_target_for_booking(connection, text, entities, context)
    date_str = _extract_date_str(text, entities, now)
    start_time, end_time = _extract_time_window(text, entities, date_str)
    observer_name = entities.get("observer_name") or _extract_observer_name(
        turn.message,
        text,
        context,
        booking_slots,
        has_time_update=bool(start_time or end_time),
    )
    if observer_name is not None:
        observer_name = str(observer_name).strip()

    dry_run = (
        entities["dry_run"]
        if "dry_run" in entities
        else bool(re.search(r"\b(?:simulate|simulated|dry[\s-]?run|preview)\b", text))
    )

    dur_hours = 2.0
    if entities.get("duration_minutes"):
        dur_hours = round(float(entities["duration_minutes"]) / 60.0, 2)
    else:
        dur_match = DURATION_RE.search(text)
        if dur_match:
            hrs, mins = dur_match.groups()
            dur_hours = float(hrs) if hrs else round(int(mins) / 60.0, 2)

    incoming = {
        "telescope_id": telescope_id,
        "target_name": target_name,
        "start_time": start_time,
        "end_time": end_time,
        "observer_name": observer_name,
        "dry_run": dry_run if dry_run else None,
    }
    return incoming, date_str, dur_hours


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
    if status in ("COMPLETED", "SIMULATED") and "reservation" in res:
        r = res["reservation"]
        tag = "Simulated booking preview" if status == "SIMULATED" else f"Booking confirmed ({r['booking_id']})"
        window = _fmt_ist_window(r["start_time"], r["end_time"])
        return (
            f"{tag}: {r['target_name']} on telescope {r['telescope_id']} "
            f"({window}) for {r['observer_name']}."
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
    return {}


def dispatch(connection, text, context, session_id, user_id, now):
    if text.strip(" .!?") in RESET_MESSAGES:
        context.clear()
        return ChatResult("system", "COMPLETED", "Conversation reset. What would you like to explore?")

    entities, issues = parse_slot(text, now.date())
    target_ids = find_targets(connection, text)
    instruments = catalog(connection)
    telescope_ids = telescopes.match_telescopes(text, instruments)
    module, intent = detect_intent(text, entities, issues, context, target_ids, telescope_ids)

    match_entities(text, intent, target_ids, telescope_ids, entities, issues)
    turn = ChatRequest(session_id, user_id, intent, text, entities, issues)
    return handle_turn(connection, turn, context, now, instruments, module)


def match_entities(text, intent, target_ids, telescope_ids, entities, issues, *, infer_unknown_target=True):
    if len(target_ids) == 1:
        entities["target"] = target_ids[0]
    elif target_ids:
        issues["target"] = "Which one of those targets would you like to check?"
    elif infer_unknown_target and intent not in {"LIST_VISIBLE_TARGETS", "BOOKING", "FIND_SLOTS", "ALTERNATIVE_TELESCOPES"}:
        named_target = UNKNOWN_TARGET.search(text)
        if named_target:
            word = next(word for word in named_target.groups() if word)
            if word not in TARGET_REFERENCES:
                issues["target"] = UNKNOWN_TARGET_MESSAGE
    if len(telescope_ids) == 1:
        entities["telescope_id"] = telescope_ids[0]
    elif telescope_ids:
        issues["telescope_id"] = "Please choose one telescope by its code or name."


def dispatch_tool(connection, text, context, session_id, user_id, now, tool):
    arguments = tool.arguments
    module, intent = tool.module, tool.intent
    if (
        (context.get("module") == "booking" or _has_active_booking_draft(context))
        and ALTERNATIVE_TELESCOPE_RE.search(text)
        and not BOOKING_M4_RE.search(text)
    ):
        module, intent = "booking", "ALTERNATIVE_TELESCOPES"
    elif intent == "HELP" and context.get("module") == "booking" and context.get("awaiting_input"):
        module, intent = "booking", context.get("intent", "BOOKING")
    elif (
        module != "booking"
        and EXPLICIT_BOOK_RE.search(text)
        and not BOOKING_M4_RE.search(text)
        and not FIND_SLOTS_RE.search(text)
    ):
        module, intent = "booking", "BOOKING"

    duration = arguments.get("duration_minutes")
    slot_text = " ".join((
        arguments.get("date", ""), arguments.get("time", ""), f"{int(duration)} minutes" if duration else "",
    ))
    entities, issues = parse_slot(slot_text, now.date())
    _, explicit_issues = parse_slot(text, now.date())
    issues.update({field: issue for field, issue in explicit_issues.items() if field == "date" or field not in entities})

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
    turn = ChatRequest(session_id, user_id, intent, text, entities, issues)
    return handle_turn(connection, turn, context, now, instruments, module,
                       new_search=arguments.get("new_search"))


def handle_turn(connection, turn, context, now, instruments, module, *, new_search=None):
    intent = turn.intent
    if intent == "BOOKING_M4":
        for field in ("slot", "intent", "module", "awaiting_input"):
            context.pop(field, None)
        if not BOOKING_M4_RE.search(turn.message):
            return ChatResult(
                "system",
                "NEEDS_INPUT",
                "No booking confirmation is pending. Ask for visible targets or say 'book a slot' to start a new booking.",
            )
        return ChatResult(
            "system", "REJECTED",
            "Booking and reservation actions are pending integration.",
            error_code="FEATURE_UNAVAILABLE",
        )
    if module == "booking":
        booking_slots = context.setdefault("booking_slots", {})
        incoming, date_str, dur_hours = _extract_booking_inputs(connection, turn, context, booking_slots, now)
        if intent == "FIND_SLOTS":
            tid = incoming.get("telescope_id") or booking_slots.get("telescope_id") or ""
            res = handle_find_slots(tid, date_str, dur_hours)
        elif intent == "ALTERNATIVE_TELESCOPES":
            res = handle_alternative_telescopes(booking_slots)
        else:
            confirmed = bool(CONFIRM_BOOKING_RE.search(turn.message))
            res = handle_booking_turn(booking_slots, incoming, confirmed=confirmed)
        if res.get("status") in ("COMPLETED", "SIMULATED") and intent != "FIND_SLOTS":
            context.pop("telescope_id", None)
            context.pop("target", None)
        context.update(
            module="booking",
            intent=intent,
            awaiting_input=res.get("status") in ("NEEDS_INPUT", "NEEDS_CONFIRMATION"),
        )
        return ChatResult(
            "booking",
            res.get("status", "REJECTED"),
            _format_booking_result(res),
            data=_booking_result_data(res),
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
        if intent == "GET_TELESCOPE" and result.status == "COMPLETED":
            selected_tid = context.get("telescope_id") or turn.entities.get("telescope_id")
            booking_slots = context.setdefault("booking_slots", {})
            if selected_tid and (
                _has_active_booking_draft(context)
                or context.get("intent") in {"BOOKING", "ALTERNATIVE_TELESCOPES"}
            ):
                res = handle_booking_turn(
                    booking_slots,
                    {"telescope_id": str(selected_tid)},
                    telescope_explicitly_selected=True,
                )
                context.update(
                    module="booking",
                    intent="BOOKING",
                    awaiting_input=res.get("status") in ("NEEDS_INPUT", "NEEDS_CONFIRMATION"),
                )
                return ChatResult(
                    "booking",
                    res.get("status", "NEEDS_INPUT"),
                    _format_booking_result(res),
                    data=_booking_result_data(res),
                    error_code=res.get("code"),
                )
            if selected_tid:
                context["telescope_id"] = str(selected_tid)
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
                tool = gemini.route(message.strip(), context, conversation.history, now) if gemini and not reset else None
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
                if tool and result.status == "COMPLETED":
                    result = replace(result, message=gemini.wording(tool, result))
        except sqlite3.Error:
            app.logger.exception("Chat database error")
            return reject("The demo database is temporarily unavailable.", "DATABASE_UNAVAILABLE", 503, session_id)
        return result.response(session_id, orchestration="gemini" if tool else "rules")