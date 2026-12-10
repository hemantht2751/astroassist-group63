"""M3: Multi-Turn Booking Workflow Handler."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from src.core.time_slots import DEMO_DATE
from src.modules.booking import service

IST = ZoneInfo("Asia/Kolkata")
REQUIRED_SLOTS = ("telescope_id", "target_name", "start_time", "end_time", "observer_name")


def _format_code(tid: Any) -> str:
    s = str(tid).strip()
    return f"T{int(s):02d}" if s.isdigit() else s.upper()


def _format_window_ist(start_iso: str, end_iso: str) -> str:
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


def _targets_menu_lines(telescope_id: Optional[str] = None) -> str:
    items = service.list_observable_targets_with_windows(telescope_id)
    if not items:
        return "There are no upcoming demo visibility windows for this selection."
    return "\n".join(f"- {it['name']} ({it['category']}): {it['window']}" for it in items)


def _compatible_telescopes_prompt(target_name: str, equipment) -> str:
    compat = service.list_compatible_telescopes(target_name, equipment=equipment)
    scopes = compat.get("telescopes", [])
    category = compat.get("category", "")
    if not scopes:
        if equipment:
            return f"No operational telescope matches {target_name} and {', '.join(equipment)}. Try different equipment."
        return f"Which telescope would you like to book for {target_name} (e.g., T01, T03, T07)?"
    options = "; ".join(f"{s['code']} {s['name']} ({s['type']})" for s in scopes[:5])
    cat_label = f" ({category})" if category else ""
    return f"Compatible operational telescopes for {compat['target_name']}{cat_label}: {options}. Which telescope would you like to book?"


def _prompt_for_missing(missing: List[str], session_slots: Dict[str, Any]) -> str:
    first = missing[0]
    if first == "target_name":
        tid = session_slots.get("telescope_id")
        header = f"Targets observable with {_format_code(tid)}:" if tid else "Observable targets & timings:"
        return f"{header}\n{_targets_menu_lines(str(tid) if tid else None)}\nWhich target and time would you like to book?"
    if first == "telescope_id":
        target = session_slots.get("target_name")
        if target:
            return _compatible_telescopes_prompt(str(target), session_slots.get("equipment", ()))
        return "Which telescope would you like to book (e.g., T01, T03, T07)?"
    if first == "start_time":
        target = service.resolve_target_display_name(str(session_slots.get("target_name") or "")) or "this target"
        matches = [
            it for it in service.list_observable_targets_with_windows()
            if it["name"].lower() == target.lower()
        ]
        hint = f" (visible {matches[0]['window']})" if matches else ""
        return f"What time would you like to book {target}{hint}?"
    if first == "end_time":
        return "What end time would you like (e.g., 9:30 PM IST)?"
    if first == "observer_name":
        scope = _format_code(session_slots["telescope_id"])
        target = service.resolve_target_display_name(str(session_slots["target_name"]))
        window = _format_window_ist(session_slots["start_time"], session_slots["end_time"])
        return (
            f"Draft for {target} on {scope} ({window}). Enter the observer name to review it."
        )
    return "Please provide the remaining booking details."


def handle_find_slots(
    telescope_id: str,
    date_str: str = DEMO_DATE.isoformat(),
    duration_hours: float = 2.0,
    *,
    target_name: Optional[str] = None,
    equipment=(),
) -> Dict[str, Any]:
    """Handler for available-slot search queries."""
    if not telescope_id:
        return {
            "status": "NEEDS_INPUT",
            "missing_slots": ["telescope_id"],
            "message": "Please specify a telescope ID to search available slots.",
        }
    return service.find_available_slots(telescope_id, date_str, duration_hours, target_name=target_name, equipment=equipment)


def handle_booking_turn(
    session_slots: Dict[str, Any],
    incoming_slots: Dict[str, Any],
    *,
    confirm: bool = False,
    owner_id: str | None = None,
) -> Dict[str, Any]:
    """
    Multi-turn booking handler:
    - Normalizes target slugs/aliases to display names.
    - Validates incoming time windows before merging so invalid edits never pollute slots.
    - Validates telescope-target compatibility and visibility windows immediately.
    - Returns structured telescope or target cards when prompting for selection.
    """
    ready = session_slots.pop("ready_to_confirm", False)
    if confirm and not ready:
        return {
            "status": "NEEDS_INPUT",
            "message": "There is no booking ready to confirm. Provide or update the draft details first.",
        }
    cleaned_incoming = dict(incoming_slots)
    if cleaned_incoming.get("target_name"):
        cleaned_incoming["target_name"] = service.resolve_target_display_name(
            str(cleaned_incoming["target_name"])
        )

    # Validate incoming time window first so rejected time edits never overwrite prior slots or observer_name
    if cleaned_incoming.get("start_time") and cleaned_incoming.get("end_time"):
        target_for_check = str(
            cleaned_incoming.get("target_name") or session_slots.get("target_name") or ""
        )
        bad_slot = service.validate_slot_and_visibility(
            target_name=target_for_check,
            start_time=str(cleaned_incoming["start_time"]),
            end_time=str(cleaned_incoming["end_time"]),
        )
        if bad_slot:
            return bad_slot

    for key in (*REQUIRED_SLOTS, "date", "observing_night", "duration_minutes", "equipment", "notes", "dry_run"):
        val = cleaned_incoming.get(key)
        if val is not None and (not isinstance(val, str) or val.strip()):
            session_slots[key] = val.strip() if isinstance(val, str) else val

    equipment = session_slots.get("equipment", ())
    if session_slots.get("telescope_id"):
        mismatch = service.check_telescope_compatibility(
            str(session_slots["telescope_id"]),
            str(session_slots.get("target_name") or ""),
            equipment=equipment,
        )
        if mismatch:
            session_slots.pop("telescope_id", None)
            return mismatch

    # Re-validate existing time window if target was just provided after a time
    if session_slots.get("start_time") and session_slots.get("end_time"):
        bad_slot = service.validate_slot_and_visibility(
            target_name=str(session_slots.get("target_name") or ""),
            start_time=str(session_slots["start_time"]),
            end_time=str(session_slots["end_time"]),
        )
        if bad_slot:
            session_slots.pop("start_time", None)
            session_slots.pop("end_time", None)
            return bad_slot

    missing: List[str] = [
        slot
        for slot in REQUIRED_SLOTS
        if not session_slots.get(slot) or not str(session_slots.get(slot)).strip()
    ]
    if missing:
        payload: Dict[str, Any] = {
            "status": "NEEDS_INPUT",
            "missing_slots": missing,
            "collected_slots": {
                k: session_slots[k] for k in REQUIRED_SLOTS if session_slots.get(k)
            },
            "message": _prompt_for_missing(missing, session_slots),
        }
        if missing[0] == "target_name":
            tid = session_slots.get("telescope_id")
            targets = service.list_observable_targets_with_windows(str(tid) if tid else None)
            if targets:
                payload["targets"] = targets
                payload["message"] = (
                    f"Targets observable with {_format_code(tid)}. Choose one to book:"
                    if tid
                    else "Choose an observable target to book:"
                )
        elif missing[0] == "telescope_id":
            if session_slots.get("target_name"):
                compat = service.list_compatible_telescopes(str(session_slots["target_name"]), equipment=equipment)
                scopes = compat.get("telescopes", [])
                if scopes:
                    cat_label = f" ({compat['category']})" if compat.get("category") else ""
                    payload["telescopes"] = scopes
                    payload["message"] = (
                        f"Select a compatible operational telescope for {compat['target_name']}{cat_label}:"
                    )
            else:
                scopes = service.list_operational_telescopes()
                if scopes:
                    payload["telescopes"] = scopes
                    payload["message"] = "Select an operational telescope to book a slot:"
        return payload

    simulate = bool(session_slots.get("dry_run", False))
    result = service.create_reservation(
        telescope_id=session_slots["telescope_id"],
        target_name=session_slots["target_name"],
        start_time=session_slots["start_time"],
        end_time=session_slots["end_time"],
        observer_name=session_slots["observer_name"],
        notes=session_slots.get("notes", ""),
        dry_run=simulate or not confirm,
        owner_id=owner_id,
        equipment=equipment,
    )

    if result.get("status") == "SIMULATED" and not simulate:
        session_slots["ready_to_confirm"] = True
        draft = result["reservation"].copy()
        draft.pop("booking_id")
        draft["status"] = "PENDING_CONFIRMATION"
        return {"status": "NEEDS_CONFIRMATION", "draft": draft}

    if result.get("status") in ("COMPLETED", "SIMULATED"):
        session_slots.clear()

    return result
