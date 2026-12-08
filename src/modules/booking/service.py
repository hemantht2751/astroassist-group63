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
    if s.isdigit():
        return f"T{int(s):02d}"
    if s.upper().startswith("TEL-") and s[4:].isdigit():
        return f"T{int(s[4:]):02d}"
    return s.upper()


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
    needle = str(telescope_id).strip().lower()
    if needle.startswith("tel-") and needle[4:].isdigit():
        needle = f"t{int(needle[4:]):02d}"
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
    if not target_name or not str(target_name).strip():
        return ""
    with get_db_connection() as conn:
        _, resolved = _resolve_target_record(conn, str(target_name))
        return resolved or str(target_name).strip()


def _get_target_windows(conn, target_id: str, target_name: str) -> List[Tuple[datetime, datetime]]:
    """Fetch merged (start_ist, end_ist) visibility windows from visibility_windows."""
    id_candidates = {str(target_id).strip(), str(target_name).strip()}
    try:
        obj_rows = conn.execute(
            """
            SELECT id, name FROM astronomical_objects
            WHERE LOWER(id) = LOWER(?) OR LOWER(name) = LOWER(?)
            """,
            (str(target_id).strip(), str(target_name).strip()),
        ).fetchall()
        for r in obj_rows:
            if r["id"]:
                id_candidates.add(str(r["id"]).strip())
            if r["name"]:
                id_candidates.add(str(r["name"]).strip())
    except Exception:
        pass

    id_candidates = {c for c in id_candidates if c}
    if not id_candidates:
        return []

    placeholders = ",".join("?" for _ in id_candidates)
    params = [*id_candidates, *[c.lower() for c in id_candidates]]
    rows = conn.execute(
        f"""
        SELECT start_utc, end_utc
        FROM visibility_windows
        WHERE target_id IN ({placeholders})
           OR LOWER(target_id) IN ({placeholders})
        ORDER BY start_utc ASC
        """,
        params,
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
    tid, _ = _resolve_target_record(conn, target_name)
    if not tid:
        return ""
    row = conn.execute(
        "SELECT category FROM astronomical_objects WHERE id = ?",
        (str(tid),),
    ).fetchone()
    return str(row["category"]).strip() if row else ""


def _is_scope_operational(conn, scope: Dict[str, Any]) -> bool:
    """Check operational status and maintenance state for a telescope."""
    if not telescope_service.is_operational(scope):
        return False
    avail = str(scope.get("availability_status") or "").strip().lower()
    if avail in {"maintenance", "unavailable", "offline"}:
        return False
    return True


def _telescope_id_variants(conn, telescope_id: str, scope: Optional[Dict[str, Any]] = None) -> List[str]:
    code = _format_telescope_code(telescope_id)
    variants = {str(telescope_id).strip(), code, code.lower()}
    if scope:
        for key in ("id", "code", "telescope_id"):
            if scope.get(key) is not None:
                variants.add(str(scope[key]).strip())
                variants.add(_format_telescope_code(scope[key]))
    if code.startswith("T") and code[1:].isdigit():
        variants.add(str(int(code[1:])))
    try:
        resolved = scope or _resolve_telescope(conn, telescope_id)
        if resolved:
            for key in ("id", "code"):
                if resolved.get(key) is not None:
                    variants.add(str(resolved[key]).strip())
                    variants.add(_format_telescope_code(resolved[key]))
    except Exception:
        pass
    return [v for v in variants if v]


def _has_maintenance_conflict(
    conn,
    telescope_id: str,
    start_dt: Optional[datetime] = None,
    end_dt: Optional[datetime] = None,
    at_time: Optional[datetime] = None,
    scope: Optional[Dict[str, Any]] = None,
) -> bool:
    """Return True if telescope_id has an active/overlapping maintenance window."""
    variants = _telescope_id_variants(conn, telescope_id, scope=scope)
    if not variants:
        return False
    try:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(maintenance_windows)").fetchall()]
    except Exception:
        return False
    if not cols:
        return False

    id_col = "telescope_id" if "telescope_id" in cols else ("code" if "code" in cols else None)
    if not id_col:
        return False

    start_col = "start_time" if "start_time" in cols else ("start_utc" if "start_utc" in cols else None)
    end_col = "end_time" if "end_time" in cols else ("end_utc" if "end_utc" in cols else None)
    status_col = "status" if "status" in cols else None

    select_fields = [id_col]
    if start_col:
        select_fields.append(start_col)
    if end_col:
        select_fields.append(end_col)
    if status_col:
        select_fields.append(status_col)

    placeholders = ",".join("?" for _ in variants)
    rows = conn.execute(
        f"""
        SELECT {", ".join(select_fields)}
        FROM maintenance_windows
        WHERE CAST({id_col} AS TEXT) IN ({placeholders})
           OR UPPER(CAST({id_col} AS TEXT)) IN ({placeholders})
        """,
        [*variants, *[v.upper() for v in variants]],
    ).fetchall()

    for r in rows:
        row_dict = dict(r)
        st_str = str(row_dict.get(status_col) or "").strip().lower() if status_col else ""
        if st_str in {"cancelled", "completed", "resolved", "closed"}:
            continue
        raw_s = row_dict.get(start_col) if start_col else None
        raw_e = row_dict.get(end_col) if end_col else None
        ms = _parse_iso(raw_s) or _parse_utc(raw_s)
        me = _parse_iso(raw_e) or _parse_utc(raw_e)
        if ms and me:
            if start_dt and end_dt and ms < end_dt and me > start_dt:
                return True
            if at_time and ms <= at_time < me:
                return True
        elif st_str in {"in_progress", "maintenance", "active", "open"} or not raw_s:
            return True
    return False


def _is_scope_compatible(scope: Dict[str, Any], category: str) -> bool:
    if not category:
        return False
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
    now = _now_ist()
    with get_db_connection() as conn:
        scopes: List[Dict[str, Any]] = []
        for row in telescope_service.catalog(conn):
            scope = dict(row)
            card = _format_telescope_card(scope)
            if not _is_scope_operational(conn, scope):
                continue
            if _has_maintenance_conflict(conn, card["code"], at_time=now, scope=scope):
                continue
            scopes.append(card)
    return scopes


def list_observable_targets_with_windows(telescope_id: Optional[str] = None) -> List[Dict[str, Any]]:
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


get_visible_target_windows = list_observable_targets_with_windows


def list_compatible_telescopes(target_name: str) -> Dict[str, Any]:
    now = _now_ist()
    with get_db_connection() as conn:
        _, resolved_name = _resolve_target_record(conn, target_name)
        display_name = resolved_name or target_name
        category = _target_category(conn, display_name)
        compatible: List[Dict[str, Any]] = []
        for row in telescope_service.catalog(conn):
            scope = dict(row)
            card = _format_telescope_card(scope)
            if not _is_scope_operational(conn, scope):
                continue
            if _has_maintenance_conflict(conn, card["code"], at_time=now, scope=scope):
                continue
            if _is_scope_compatible(scope, category):
                compatible.append(card)
    return {"target_name": display_name, "category": category, "telescopes": compatible}


def find_available_telescopes_for_slot(
    target_name: str,
    start_time: str,
    end_time: str,
    exclude_telescope_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Return operational, compatible telescopes that satisfy visibility windows and
    have no CONFIRMED reservation overlap in [start_time, end_time).
    """
    slot_err = validate_slot_and_visibility(target_name, start_time, end_time)
    if slot_err:
        return {**slot_err, "telescopes": []}

    start_dt = _parse_iso(start_time)
    end_dt = _parse_iso(end_time)
    excluded_code = _format_telescope_code(exclude_telescope_id) if exclude_telescope_id else None

    with get_db_connection() as conn:
        _, resolved_name = _resolve_target_record(conn, target_name)
        display_name = resolved_name or target_name
        category = _target_category(conn, display_name)
        available: List[Dict[str, Any]] = []

        for row in telescope_service.catalog(conn):
            scope = dict(row)
            card = _format_telescope_card(scope)
            if excluded_code and card["code"] == excluded_code:
                continue
            if not _is_scope_operational(conn, scope):
                continue
            if _has_maintenance_conflict(conn, card["code"], start_dt=start_dt, end_dt=end_dt, at_time=start_dt, scope=scope):
                continue
            if not _is_scope_compatible(scope, category):
                continue
            id_vars = _telescope_id_variants(conn, card["code"], scope=scope)
            placeholders = ",".join("?" for _ in id_vars)
            conflict = conn.execute(
                f"""
                SELECT 1 FROM reservations
                WHERE UPPER(CAST(telescope_id AS TEXT)) IN ({placeholders})
                  AND status = 'CONFIRMED'
                  AND start_time < ?
                  AND end_time > ?
                LIMIT 1
                """,
                [*[v.upper() for v in id_vars], end_dt.isoformat(), start_dt.isoformat()],
            ).fetchone()
            if not conflict:
                available.append(card)

    return {
        "status": "COMPLETED",
        "target_name": display_name,
        "category": category,
        "telescopes": available,
    }


def check_telescope_compatibility(telescope_id: str, target_name: str) -> Optional[Dict[str, Any]]:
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
    Validate time range, observatory clock, max duration, and target visibility window
    using M2's check_visibility when available and DB visibility_windows.
    """
    now = _now_ist()
    start_dt, end_dt = _parse_iso(start_time), _parse_iso(end_time)
    if not start_dt or not end_dt:
        return {"status": "REJECTED", "code": "INVALID_TIME_FORMAT", "message": "Use a valid date and time."}
    if start_dt >= end_dt:
        return {"status": "REJECTED", "code": "INVALID_TIME_RANGE", "message": "End time must be after start time."}

    duration_h = (end_dt - start_dt).total_seconds() / 3600.0
    if duration_h <= 0 or duration_h > MAX_SLOT_HOURS:
        return {
            "status": "REJECTED",
            "code": "EXCEEDS_MAX_DURATION",
            "message": f"Booking duration must be greater than 0 and up to {MAX_SLOT_HOURS} hours.",
        }

    if start_dt < now:
        return {
            "status": "REJECTED",
            "code": "PAST_TIME_SLOT",
            "message": (
                f"{_fmt_dt_ist(start_dt)} IST is before current observatory time "
                f"({_fmt_dt_ist(now)} IST). Choose a time from {_fmt_dt_ist(now)} IST onward."
            ),
        }

    with get_db_connection() as conn:
        tid, resolved_name = _resolve_target_record(conn, target_name)
        label = resolved_name or target_name
        windows = _get_target_windows(conn, tid or target_name, label) if (tid or target_name) else []
        allowed_str = ", ".join(_fmt_window_pair(ws, we) for ws, we in windows)

        if not windows:
            return {
                "status": "REJECTED",
                "code": "NO_VISIBILITY_WINDOW",
                "message": f"No visibility window is available for {label} in the demo schedule.",
                "allowed_windows": "",
            }

        fits = any(start_dt >= ws and end_dt <= we for ws, we in windows)
        if not fits:
            return {
                "status": "REJECTED",
                "code": "OUTSIDE_VISIBILITY_WINDOW",
                "message": (
                    f"Available time for {label} is only {allowed_str}. "
                    f"I can book only within this window."
                ),
                "allowed_windows": allowed_str,
            }

        check_vis = getattr(astronomy_service, "check_visibility", None)
        if callable(check_vis) and tid:
            try:
                vis_res = check_vis(tid, start_dt, end_dt, connection=conn)
                if getattr(vis_res, "ok", True) is False:
                    return {
                        "status": "REJECTED",
                        "code": getattr(vis_res, "error_code", None) or "OUTSIDE_VISIBILITY_WINDOW",
                        "message": (
                            f"Available time for {label} is only {allowed_str}. "
                            f"I can book only within this window."
                        ),
                        "allowed_windows": allowed_str,
                    }
            except Exception:
                pass

    return None


def check_slot_conflicts(
    telescope_id: str,
    start_time: str,
    end_time: str,
) -> Dict[str, Any]:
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
        id_vars = _telescope_id_variants(conn, tid)
        placeholders = ",".join("?" for _ in id_vars)
        rows = conn.execute(
            f"""
            SELECT booking_id, target_id, observer_name, start_time, end_time
            FROM reservations
            WHERE UPPER(CAST(telescope_id AS TEXT)) IN ({placeholders})
              AND status = 'CONFIRMED'
              AND start_time < ?
              AND end_time > ?
            ORDER BY start_time ASC
            """,
            [*[v.upper() for v in id_vars], end_dt.isoformat(), start_dt.isoformat()],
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
        id_vars = _telescope_id_variants(conn, tid)
        placeholders = ",".join("?" for _ in id_vars)
        booked = conn.execute(
            f"""
            SELECT start_time, end_time
            FROM reservations
            WHERE UPPER(CAST(telescope_id AS TEXT)) IN ({placeholders})
              AND status = 'CONFIRMED'
              AND start_time < ?
              AND end_time > ?
            ORDER BY start_time ASC
            """,
            [*[v.upper() for v in id_vars], night_end.isoformat(), night_start.isoformat()],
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
    Validate time, target/visibility/telescope operational & compatibility checks,
    and commit atomically inside a SQLite BEGIN IMMEDIATE transaction.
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
        if not _is_scope_operational(conn, scope):
            return {
                "status": "REJECTED",
                "code": "EQUIPMENT_UNAVAILABLE",
                "message": f"Telescope '{_format_telescope_code(telescope_id)}' is currently unavailable or under maintenance.",
            }
        if _has_maintenance_conflict(conn, telescope_id, start_dt=start_dt, end_dt=end_dt, at_time=now, scope=scope):
            return {
                "status": "REJECTED",
                "code": "EQUIPMENT_MAINTENANCE",
                "message": f"Telescope '{_format_telescope_code(telescope_id)}' is under maintenance during the requested window.",
            }

        category = _target_category(conn, resolved_target_name)
        if not _is_scope_compatible(scope, category):
            return check_telescope_compatibility(telescope_id, resolved_target_name) or {
                "status": "REJECTED",
                "code": "INCOMPATIBLE_TELESCOPE",
                "message": f"Telescope '{telescope_id}' is not compatible with {resolved_target_name}.",
            }

        raw_tid = scope.get("code") or scope.get("id") or telescope_id
        tid = _format_telescope_code(raw_tid)
        id_vars = _telescope_id_variants(conn, tid, scope=scope)
        placeholders = ",".join("?" for _ in id_vars)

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
            f"""
            SELECT booking_id, target_id, observer_name, start_time, end_time
            FROM reservations
            WHERE UPPER(CAST(telescope_id AS TEXT)) IN ({placeholders})
              AND status = 'CONFIRMED'
              AND start_time < ?
              AND end_time > ?
            """,
            [*[v.upper() for v in id_vars], end_dt.isoformat(), start_dt.isoformat()],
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