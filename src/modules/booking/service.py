"""M3: Observation Booking Service (Slot Search, Conflict Detection, Compatibility, Transactional Commit)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from src.core.database import get_db_connection
from src.modules.astronomy import service as astronomy_service
from src.modules.telescopes import service as telescope_service

IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")
MAX_SLOT_HOURS = 6
NIGHT_START_HOUR = 18  # 18:00 IST
NIGHT_END_HOUR = 6     # 06:00 IST next day
OPTICAL_TYPES = {"reflector", "refractor", "optical", "catadioptric"}


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp, assuming IST if naive."""
    if not ts or not isinstance(ts, str):
        return None
    try:
        raw = ts.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(raw)
        return dt.replace(tzinfo=IST) if dt.tzinfo is None else dt.astimezone(IST)
    except ValueError:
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
    """Resolve current observatory demo clock (defaults to 2026-12-05 18:00 IST)."""
    try:
        from src.core import time_slots

        for attr in ("now_local", "get_demo_now", "DEMO_NOW", "DEFAULT_NOW"):
            val = getattr(time_slots, attr, None)
            dt = val() if callable(val) else val
            if isinstance(dt, datetime):
                return dt.replace(tzinfo=IST) if dt.tzinfo is None else dt.astimezone(IST)
            if isinstance(dt, str):
                parsed = _parse_iso(dt)
                if parsed:
                    return parsed
    except Exception:
        pass
    return datetime(2026, 12, 5, 18, 0, 0, tzinfo=IST)


def _generate_booking_id(now: datetime) -> str:
    return f"RES-{now.strftime('%Y%m%d')}-{uuid.uuid4().hex[:4].upper()}"


def _format_telescope_code(raw: Any) -> str:
    s = str(raw or "").strip()
    return f"T{int(s):02d}" if s.isdigit() else s.upper()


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
    needle_num = str(int(needle[1:])) if needle.startswith("t") and needle[1:].isdigit() else needle
    for row in telescope_service.catalog(conn):
        t = dict(row)
        tid = str(t.get("id") or t.get("telescope_id") or "").lower()
        code = str(t.get("code") or "").lower()
        name = str(t.get("name") or "").lower()
        if needle in (tid, code, name) or needle_num == tid:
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


def _is_scope_compatible(scope: Dict[str, Any], category: str) -> bool:
    """Check whether a telescope supports a given target category via supported_targets."""
    if not category:
        return True
    cat = category.strip().lower()

    supported = (
        scope.get("supported_targets")
        or scope.get("supported_categories")
        or scope.get("target_categories")
    )
    if supported:
        if isinstance(supported, str):
            supported_items = {s.strip().lower() for s in supported.split(",") if s.strip()}
        else:
            supported_items = {str(s).strip().lower() for s in supported}
        return cat in supported_items

    scope_type = str(scope.get("telescope_type") or scope.get("type") or "").strip().lower()
    if "radio" in cat:
        return scope_type == "radio"
    if "solar" in cat or "sun" in cat:
        return scope_type == "solar"
    return scope_type in OPTICAL_TYPES or not scope_type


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
            display_wins = upcoming or wins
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


def list_compatible_telescopes(target_name: str) -> Dict[str, Any]:
    """Return full operational telescope records compatible with target_name's category."""
    with get_db_connection() as conn:
        _, resolved_name = _resolve_target_record(conn, target_name)
        display_name = resolved_name or target_name
        category = _target_category(conn, display_name)
        compatible: List[Dict[str, Any]] = []
        for row in telescope_service.catalog(conn):
            scope = dict(row)
            if not telescope_service.is_operational(scope):
                continue
            if _is_scope_compatible(scope, category):
                compatible.append(_format_telescope_card(scope))
    return {"target_name": display_name, "category": category, "telescopes": compatible}


def check_telescope_compatibility(telescope_id: str, target_name: str) -> Optional[Dict[str, Any]]:
    """Return a REJECTED dict with compatible telescope cards if telescope_id cannot observe target_name."""
    if not telescope_id or not target_name:
        return None
    with get_db_connection() as conn:
        scope = _resolve_telescope(conn, telescope_id)
        if not scope:
            return None
        category = _target_category(conn, target_name)
        if _is_scope_compatible(scope, category):
            return None

    compat = list_compatible_telescopes(target_name)
    tid_code = _format_telescope_code(telescope_id)
    hint = " Select a compatible telescope below:" if compat["telescopes"] else ""
    return {
        "status": "REJECTED",
        "code": "INCOMPATIBLE_TELESCOPE",
        "message": f"{tid_code} is not compatible with {compat['target_name']} ({category}).{hint}",
        "compatible_telescopes": compat["telescopes"],
        "telescopes": compat["telescopes"],
    }


