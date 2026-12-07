from collections import defaultdict
from contextlib import nullcontext
from datetime import datetime
from sqlite3 import Connection

from src.core.contracts import RuleResult
from src.core.database import get_db_connection
from src.core.entities import extract_entities, normalize_text
from src.core.time_slots import Interval


def target_names(connection):
    rows = connection.execute("""
        SELECT name AS phrase, id FROM astronomical_objects
        UNION ALL
        SELECT alias, target_id FROM target_aliases
    """)
    return {row["phrase"]: row["id"] for row in rows}


def find_targets(connection, message):
    identifiers = target_names(connection)
    phrases = extract_entities(message, {"target": identifiers}).get("target", ())
    return sorted({identifiers[phrase] for phrase in phrases})


def resolve_target(connection, name):
    normalized = normalize_text(name)
    return next((identifier for phrase, identifier in target_names(connection).items()
                 if normalized in {normalize_text(phrase), identifier}), None)


def get_target(connection, target_id):
    row = connection.execute(
        "SELECT * FROM astronomical_objects WHERE id = ?", (target_id,)
    ).fetchone()
    return dict(row) if row else None


def visibility_by_target(connection, search_range, target_id=None):
    start, end = search_range.sql_bounds()
    query = """
        SELECT target_id, start_utc, end_utc FROM visibility_windows
        WHERE start_utc < ? AND end_utc > ?
    """
    params = [end, start]
    if target_id is not None:
        query += " AND target_id = ?"
        params.append(target_id)
    query += " ORDER BY target_id, start_utc, end_utc"

    windows = defaultdict(list)
    for row in connection.execute(query, params):
        start = max(search_range.start, datetime.fromisoformat(row["start_utc"]))
        end = min(search_range.end, datetime.fromisoformat(row["end_utc"]))
        intervals = windows[row["target_id"]]
        if intervals and intervals[-1].end >= start:
            previous = intervals.pop()
            start, end = previous.start, max(previous.end, end)
        intervals.append(Interval(start, end))
    return windows


def find_visibility_windows(
    target_id: str, search_range: Interval, *, connection: Connection | None = None,
) -> list[Interval]:
    with (get_db_connection() if connection is None else nullcontext(connection)) as db:
        return visibility_by_target(db, search_range, target_id).get(target_id, [])


def check_visibility(
    target_id: str, start_utc: datetime, end_utc: datetime, *, connection: Connection | None = None,
) -> RuleResult:
    try:
        interval = Interval(start_utc, end_utc)
    except ValueError:
        return RuleResult(False, "INVALID_SLOT")
    with (get_db_connection() if connection is None else nullcontext(connection)) as db:
        if get_target(db, target_id) is None:
            return RuleResult(False, "TARGET_NOT_FOUND")
        windows = find_visibility_windows(target_id, interval, connection=db)
        if interval in windows:
            return RuleResult(True)
        return RuleResult(False, "TARGET_NOT_VISIBLE")
