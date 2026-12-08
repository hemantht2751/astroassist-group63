"""M3: Multi-Turn Booking Workflow Handler."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from src.modules.booking import service

IST = ZoneInfo("Asia/Kolkata")
REQUIRED_SLOTS = ("telescope_id", "target_name", "start_time", "end_time", "observer_name")


def _format_code(tid: Any) -> str:
    return service._format_telescope_code(tid)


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
        return (
            "- Jupiter: 5 Dec, 8:00 PM – 11:00 PM IST\n"
            "- Moon: 5 Dec, 11:30 PM – 6 Dec, 12:00 AM IST\n"
            "- Orion Nebula: 5 Dec, 7:00 PM – 9:30 PM IST"
        )
    return "\n".join(f"- {it['name']} ({it['category']}): {it['window']}" for it in items)


def _compatible_telescopes_prompt(target_name: str) -> str:
    compat = service.list_compatible_telescopes(target_name)
    scopes = compat.get("telescopes", [])
    category = compat.get("category", "")
    if not scopes:
        return f"Which telescope would you like to book for {target_name} (e.g., T01, T03, T07)?"
    options = "; ".join(f"{s['code']} {s['name']} ({s['type']})" for s in scopes[:5])
    cat_label = f" ({category})" if category else ""
    return f"Compatible operational telescopes for {compat['target_name']}{cat_label}: {options}. Which telescope would you like to book?"


def build_confirmation_prompt(session_slots: Dict[str, Any]) -> Dict[str, Any]:
    """Build a NEEDS_CONFIRMATION review payload without writing to the database."""
    scope = _format_code(session_slots["telescope_id"])
    target = service.resolve_target_display_name(str(session_slots["target_name"]))
    window = _format_window_ist(session_slots["start_time"], session_slots["end_time"])
    observer = str(session_slots["observer_name"]).strip()
    session_slots["awaiting_confirmation"] = True
    return {
        "status": "NEEDS_CONFIRMATION",
        "collected_slots": {
            "telescope_id": scope,
            "target_name": target,
            "start_time": session_slots["start_time"],
            "end_time": session_slots["end_time"],
            "observer_name": observer,
        },
        "message": (
            f"Please confirm booking: {target} on {scope} ({window}) for {observer}. "
            f"Reply 'Confirm booking' to save or specify another telescope."
        ),
    }


def handle_alternative_telescopes(session_slots: Dict[str, Any]) -> Dict[str, Any]:
    """Find alternative telescopes for an active draft's target and time window."""
    target = session_slots.get("target_name")
    start_time = session_slots.get("start_time")
    end_time = session_slots.get("end_time")
    last_rejected = session_slots.get("last_conflicted_telescope")

    if not target or not start_time or not end_time:
        return {
            "status": "NEEDS_INPUT",
            "message": "Provide a target and time slot so I can check available telescopes.",
        }

    res = service.find_available_telescopes_for_slot(
        target_name=str(target),
        start_time=str(start_time),
        end_time=str(end_time),
        exclude_telescope_id=str(last_rejected) if last_rejected else None,
    )
    if res.get("status") == "REJECTED":
        return res

    scopes = res.get("telescopes", [])
    window = _format_window_ist(str(start_time), str(end_time))
    display_target = res.get("target_name") or str(target)
    if not scopes:
        return {
            "status": "REJECTED",
            "code": "NO_ALTERNATIVE_TELESCOPES",
            "message": f"No other compatible operational telescopes are free for {display_target} during {window}.",
            "telescopes": [],
        }

    return {
        "status": "NEEDS_INPUT",
        "message": f"Available telescopes for {display_target} ({window}): select one to review.",
        "telescopes": scopes,
    }


def _prompt_for_missing(missing: List[str], session_slots: Dict[str, Any]) -> str:
    first = missing[0]
    if first == "target_name":
        tid = session_slots.get("telescope_id")
        header = f"Targets observable with {_format_code(tid)}:" if tid else "Observable targets & timings:"
        return f"{header}\n{_targets_menu_lines(str(tid) if tid else None)}\nWhich target and time would you like to book?"
    if first == "telescope_id":
        target = session_slots.get("target_name")
        if target:
            return _compatible_telescopes_prompt(str(target))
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
            f"Ready to book {target} on {scope} ({window}). "
            f"Please enter your observer name to confirm:"
        )
    return "Please provide the remaining booking details."