def validate_slot_and_visibility(
    target_name: str,
    start_time: str,
    end_time: str,
) -> Optional[Dict[str, Any]]:
    """
    Validate time range, observatory clock, max duration, and target visibility window.
    Returns a REJECTED dict with allowed IST windows if invalid, or None if valid.
    """
    now = _now_ist()
    start_dt, end_dt = _parse_iso(start_time), _parse_iso(end_time)
    if not start_dt or not end_dt:
        return {"status": "REJECTED", "code": "INVALID_TIME_FORMAT", "message": "Use a valid date and time."}
    if start_dt >= end_dt:
        return {"status": "REJECTED", "code": "INVALID_TIME_RANGE", "message": "End time must be after start time."}

    duration_h = (end_dt - start_dt).total_seconds() / 3600.0
    if duration_h > MAX_SLOT_HOURS:
        return {
            "status": "REJECTED",
            "code": "EXCEEDS_MAX_DURATION",
            "message": f"Maximum booking duration is {MAX_SLOT_HOURS} hours.",
        }

    with get_db_connection() as conn:
        tid, resolved_name = _resolve_target_record(conn, target_name)
        windows = (
            _get_target_windows(conn, tid or target_name, resolved_name or target_name)
            if (tid or target_name)
            else []
        )
        allowed_str = ", ".join(_fmt_window_pair(ws, we) for ws, we in windows)

        if start_dt < now:
            hint = (
                f" Available time is only {allowed_str}. I can book only within this window."
                if allowed_str
                else f" Current observatory time is {_fmt_dt_ist(now)} IST."
            )
            return {
                "status": "REJECTED",
                "code": "PAST_TIME_SLOT",
                "message": f"{_fmt_dt_ist(start_dt)} IST is before current observatory time ({_fmt_dt_ist(now)} IST).{hint}",
                "allowed_windows": allowed_str,
            }

        if windows:
            fits = any(start_dt >= ws and end_dt <= we for ws, we in windows)
            if not fits:
                label = resolved_name or target_name
                return {
                    "status": "REJECTED",
                    "code": "OUTSIDE_VISIBILITY_WINDOW",
                    "message": (
                        f"Available time for {label} is only {allowed_str}. "
                        f"I can book only within this window."
                    ),
                    "allowed_windows": allowed_str,
                }

    return None


def check_slot_conflicts(
    telescope_id: str,
    start_time: str,
    end_time: str,
) -> Dict[str, Any]:
    """Return any CONFIRMED reservations overlapping [start_time, end_time)."""
    start_dt, end_dt = _parse_iso(start_time), _parse_iso(end_time)
    if not telescope_id or not start_dt or not end_dt or start_dt >= end_dt:
        return {
            "status": "REJECTED",
            "code": "INVALID_TIME_RANGE",
            "available": False,
            "message": "Provide a valid telescope_id and ISO-8601 start_time < end_time.",
            "conflicts": [],
        }

    tid = _format_telescope_code(telescope_id)
    with get_db_connection() as conn:
        rows = conn.execute(
            """
            SELECT booking_id, target_id, observer_name, start_time, end_time
            FROM reservations
            WHERE UPPER(telescope_id) = ?
              AND status = 'CONFIRMED'
              AND start_time < ?
              AND end_time > ?
            ORDER BY start_time ASC
            """,
            (tid, end_dt.isoformat(), start_dt.isoformat()),
        ).fetchall()

    conflicts = [dict(r) for r in rows]
    return {
        "status": "COMPLETED",
        "available": len(conflicts) == 0,
        "telescope_id": tid,
        "start_time": start_dt.isoformat(),
        "end_time": end_dt.isoformat(),
        "conflicts": conflicts,
    }


def find_available_slots(
    telescope_id: str,
    date_str: str,
    duration_hours: float = 2.0,
) -> Dict[str, Any]:
    """Find open observation windows on a night (18:00 IST -> 06:00 IST next day)."""
    if duration_hours <= 0 or duration_hours > MAX_SLOT_HOURS:
        return {
            "status": "REJECTED",
            "code": "INVALID_DURATION",
            "message": f"Duration must be between 0 and {MAX_SLOT_HOURS} hours.",
            "available_slots": [],
        }

    try:
        night_start = datetime.fromisoformat(
            f"{date_str}T{NIGHT_START_HOUR:02d}:00:00+05:30"
        ).astimezone(IST)
    except ValueError:
        return {
            "status": "REJECTED",
            "code": "INVALID_DATE",
            "message": "Use YYYY-MM-DD format for date_str.",
            "available_slots": [],
        }

    night_end = (night_start + timedelta(days=1)).replace(
        hour=NIGHT_END_HOUR, minute=0, second=0
    )
    tid = _format_telescope_code(telescope_id)

    with get_db_connection() as conn:
        booked = conn.execute(
            """
            SELECT start_time, end_time
            FROM reservations
            WHERE UPPER(telescope_id) = ?
              AND status = 'CONFIRMED'
              AND start_time < ?
              AND end_time > ?
            ORDER BY start_time ASC
            """,
            (tid, night_end.isoformat(), night_start.isoformat()),
        ).fetchall()

    cursor = max(night_start, _now_ist())
    min_delta = timedelta(hours=duration_hours)
    free_slots: List[Dict[str, str]] = []

    for row in booked:
        b_start = _parse_iso(row["start_time"])
        b_end = _parse_iso(row["end_time"])
        if b_start and b_start > cursor and (b_start - cursor) >= min_delta:
            free_slots.append({"start_time": cursor.isoformat(), "end_time": b_start.isoformat()})
        if b_end and b_end > cursor:
            cursor = b_end

    if night_end > cursor and (night_end - cursor) >= min_delta:
        free_slots.append({"start_time": cursor.isoformat(), "end_time": night_end.isoformat()})

    return {
        "status": "COMPLETED",
        "telescope_id": tid,
        "date": date_str,
        "duration_hours": duration_hours,
        "available_slots": free_slots,
    }


