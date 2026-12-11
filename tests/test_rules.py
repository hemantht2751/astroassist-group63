from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from src.app import create_app
from src.core.database import get_db_connection
from src.core.time_slots import DEMO_DATE, Interval, local_datetime
from src.modules.astronomy.service import check_visibility, find_visibility_windows
from src.modules.telescopes.service import EquipmentRequirements, check_equipment


def test_visibility_contains_full_half_open_interval(app):
    with app.app_context():
        start = local_datetime(DEMO_DATE, time(20))
        middle = local_datetime(DEMO_DATE, time(22))
        end = local_datetime(DEMO_DATE, time(23))
        later = local_datetime(DEMO_DATE, time(23, 15))
        assert check_visibility("jupiter", start, end).ok
        assert check_visibility("jupiter", middle, later).error_code == "TARGET_NOT_VISIBLE"
        assert check_visibility("jupiter", end, later).error_code == "TARGET_NOT_VISIBLE"
        assert check_visibility("jupiter", end, end).error_code == "INVALID_SLOT"
        assert check_visibility("missing", start, end).error_code == "TARGET_NOT_FOUND"


def test_visibility_windows_merge_adjacency_but_keep_gaps(app):
    def at(hour, minute=0):
        return datetime(2026, 12, 5, hour, minute, tzinfo=UTC)

    with app.app_context(), get_db_connection() as connection:
        for interval in (Interval(at(10), at(11)), Interval(at(11), at(12)), Interval(at(12, 5), at(13))):
            connection.execute(
                "INSERT INTO visibility_windows VALUES (?, ?, ?)", ("saturn", *interval.sql_bounds()),
            )
        windows = find_visibility_windows("saturn", Interval(at(10, 30), at(13)), connection=connection)
        assert windows == [Interval(at(10, 30), at(12)), Interval(at(12, 5), at(13))]
        assert check_visibility("saturn", at(10), at(12), connection=connection).ok
        assert not check_visibility("saturn", at(11), at(13), connection=connection).ok


def test_equipment_rules_reuse_callers_connection_and_allow_adjacent_slots(app):
    with app.app_context(), get_db_connection() as connection:
        requirements = EquipmentRequirements(("ccd camera",), "Planets")
        before = local_datetime(DEMO_DATE, time(20))
        start = local_datetime(DEMO_DATE, time(20, 30))
        end = local_datetime(DEMO_DATE, time(21, 30))
        later = local_datetime(DEMO_DATE, time(22))
        assert check_equipment(10, requirements, before, start, connection=connection).ok
        assert check_equipment(10, requirements, end, later, connection=connection).ok
        assert check_equipment(10, requirements, start, end, connection=connection).error_code == "EQUIPMENT_UNAVAILABLE"
        assert check_equipment(3, EquipmentRequirements(("Radio Receiver",))).error_code == "INCOMPATIBLE_EQUIPMENT"
        assert check_equipment(9, requirements).error_code == "EQUIPMENT_UNAVAILABLE"
        assert check_equipment(999, requirements).error_code == "TELESCOPE_NOT_FOUND"
        assert check_equipment(3, requirements, before).error_code == "INVALID_SLOT"


def test_nonexistent_and_ambiguous_local_times_require_clarification(app):
    app.config["OBSERVATORY_TIMEZONE"] = ZoneInfo("America/New_York")
    with app.app_context():
        with pytest.raises(ValueError, match="ambiguous or unavailable"):
            local_datetime(date(2026, 3, 8), time(2, 30))
        with pytest.raises(ValueError, match="ambiguous or unavailable"):
            local_datetime(date(2026, 11, 1), time(1, 30))


def test_initialization_is_idempotent(app):
    restarted = create_app(dict(app.config))
    with restarted.app_context(), get_db_connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM telescopes").fetchone()[0] == 10
        assert connection.execute("SELECT COUNT(*) FROM maintenance_windows").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM astronomical_objects").fetchone()[0] == 5
        assert connection.execute("SELECT COUNT(*) FROM target_aliases").fetchone()[0] == 4
        assert connection.execute("SELECT COUNT(*) FROM visibility_windows").fetchone()[0] == 5
