"""M3: Observation Booking Service (Slot Search, Conflict Detection, Compatibility, Transactional Commit)."""

from __future__ import annotations

import json
import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from src.core.database import get_db_connection
from src.core.time_slots import Interval, now_local
from src.modules.astronomy import service as astronomy_service
from src.modules.telescopes import service as telescope_service

IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")
MAX_SLOT_HOURS = 6
NIGHT_START_HOUR = 18  # 18:00 IST
NIGHT_END_HOUR = 6     # 06:00 IST next day


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp, assuming IST if naive."""
    if not ts or not isinstance(ts, str):
        return None
    try:
        raw = ts.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(raw)
        return dt.replace(tzinfo=IST) if dt.tzinfo is None else dt.astimezone(IST)
    except (ValueError, OverflowError):
        return None


def _parse_utc(ts: Optional[str]) -> Optional[datetime]:
    """Parse a UTC timestamp from visibility_windows and convert to IST."""
    if not ts or not isinstance(ts, str):
        return None
    try:
        raw = ts.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(IST)
    except ValueError:
        return None


def _now_ist() -> datetime:
    return now_local().astimezone(IST)


def _generate_booking_id(now: datetime) -> str:
    return f"RES-{now.strftime('%Y%m%d')}-{uuid.uuid4().hex[:12].upper()}"


def _format_telescope_code(raw: Any) -> str:
    code = str(raw or "").strip().upper()
    digits = code.removeprefix("TEL-").removeprefix("T")
    return f"T{int(digits):02d}" if digits.isascii() and digits.isdecimal() and len(digits) <= 10 else code


def _format_telescope_card(scope: Dict[str, Any]) -> Dict[str, Any]:
    raw_tid = scope.get("code") or scope.get("id")
    return {
        **scope,
        "code": _format_telescope_code(raw_tid),
        "name": str(scope.get("name") or "").strip(),
        "type": str(scope.get("telescope_type") or "").strip(),
        "telescope_type": str(scope.get("telescope_type") or "").strip(),
        "supported_equipment": list(scope.get("supported_equipment") or []),
    }


def _fmt_dt_ist(dt: datetime) -> str:
    ist_dt = dt.astimezone(IST)
    day = ist_dt.strftime("%d %b").lstrip("0")
    clock = ist_dt.strftime("%I:%M %p").lstrip("0")
    return f"{day}, {clock}"


def _fmt_window_pair(start_dt: datetime, end_dt: datetime) -> str:
    s_ist = start_dt.astimezone(IST)
    e_ist = end_dt.astimezone(IST)
    s_day = s_ist.strftime("%d %b").lstrip("0")
    e_day = e_ist.strftime("%d %b").lstrip("0")
    s_clk = s_ist.strftime("%I:%M %p").lstrip("0")
    e_clk = e_ist.strftime("%I:%M %p").lstrip("0")
    if s_ist.date() == e_ist.date():
        return f"{s_day}, {s_clk} – {e_clk} IST"
    return f"{s_day}, {s_clk} – {e_day}, {e_clk} IST"


def _resolve_telescope(conn, telescope_id: str) -> Optional[Dict[str, Any]]:
    """Find a telescope by ID, code (e.g. T01), or name using M2's catalog."""
    needle = str(telescope_id).strip().lower()
    for row in telescope_service.catalog(conn):
        t = dict(row)
        tid = str(t.get("id") or t.get("telescope_id") or "").lower()
        code = str(t.get("code") or "").lower()
        name = str(t.get("name") or "").lower()
        if needle in (tid, name) or _format_telescope_code(telescope_id).lower() == code:
            return t
    return None


def _resolve_target_record(conn, target_name: str) -> Tuple[Optional[str], Optional[str]]:
    """Return (target_id, resolved_target_name) or (None, None) if unknown."""
    needle = str(target_name or "").strip()
    if not needle:
        return None, None
    resolved = astronomy_service.resolve_target(conn, needle)
    if not resolved:
        return None, None
    if isinstance(resolved, (str, int)):
        target_row = astronomy_service.get_target(conn, resolved)
        if target_row and not isinstance(target_row, (str, int)):
            t = dict(target_row)
            return str(t.get("id") or resolved), str(t.get("name") or needle)
        return str(resolved), needle
    t = dict(resolved)
    return str(t.get("id") or needle), str(t.get("name") or needle)


