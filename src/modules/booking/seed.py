"""M3: Booking schema initializer and deterministic synthetic seeder."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from src.core.database import get_db_connection, init_database

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def seed_reservations() -> None:
    """Create reservations table (if missing) and insert deterministic demo bookings."""
    init_database(SCHEMA_PATH)
    rows = [
        (
            "RES-DEMO-001",
            "TEL-01",
            "M42",
            "Dr. Sharma",
            "2026-12-07T20:00:00+05:30",
            "2026-12-07T22:00:00+05:30",
            "CONFIRMED",
            "Spectroscopy run on Orion Nebula",
            "2026-12-07T10:00:00+05:30",
        ),
        (
            "RES-DEMO-002",
            "TEL-02",
            "M31",
            "A. Verma",
            "2026-12-07T21:00:00+05:30",
            "2026-12-07T23:00:00+05:30",
            "CONFIRMED",
            "Wide-field imaging of Andromeda",
            "2026-12-07T11:30:00+05:30",
        ),
    ]
    with get_db_connection() as conn:
        conn.executemany(
            """
            INSERT OR IGNORE INTO reservations
            (booking_id, telescope_id, target_id, observer_name,
             start_time, end_time, status, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )


if __name__ == "__main__":
    # Push Flask app context so current_app.config["DATABASE"] is available
    from src.app import create_app

    app = create_app()
    with app.app_context():
        seed_reservations()
    print("Booking schema initialized and demo reservations seeded.")