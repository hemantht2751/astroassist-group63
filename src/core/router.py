import re
import sqlite3
from dataclasses import replace
from uuid import uuid4

from flask import request, session

from src.core.contracts import ChatRequest, ChatResult
from src.core.database import get_db_connection
from src.core.entities import normalize_text, parse_slot
from src.core.llm import FILTER_FIELDS
from src.core.memory import ConversationMemory
from src.core.time_slots import now_local
from src.modules.astronomy import handler as astronomy
from src.modules.astronomy.service import find_targets, resolve_target
from src.modules.telescopes import handler as telescopes
from src.modules.telescopes.service import catalog

TELESCOPE_LIST = re.compile(r"\b(?:telescopes|reflectors|refractors|which telescope)\b")
TARGET_LIST = re.compile(r"\b(?:visible targets|what(?: targets)? (?:is|are) visible|which targets|what can i (?:see|observe))\b")
UNKNOWN_TARGET = re.compile(
    r"\b(?:observe|see|watch) (?:(?:the|an?) )?(\w+)|"
    r"\bis (?:the )?(\w+)(?: \w+){0,5} visible\b"
)
TARGET_REFERENCES = {"it", "that", "this", "target", "something", "anything", "at", "for", "tonight", "tomorrow", "today"}
RESET_MESSAGES = {"reset", "start over", "new chat"}
UNKNOWN_TARGET_MESSAGE = "Which demo target? Try Jupiter, Moon, Orion Nebula (M42), or Saturn."


def detect_intent(text, entities, issues, context, target_ids, telescope_ids):
    previous = context.get("intent")
    prior_module = context.get("module")
    has_slot = bool(entities or issues)

    if re.search(r"\b(?:book|bookings?|reserve|reschedule|cancel|confirm|reservations?)\b", text):
        return "system", "BOOKING"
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
    elif infer_unknown_target and intent != "LIST_VISIBLE_TARGETS":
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
    duration = arguments.get("duration_minutes")
    slot_text = " ".join((
        arguments.get("date", ""), arguments.get("time", ""), f"{int(duration)} minutes" if duration else "",
    ))
    entities, issues = parse_slot(slot_text, now.date())
    _, explicit_issues = parse_slot(text, now.date())
    # Preserve unresolved field errors and ask about ambiguous written dates.
    issues.update({field: issue for field, issue in explicit_issues.items() if field == "date" or field not in entities})
    if "target" in arguments:
        target_id = resolve_target(connection, arguments["target"])
        target_ids = [target_id] if target_id else []
        if target_id is None:
            issues["target"] = UNKNOWN_TARGET_MESSAGE
    else:
        target_ids = find_targets(connection, text)

    instruments = catalog(connection) if tool.module == "telescopes" else []
    if "telescope" in arguments:
        telescope_ids = telescopes.match_telescopes(normalize_text(arguments["telescope"]), instruments)
        if not telescope_ids:
            issues["telescope_id"] = "Which telescope? Give its code or name, such as T03."
    else:
        telescope_ids = telescopes.match_telescopes(text, instruments) if instruments else []
    if tool.module == "telescopes":
        entities["filters"] = {field: arguments[field] for field in FILTER_FIELDS if field in arguments}
    match_entities(text, tool.intent, target_ids, telescope_ids, entities, issues,
                   infer_unknown_target="target" not in arguments)
    turn = ChatRequest(session_id, user_id, tool.intent, text, entities, issues)
    return handle_turn(connection, turn, context, now, instruments, tool.module,
                       new_search=arguments.get("new_search"))


def handle_turn(connection, turn, context, now, instruments, module, *, new_search=None):
    intent = turn.intent
    if intent == "BOOKING":
        for field in ("slot", "intent", "module", "awaiting_input"):
            context.pop(field, None)
        return ChatResult("system", "REJECTED", "Booking and reservation actions are pending integration.",
                          error_code="FEATURE_UNAVAILABLE")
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
                context = {**conversation.context, "slot": conversation.context.get("slot", {}).copy()}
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