def handle_find_slots(
    telescope_id: str,
    date_str: str = "2026-12-05",
    duration_hours: float = 2.0,
) -> Dict[str, Any]:
    if not telescope_id:
        return {
            "status": "NEEDS_INPUT",
            "missing_slots": ["telescope_id"],
            "message": "Please specify a telescope ID to search available slots.",
        }
    return service.find_available_slots(telescope_id, date_str, duration_hours)


def handle_booking_turn(
    session_slots: Dict[str, Any],
    incoming_slots: Dict[str, Any],
    *,
    confirmed: bool = False,
    telescope_explicitly_selected: bool = False,
) -> Dict[str, Any]:
    """
    Multi-turn booking handler:
    - Keeps draft state across slot conflicts and rejects.
    - Requires explicit confirmation (NEEDS_CONFIRMATION -> Confirm booking) before persisting.
    """
    cleaned_incoming = dict(incoming_slots)
    if cleaned_incoming.get("target_name"):
        cleaned_incoming["target_name"] = service.resolve_target_display_name(
            str(cleaned_incoming["target_name"])
        )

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
        # A new time window invalidates any prior confirmation prompt
        session_slots.pop("awaiting_confirmation", None)

    for key in (*REQUIRED_SLOTS, "notes", "dry_run"):
        val = cleaned_incoming.get(key)
        if val is not None and (not isinstance(val, str) or val.strip()):
            session_slots[key] = val.strip() if isinstance(val, str) else val

    if session_slots.get("telescope_id") and session_slots.get("target_name"):
        mismatch = service.check_telescope_compatibility(
            str(session_slots["telescope_id"]),
            str(session_slots["target_name"]),
        )
        if mismatch:
            session_slots["last_conflicted_telescope"] = _format_code(session_slots.pop("telescope_id"))
            session_slots.pop("awaiting_confirmation", None)
            return mismatch

    if session_slots.get("start_time") and session_slots.get("end_time"):
        bad_slot = service.validate_slot_and_visibility(
            target_name=str(session_slots.get("target_name") or ""),
            start_time=str(session_slots["start_time"]),
            end_time=str(session_slots["end_time"]),
        )
        if bad_slot:
            session_slots.pop("start_time", None)
            session_slots.pop("end_time", None)
            session_slots.pop("awaiting_confirmation", None)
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
                compat = service.list_compatible_telescopes(str(session_slots["target_name"]))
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

    # Check conflict before asking for confirmation or committing
    conflict_check = service.check_slot_conflicts(
        telescope_id=session_slots["telescope_id"],
        start_time=session_slots["start_time"],
        end_time=session_slots["end_time"],
    )
    if not conflict_check.get("available"):
        tid_code = _format_code(session_slots["telescope_id"])
        session_slots["last_conflicted_telescope"] = tid_code
        session_slots.pop("awaiting_confirmation", None)
        return {
            "status": "REJECTED",
            "code": "SLOT_CONFLICT",
            "message": f"Telescope {tid_code} already has a conflicting reservation in this slot.",
            "conflicts": conflict_check.get("conflicts", []),
        }

    is_dry_run = bool(session_slots.get("dry_run", False))
    if not is_dry_run and not confirmed and (
        telescope_explicitly_selected or not session_slots.get("awaiting_confirmation")
    ):
        return build_confirmation_prompt(session_slots)

    result = service.create_reservation(
        telescope_id=session_slots["telescope_id"],
        target_name=session_slots["target_name"],
        start_time=session_slots["start_time"],
        end_time=session_slots["end_time"],
        observer_name=session_slots["observer_name"],
        notes=session_slots.get("notes", ""),
        dry_run=is_dry_run,
    )

    if result.get("code") == "SLOT_CONFLICT":
        session_slots["last_conflicted_telescope"] = _format_code(session_slots["telescope_id"])
        session_slots.pop("awaiting_confirmation", None)
        return result

    if result.get("status") in ("COMPLETED", "SIMULATED"):
        for k in (*REQUIRED_SLOTS, "notes", "dry_run", "awaiting_confirmation", "last_conflicted_telescope"):
            session_slots.pop(k, None)

    return result