from datetime import date, time, timedelta

from src.core.database import get_db_connection
from src.core.time_slots import DEMO_DATE, Interval, local_datetime

LEGACY_DEMO_DATES = (date(2026, 12, 5),)


def _visibility_windows(demo_date):
    next_day = demo_date + timedelta(days=1)
    return [
        ("jupiter", demo_date, time(20), demo_date, time(23)),
        ("moon", demo_date, time(23, 30), next_day, time(1, 30)),
        ("orion-nebula", demo_date, time(19), demo_date, time(21, 30)),
        ("crab-pulsar", next_day, time(18, 30), next_day, time(19, 30)),
        ("crab-pulsar", next_day, time(20), next_day, time(22)),
    ]


def seed_astronomy():
    objects = [
        ("jupiter", "Jupiter", "Planets", "The largest planet in the Solar System."),
        ("moon", "Moon", "Moon", "Earth's natural satellite."),
        ("orion-nebula", "Orion Nebula", "Nebulae", "A star-forming nebula in Orion."),
        ("saturn", "Saturn", "Planets", "A gas giant known for its prominent rings."),
        ("crab-pulsar", "Crab Pulsar", "Pulsars", "A pulsar in the Crab Nebula used in the radio demo."),
    ]
    aliases = [
        ("Luna", "moon"),
        ("M42", "orion-nebula"),
        ("Messier 42", "orion-nebula"),
        ("PSR B0531+21", "crab-pulsar"),
    ]
    windows = _visibility_windows(DEMO_DATE)
    with get_db_connection() as db:
        db.executemany(
            """
            INSERT OR IGNORE INTO astronomical_objects (id, name, category, description)
            VALUES (?, ?, ?, ?)
            """,
            objects,
        )
        db.executemany(
            "INSERT OR IGNORE INTO target_aliases (alias, target_id) VALUES (?, ?)",
            aliases,
        )
        for legacy_date in LEGACY_DEMO_DATES:
            for target, start_day, start, end_day, end in _visibility_windows(legacy_date):
                interval = Interval(local_datetime(start_day, start), local_datetime(end_day, end))
                db.execute(
                    "DELETE FROM visibility_windows WHERE target_id = ? AND start_utc = ? AND end_utc = ?",
                    (target, *interval.sql_bounds()),
                )
        for target, start_day, start, end_day, end in windows:
            interval = Interval(local_datetime(start_day, start), local_datetime(end_day, end))
            db.execute(
                """
                INSERT OR IGNORE INTO visibility_windows (target_id, start_utc, end_utc)
                VALUES (?, ?, ?)
                """,
                (target, *interval.sql_bounds()),
            )
