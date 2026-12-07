from datetime import time, timedelta

from src.core.database import get_db_connection
from src.core.time_slots import DEMO_DATE, Interval, local_datetime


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
    next_day = DEMO_DATE + timedelta(days=1)
    windows = [
        ("jupiter", DEMO_DATE, time(20), DEMO_DATE, time(23)),
        ("moon", DEMO_DATE, time(23, 30), next_day, time(1, 30)),
        ("orion-nebula", DEMO_DATE, time(19), DEMO_DATE, time(21, 30)),
        ("crab-pulsar", next_day, time(18, 30), next_day, time(19, 30)),
        ("crab-pulsar", next_day, time(20), next_day, time(22)),
    ]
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
        for target, start_day, start, end_day, end in windows:
            interval = Interval(local_datetime(start_day, start), local_datetime(end_day, end))
            db.execute(
                """
                INSERT OR IGNORE INTO visibility_windows (target_id, start_utc, end_utc)
                VALUES (?, ?, ?)
                """,
                (target, *interval.sql_bounds()),
            )
