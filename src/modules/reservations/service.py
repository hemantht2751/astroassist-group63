import json
from datetime import datetime

from src.core.database import get_db_connection
from src.modules.booking.service import validate_reservation_slot


OWNED_RESERVATIONS = """
    SELECT r.booking_id, r.telescope_id, r.target_id,
           COALESCE(t.name, r.target_id) AS target_name, r.observer_name,
           r.start_time, r.end_time, r.status, r.equipment
    FROM reservations r
    LEFT JOIN astronomical_objects t ON t.id = r.target_id
    WHERE r.owner_id = ?
"""


def migrate_reservations():
    with get_db_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(reservations)")}
        if "owner_id" not in columns:
            connection.execute("ALTER TABLE reservations ADD COLUMN owner_id TEXT")
        if "equipment" not in columns:
            connection.execute("ALTER TABLE reservations ADD COLUMN equipment TEXT NOT NULL DEFAULT '[]'")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_reservations_owner ON reservations (owner_id)")


def reservation_data(row):
    return {**row, "equipment": json.loads(row["equipment"])}


def list_reservations(connection, owner_id):
    return [
        reservation_data(row) for row in connection.execute(
            OWNED_RESERVATIONS + " ORDER BY julianday(r.start_time), r.booking_id", (owner_id,),
        )
    ]


def get_reservation(connection, owner_id, booking_id):
    row = connection.execute(OWNED_RESERVATIONS + " AND r.booking_id = ?", (owner_id, booking_id)).fetchone()
    return reservation_data(row) if row else None


def change_issue(reservation, now):
    if reservation is None:
        return "RESERVATION_NOT_FOUND", "That reservation was not found in your bookings."
    if reservation["status"] != "CONFIRMED":
        status = reservation["status"].lower()
        return "RESERVATION_INACTIVE", f"Reservation {reservation['booking_id']} is already {status}."
    if datetime.fromisoformat(reservation["start_time"]) <= now:
        return "RESERVATION_STARTED", "This reservation has already started."
    return None


def validate_move(connection, reservation, start_time, end_time):
    return validate_reservation_slot(
        connection, reservation["telescope_id"], reservation["target_id"], start_time, end_time,
        equipment=reservation["equipment"], exclude_booking_id=reservation["booking_id"],
    )


def confirm_change(connection, owner_id, original, proposed, now):
    """Lock before rereading the owned row and checking the proposed change."""
    connection.execute("BEGIN IMMEDIATE")
    booking_id = original["booking_id"]
    current = get_reservation(connection, owner_id, booking_id)
    issue = change_issue(current, now)
    if issue:
        return None, issue
    if current != original:
        return None, ("RESERVATION_CHANGED", "This reservation changed. Open it again before making another change.")

    if proposed is None:
        connection.execute(
            "UPDATE reservations SET status = 'CANCELLED' WHERE booking_id = ? AND owner_id = ?",
            (booking_id, owner_id),
        )
    else:
        slot = validate_move(connection, current, proposed["start_time"], proposed["end_time"])
        if slot.get("status") == "REJECTED":
            return None, (slot["code"], slot["message"])
        connection.execute(
            "UPDATE reservations SET start_time = ?, end_time = ? WHERE booking_id = ? AND owner_id = ?",
            (slot["start_time"], slot["end_time"], booking_id, owner_id),
        )
    return get_reservation(connection, owner_id, booking_id), None