def resolve_target_display_name(target_name: str) -> str:
    """Resolve a target slug or alias (e.g. 'orion-nebula') to its display name ('Orion Nebula')."""
    if not target_name or not str(target_name).strip():
        return ""
    with get_db_connection() as conn:
        _, resolved = _resolve_target_record(conn, str(target_name))
        return resolved or str(target_name).strip()


def _get_target_windows(conn, target_id: str, target_name: str) -> List[Tuple[datetime, datetime]]:
    """Fetch merged (start_ist, end_ist) visibility windows from visibility_windows."""
    rows = conn.execute(
        """
        SELECT start_utc, end_utc
        FROM visibility_windows
        WHERE target_id = ?
           OR LOWER(target_id) = LOWER(?)
        ORDER BY start_utc ASC
        """,
        (str(target_id), target_name),
    ).fetchall()

    parsed: List[Tuple[datetime, datetime]] = []
    for r in rows:
        ws = _parse_utc(r["start_utc"])
        we = _parse_utc(r["end_utc"])
        if ws and we:
            parsed.append((ws, we))

    merged: List[Tuple[datetime, datetime]] = []
    for ws, we in sorted(parsed, key=lambda pair: pair[0]):
        if merged and ws <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], we))
        else:
            merged.append((ws, we))
    return merged


def next_target_observing_night(conn, target_name, now):
    """Return the evening date of the target's first remaining visibility window."""
    target_id, name = _resolve_target_record(conn, target_name)
    if target_id is None:
        return None
    for start, end in _get_target_windows(conn, target_id, name):
        if end > now:
            first_visible = max(start, now)
            return first_visible.date() - timedelta(days=first_visible.hour < NIGHT_END_HOUR)
    return None


def _target_category(conn, target_name: str) -> str:
    """Resolve the target's category from astronomical_objects."""
    tid, _ = _resolve_target_record(conn, target_name)
    if not tid:
        return ""
    row = conn.execute(
        "SELECT category FROM astronomical_objects WHERE id = ?",
        (str(tid),),
    ).fetchone()
    return str(row["category"]).strip() if row else ""


def _is_scope_compatible(scope: Dict[str, Any], category: str, equipment=()) -> bool:
    return telescope_service.is_compatible(
        scope, telescope_service.EquipmentRequirements(tuple(equipment), category or None),
    )


def list_operational_telescopes() -> List[Dict[str, Any]]:
    """Return full records for all operational telescopes for card rendering."""
    with get_db_connection() as conn:
        scopes: List[Dict[str, Any]] = []
        for row in telescope_service.catalog(conn):
            scope = dict(row)
            if telescope_service.is_operational(scope):
                scopes.append(_format_telescope_card(scope))
    return scopes


