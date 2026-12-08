"""M3: Seed & Repair Demo Reservations (Aligned with Telescope Codes & Visibility Windows)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from src.core.database import get_db_connection

IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

DEMO_RESERVATIONS = [
    {
        "booking_id": "RES-20261205-0001",
        "telescope_id": "T01",
        "target_id": "jupiter",
        "observer_name": "Demo Observer",
        "start_time": datetime(2026, 12, 5, 21, 30, 0, tzinfo=IST).isoformat(),
        "end_time": datetime(2026, 12, 5, 22, 30, 0, tzinfo=IST).isoformat(),
        "status": "CONFIRMED",
        "notes": "Seeded demo reservation aligned with Jupiter visibility (20:00-23:00 IST).",
        "created_at": datetime(2026, 12, 5, 18, 0, 0, tzinfo=IST).isoformat(),
    },
]


def seed_reservations(conn: Optional[Any] = None) -> None:
    """Insert demo reservations idempotently and normalize legacy TEL-xx rows."""
    if conn is None:
        with get_db_connection() as db_conn:
            seed_reservations(db_conn)
        return

    if SCHEMA_PATH.exists():
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    else:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS reservations (
                booking_id TEXT PRIMARY KEY,
                telescope_id TEXT NOT NULL,
                target_id TEXT NOT NULL,
                observer_name TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'CONFIRMED',
                notes TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )

    # Repair existing rows that used legacy TEL-01 / TEL-02 formatting
    rows = conn.execute("SELECT booking_id, telescope_id FROM reservations").fetchall()
    for row in rows:
        tid = str(row["telescope_id"] or "").strip()
        if tid.upper().startswith("TEL-"):
            suffix = tid.split("-", 1)[1]
            normalized = f"T{int(suffix):02d}" if suffix.isdigit() else tid.upper()
            conn.execute(
                "UPDATE reservations SET telescope_id = ? WHERE booking_id = ?",
                (normalized, row["booking_id"]),
            )

    for item in DEMO_RESERVATIONS:
        conn.execute(
            """
            INSERT OR IGNORE INTO reservations (
                booking_id, telescope_id, target_id, observer_name,
                start_time, end_time, status, notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item["booking_id"],
                item["telescope_id"],
                item["target_id"],
                item["observer_name"],
                item["start_time"],
                item["end_time"],
                item["status"],
                item["notes"],
                item["created_at"],
            ),
        )