def create_reservation(
    telescope_id: str,
    target_name: str,
    start_time: str,
    end_time: str,
    observer_name: str,
    notes: str = "",
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Validate time, M2 target/visibility/telescope compatibility, and commit atomically
    inside a SQLite BEGIN IMMEDIATE transaction.
    """
    telescope_id = str(telescope_id or "").strip()
    target_name = str(target_name or "").strip()
    observer_name = str(observer_name or "").strip()

    slot_check = validate_slot_and_visibility(target_name, start_time, end_time)
    if slot_check:
        return slot_check

    now = _now_ist()
    start_dt = _parse_iso(start_time)
    end_dt = _parse_iso(end_time)
    booking_id = _generate_booking_id(now)

    with get_db_connection() as conn:
        target_id, resolved_target_name = _resolve_target_record(conn, target_name)
        if not target_id or not resolved_target_name:
            return {"status": "REJECTED", "code": "UNKNOWN_TARGET", "message": f"Target '{target_name}' not found."}

        scope = _resolve_telescope(conn, telescope_id)
        if not scope:
            return {"status": "REJECTED", "code": "UNKNOWN_TELESCOPE", "message": f"Telescope '{telescope_id}' not found."}
        if not telescope_service.is_operational(scope):
            return {"status": "REJECTED", "code": "EQUIPMENT_UNAVAILABLE", "message": f"Telescope '{telescope_id}' is not operational."}

        category = _target_category(conn, resolved_target_name)
        if not _is_scope_compatible(scope, category):
            return check_telescope_compatibility(telescope_id, resolved_target_name) or {
                "status": "REJECTED",
                "code": "INCOMPATIBLE_TELESCOPE",
                "message": f"Telescope '{telescope_id}' is not compatible with {resolved_target_name}.",
            }

        raw_tid = scope.get("code") or scope.get("id") or telescope_id
        tid = _format_telescope_code(raw_tid)

        record = {
            "booking_id": booking_id,
            "telescope_id": tid,
            "target_id": target_id,
            "target_name": resolved_target_name,
            "observer_name": observer_name,
            "start_time": start_dt.isoformat(),
            "end_time": end_dt.isoformat(),
            "status": "CONFIRMED",
            "notes": (notes or "").strip(),
            "created_at": now.isoformat(),
        }

        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("BEGIN IMMEDIATE")
        conflicts = conn.execute(
            """
            SELECT booking_id, target_id, observer_name, start_time, end_time
            FROM reservations
            WHERE UPPER(telescope_id) = ?
              AND status = 'CONFIRMED'
              AND start_time < ?
              AND end_time > ?
            """,
            (tid, end_dt.isoformat(), start_dt.isoformat()),
        ).fetchall()

        if conflicts:
            conn.rollback()
            return {
                "status": "REJECTED",
                "code": "SLOT_CONFLICT",
                "message": f"Telescope {tid} already has a conflicting reservation in this slot.",
                "conflicts": [dict(c) for c in conflicts],
            }

        if dry_run:
            conn.rollback()
            return {
                "status": "SIMULATED",
                "message": "Dry-run validation passed. No reservation was written.",
                "reservation": {**record, "booking_id": "SIM-PREVIEW", "status": "SIMULATED"},
            }

        conn.execute(
            """
            INSERT INTO reservations
            (booking_id, telescope_id, target_id, observer_name,
             start_time, end_time, status, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'CONFIRMED', ?, ?)
            """,
            (
                booking_id,
                tid,
                target_id,
                record["observer_name"],
                record["start_time"],
                record["end_time"],
                record["notes"],
                record["created_at"],
            ),
        )

    return {
        "status": "COMPLETED",
        "message": f"Reservation {booking_id} confirmed for {record['target_name']} on {tid}.",
        "reservation": record,
    }