def list_observable_targets_with_windows(telescope_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Return targets from astronomical_objects with formatted strings and frontend window arrays."""
    items: List[Dict[str, Any]] = []
    now = _now_ist()
    with get_db_connection() as conn:
        scope = _resolve_telescope(conn, telescope_id) if telescope_id else None
        rows = conn.execute(
            "SELECT id, name, category FROM astronomical_objects ORDER BY name ASC"
        ).fetchall()

        for row in rows:
            tid = str(row["id"])
            name = str(row["name"]).strip()
            category = str(row["category"]).strip()
            if scope and not _is_scope_compatible(scope, category):
                continue
            wins = _get_target_windows(conn, tid, name)
            upcoming = [(ws, we) for ws, we in wins if we > now]
            display_wins = upcoming
            if not display_wins:
                continue
            win_str = ", ".join(_fmt_window_pair(ws, we) for ws, we in display_wins)
            items.append({
                "id": tid,
                "name": name,
                "category": category,
                "window": win_str,
                "windows": [
                    {"start": ws.isoformat(), "end": we.isoformat()}
                    for ws, we in display_wins
                ],
            })
    return items


# Backward-compatible alias
get_visible_target_windows = list_observable_targets_with_windows


def list_compatible_telescopes(target_name: str, *, equipment=()) -> Dict[str, Any]:
    """Return operational telescopes matching the target and requested equipment."""
    with get_db_connection() as conn:
        _, resolved_name = _resolve_target_record(conn, target_name)
        if resolved_name is None:
            return {"target_name": target_name, "category": "", "telescopes": []}
        category = _target_category(conn, resolved_name)
        compatible: List[Dict[str, Any]] = []
        for row in telescope_service.catalog(conn):
            scope = dict(row)
            if not telescope_service.is_operational(scope):
                continue
            if _is_scope_compatible(scope, category, equipment):
                compatible.append(_format_telescope_card(scope))
    return {"target_name": resolved_name, "category": category, "telescopes": compatible}


def check_telescope_compatibility(telescope_id: str, target_name: str, *, equipment=()) -> Optional[Dict[str, Any]]:
    """Return compatible telescope cards when the selected telescope fails a requirement."""
    if not telescope_id:
        return None
    with get_db_connection() as conn:
        scope = _resolve_telescope(conn, telescope_id)
        if not scope:
            return _reject("UNKNOWN_TELESCOPE", f"Telescope '{telescope_id}' was not found.")
        if not telescope_service.is_operational(scope):
            return _reject("EQUIPMENT_UNAVAILABLE", f"Telescope {scope['code']} is unavailable.")
        category = _target_category(conn, target_name)
        if _is_scope_compatible(scope, category, equipment):
            return None

    compat = list_compatible_telescopes(target_name, equipment=equipment)
    tid_code = _format_telescope_code(telescope_id)
    hint = " Select a compatible telescope below:" if compat["telescopes"] else ""
    if not _is_scope_compatible(scope, "", equipment):
        return _reject("INCOMPATIBLE_EQUIPMENT", _equipment_message(tid_code, equipment) + hint,
                       compatible_telescopes=compat["telescopes"], telescopes=compat["telescopes"])
    return {
        "status": "REJECTED",
        "code": "INCOMPATIBLE_TELESCOPE",
        "message": f"{tid_code} is not compatible with {compat['target_name']} ({category}).{hint}",
        "compatible_telescopes": compat["telescopes"],
        "telescopes": compat["telescopes"],
    }


def _reject(code, message, **data):
    return {"status": "REJECTED", "code": code, "message": message, **data}


def validate_slot_and_visibility(target_name, start_time, end_time, *, connection=None):
    """Check the full interval against the demo clock and the M2 visibility rule."""
    start, end = _parse_iso(start_time), _parse_iso(end_time)
    if start is None or end is None:
        return _reject("INVALID_TIME_FORMAT", "Use a valid date and time.")
    if start >= end:
        return _reject("INVALID_TIME_RANGE", "End time must be after start time.")
    if end - start > timedelta(hours=MAX_SLOT_HOURS):
        return _reject("EXCEEDS_MAX_DURATION", f"Maximum booking duration is {MAX_SLOT_HOURS} hours.")
    now = _now_ist()
    if start <= now:
        return _reject("PAST_TIME_SLOT", f"Choose a time after the demo clock ({_fmt_dt_ist(now)} IST).")

    # The chat may collect time before a target has been selected.
    if not target_name:
        return None
    with (get_db_connection() if connection is None else nullcontext(connection)) as conn:
        target_id, name = _resolve_target_record(conn, target_name)
        if target_id is None:
            return _reject("UNKNOWN_TARGET", f"Target '{target_name}' was not found.")
        visibility = astronomy_service.check_visibility(target_id, start, end, connection=conn)
        if not visibility.ok:
            windows = _get_target_windows(conn, target_id, name)
            allowed = ", ".join(_fmt_window_pair(ws, we) for ws, we in windows if we > now)
            message = f"{name} is not visible for that full interval."
            message += f" Demo visibility: {allowed}." if allowed else " There are no upcoming demo visibility windows."
            return _reject("OUTSIDE_VISIBILITY_WINDOW", message, allowed_windows=allowed)
    return None


def _conflicts(conn, telescope_code, start, end, *, exclude_booking_id=None):
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT booking_id, target_id, observer_name, start_time, end_time
            FROM reservations
            WHERE telescope_id COLLATE NOCASE IN (?, ?)
              AND status = 'CONFIRMED'
              AND booking_id IS NOT ?
              AND julianday(start_time) < julianday(?)
              AND julianday(end_time) > julianday(?)
            ORDER BY julianday(start_time), booking_id
            """,
            (telescope_code, f"TEL-{telescope_code[1:]}", exclude_booking_id, end.isoformat(), start.isoformat()),
        )
    ]


def _equipment_message(telescope_code, equipment):
    return f"Telescope {telescope_code} does not support all requested equipment ({', '.join(equipment)})."


def _check_equipment(conn, telescope, category, start=None, end=None, *, equipment=()):
    return telescope_service.check_equipment(
        telescope["id"], telescope_service.EquipmentRequirements(tuple(equipment), category),
        start, end, connection=conn,
    )


