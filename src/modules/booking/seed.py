"""M3: Booking schema initializer and deterministic synthetic reservations."""

from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from src.core.database import get_db_connection, init_database
from src.core.time_slots import DEMO_DATE

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
IST = ZoneInfo("Asia/Kolkata")

LEGACY_DEMO_ROWS = (
    ("RES-DEMO-001", "TEL-01", "M42", "2026-12-07T20:00:00+05:30", "2026-12-07T22:00:00+05:30"),
    ("RES-DEMO-002", "TEL-02", "M31", "2026-12-07T21:00:00+05:30", "2026-12-07T23:00:00+05:30"),
)


def seed_reservations() -> None:
    init_database(SCHEMA_PATH)
    demo_slots = (
        ("RES-DEMO-001", "T05", "orion-nebula", DEMO_DATE, time(20), time(21)),
        ("RES-DEMO-002", "T02", "crab-pulsar", DEMO_DATE + timedelta(days=1), time(18, 30), time(19, 30)),
    )
    with get_db_connection() as conn:
        # Retire the original starter rows by their complete known identity.
        conn.executemany(
            """
            DELETE FROM reservations
            WHERE booking_id = ? AND telescope_id = ? AND target_id = ?
              AND start_time = ? AND end_time = ? AND status = 'CONFIRMED'
            """,
            LEGACY_DEMO_ROWS,
        )
        for booking_id, telescope, target, day, start, end in demo_slots:
            start_iso = datetime.combine(day, start, IST).isoformat()
            end_iso = datetime.combine(day, end, IST).isoformat()
            # Refresh only the app's known synthetic rows so persistent databases
            # follow DEMO_DATE without moving observer-created reservations.
            conn.execute(
                """
                DELETE FROM reservations
                WHERE booking_id = ? AND telescope_id = ? AND target_id = ?
                  AND notes = 'Synthetic booking for conflict demonstrations'
                """,
                (booking_id, telescope, target),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO reservations
                    (booking_id, telescope_id, target_id, observer_name, start_time, end_time, status, notes, created_at)
                SELECT :id, :telescope, :target, 'Demo Observer', :start, :end, 'CONFIRMED',
                       'Synthetic booking for conflict demonstrations', :created
                WHERE NOT EXISTS (
                    SELECT 1 FROM reservations
                    WHERE telescope_id COLLATE NOCASE IN (:telescope, :legacy_telescope) AND status = 'CONFIRMED'
                      AND julianday(start_time) < julianday(:end) AND julianday(end_time) > julianday(:start)
                )
                """,
                {
                    "id": booking_id, "telescope": telescope, "legacy_telescope": f"TEL-{telescope[1:]}", "target": target,
                    "start": start_iso,
                    "end": end_iso,
                    "created": datetime.combine(DEMO_DATE, time(18), IST).isoformat(),
                },
            )


if __name__ == "__main__":
    from src.app import create_app

    create_app()
    print("Booking schema initialized and demo reservations seeded.")