def check_slot_conflicts(telescope_id: str, start_time: str, end_time: str) -> Dict[str, Any]:
    """Return confirmed reservations overlapping the half-open interval."""
    start, end = _parse_iso(start_time), _parse_iso(end_time)
    if not telescope_id or start is None or end is None or start >= end:
        return _reject("INVALID_TIME_RANGE", "Provide a telescope and a valid time range.", available=False, conflicts=[])
    with get_db_connection() as conn:
        telescope = _resolve_telescope(conn, telescope_id)
        if telescope is None:
            return _reject("UNKNOWN_TELESCOPE", f"Telescope '{telescope_id}' was not found.",
                           available=False, conflicts=[])
        code = telescope["code"]
        conflicts = _conflicts(conn, code, start, end)
    return {
        "status": "COMPLETED", "available": not conflicts, "telescope_id": code,
        "start_time": start.isoformat(), "end_time": end.isoformat(), "conflicts": conflicts,
    }


def find_booking_alternatives(telescope_id, target_name, start_time, end_time, *, equipment=()):
    """Find other compatible, unreserved telescopes for an unchanged draft interval."""
    with get_db_connection() as conn:
        issue = validate_slot_and_visibility(target_name, start_time, end_time, connection=conn)
        if issue:
            return issue
        start, end = _parse_iso(start_time), _parse_iso(end_time)
        category = _target_category(conn, target_name)
        original = _resolve_telescope(conn, telescope_id) if telescope_id else None
        telescopes = [
            _format_telescope_card(scope)
            for scope in telescope_service.catalog(conn)
            if (original is None or scope["id"] != original["id"])
            and _check_equipment(conn, scope, category, start, end, equipment=equipment).ok
            and not _conflicts(conn, scope["code"], start, end)
        ]
        name = _resolve_target_record(conn, target_name)[1]
    period = _fmt_window_pair(start, end)
    if not telescopes:
        return _reject("NO_BOOKABLE_TELESCOPE",
                       f"No other telescope can be booked for {name} ({period}). Try another time.")
    return {
        "status": "NEEDS_INPUT", "telescopes": telescopes,
        "message": f"Select a telescope available for {name} ({period}). Your booking details are saved in this draft.",
    }


def _open_windows(conn, telescope, search):
    start, end = search.start.astimezone(IST), search.end.astimezone(IST)
    reserved = [
        (_parse_iso(row["start_time"]), _parse_iso(row["end_time"]))
        for row in _conflicts(conn, telescope["code"], start, end)
    ]
    start_sql, end_sql = search.sql_bounds()
    maintenance = conn.execute(
        """
        SELECT start_utc, end_utc FROM maintenance_windows
        WHERE telescope_id = ? AND start_utc < ? AND end_utc > ?
        """,
        (telescope["id"], end_sql, start_sql),
    )
    blocked = reserved + [(_parse_utc(row["start_utc"]), _parse_utc(row["end_utc"])) for row in maintenance]
    cursor = start
    for block_start, block_end in sorted(block for block in blocked if all(block)):
        if block_start > cursor:
            yield Interval(cursor, min(block_start, end))
        cursor = max(cursor, block_end)
    if cursor < end:
        yield Interval(cursor, end)


def find_available_slots(telescope_id: str, date_str: str, duration_hours: float = 2.0, *, target_name=None, equipment=()):
    """Find night windows with enough time after excluding reservations and maintenance."""
    if not 0 < duration_hours <= MAX_SLOT_HOURS:
        return _reject("INVALID_DURATION", f"Duration must be positive and at most {MAX_SLOT_HOURS} hours.",
                       available_slots=[])
    try:
        night_start = datetime.fromisoformat(f"{date_str}T{NIGHT_START_HOUR:02d}:00:00").replace(tzinfo=IST)
        night_end = (night_start + timedelta(days=1)).replace(hour=NIGHT_END_HOUR)
    except (ValueError, OverflowError):
        return _reject("INVALID_DATE", "Use YYYY-MM-DD format for the observation night.", available_slots=[])

    now = _now_ist()
    start = max(night_start, now.replace(second=0, microsecond=0) + timedelta(minutes=1))
    with get_db_connection() as conn:
        telescope = _resolve_telescope(conn, telescope_id)
        if telescope is None:
            return _reject("UNKNOWN_TELESCOPE", f"Telescope '{telescope_id}' was not found.", available_slots=[])
        target_id = None
        category = None
        if target_name:
            target_id, _ = _resolve_target_record(conn, target_name)
            if target_id is None:
                return _reject("UNKNOWN_TARGET", f"Target '{target_name}' was not found.", available_slots=[])
            category = _target_category(conn, target_name)
        result = _check_equipment(conn, telescope, category, equipment=equipment)
        if not result.ok:
            return _reject(result.error_code, f"Telescope {telescope['code']} is unavailable for this request.",
                           available_slots=[])
        windows = list(_open_windows(conn, telescope, Interval(start, night_end))) if start < night_end else []
        if target_id:
            windows = [
                visible
                for window in windows
                for visible in astronomy_service.find_visibility_windows(target_id, window, connection=conn)
            ]
        available = [
            {"start_time": window.start.astimezone(IST).isoformat(), "end_time": window.end.astimezone(IST).isoformat()}
            for window in windows
            if window.end - window.start >= timedelta(hours=duration_hours)
        ]
    return {
        "status": "COMPLETED", "telescope_id": telescope["code"], "date": date_str,
        "duration_hours": duration_hours, "available_slots": available,
    }


def validate_reservation_slot(
    conn, telescope_id, target_name, start_time, end_time, *, equipment=(), exclude_booking_id=None,
):
    """Check a proposed slot using the caller's connection and any held write lock."""
    issue = validate_slot_and_visibility(target_name, start_time, end_time, connection=conn)
    if issue:
        return issue
    target_id, name = _resolve_target_record(conn, target_name)
    if target_id is None:
        return _reject("UNKNOWN_TARGET", "Choose a known demo target.")
    telescope = _resolve_telescope(conn, telescope_id)
    if telescope is None:
        return _reject("UNKNOWN_TELESCOPE", f"Telescope '{telescope_id}' was not found.")

    start, end = _parse_iso(start_time), _parse_iso(end_time)
    code = telescope["code"]
    result = _check_equipment(conn, telescope, _target_category(conn, name), start, end, equipment=equipment)
    if not result.ok:
        if result.error_code == "INCOMPATIBLE_EQUIPMENT":
            if not _is_scope_compatible(telescope, "", equipment):
                return _reject("INCOMPATIBLE_EQUIPMENT", _equipment_message(code, equipment))
            return _reject("INCOMPATIBLE_TELESCOPE", f"Telescope {code} cannot observe {name}.")
        return _reject("EQUIPMENT_UNAVAILABLE", f"Telescope {code} is unavailable during that slot.")
    conflicts = _conflicts(conn, code, start, end, exclude_booking_id=exclude_booking_id)
    if conflicts:
        return _reject("SLOT_CONFLICT", f"Telescope {code} already has a conflicting reservation in this slot.",
                       conflicts=conflicts)
    return {
        "telescope_id": code, "target_id": target_id, "target_name": name,
        "start_time": start.isoformat(), "end_time": end.isoformat(),
    }


def create_reservation(
    telescope_id: str,
    target_name: str,
    start_time: str,
    end_time: str,
    observer_name: str,
    notes: str = "",
    dry_run: bool = False,
    *,
    owner_id: str | None = None,
    equipment=(),
) -> Dict[str, Any]:
    """Validate a booking and lock the database before checking and inserting a confirmed row."""
    observer_name = str(observer_name or "").strip()
    if not observer_name:
        return _reject("OBSERVER_REQUIRED", "Provide an observer name.")
    with get_db_connection() as conn:
        if not dry_run:
            conn.execute("BEGIN IMMEDIATE")
        slot = validate_reservation_slot(conn, telescope_id, target_name, start_time, end_time, equipment=equipment)
        if slot.get("status") == "REJECTED":
            return slot

        now = _now_ist()
        record = {
            **slot,
            "booking_id": "SIM-PREVIEW" if dry_run else _generate_booking_id(now),
            "observer_name": observer_name,
            "equipment": list(equipment),
            "status": "SIMULATED" if dry_run else "CONFIRMED", "notes": (notes or "").strip(),
            "created_at": now.isoformat(),
        }
        if dry_run:
            return {
                "status": "SIMULATED", "message": "Dry-run validation passed. No reservation was written.",
                "reservation": record,
            }

        conn.execute(
            """
            INSERT INTO reservations
            (booking_id, telescope_id, target_id, observer_name, start_time, end_time, status, notes, created_at,
             owner_id, equipment)
            VALUES (:booking_id, :telescope_id, :target_id, :observer_name, :start_time, :end_time,
                    :status, :notes, :created_at, :owner_id, :equipment)
            """,
            {**record, "owner_id": owner_id, "equipment": json.dumps(record["equipment"])},
        )
    return {
        "status": "COMPLETED",
        "message": f"Reservation {record['booking_id']} confirmed for {record['target_name']} on {record['telescope_id']}.",
        "reservation": record,
    }
