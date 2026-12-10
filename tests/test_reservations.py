import sqlite3

import pytest

from src.app import create_app
from src.core.database import get_db_connection
from src.modules.booking.seed import SCHEMA_PATH


def conversation(client):
    session_id = None

    def send(message):
        nonlocal session_id
        response = client.post("/api/chat", json={"message": message, "session_id": session_id})
        assert response.status_code == 200
        result = response.json
        session_id = result["session_id"]
        return result

    return send


def book(send, time="8 PM", telescope="T03"):
    assert send(f"Book Jupiter on {telescope} at {time} under Demo Observer")["status"] == "NEEDS_CONFIRMATION"
    return send("Confirm booking")["data"]["reservation"]


def time_at(clock_time):
    return f"2026-12-05T{clock_time}:00+05:30"


def test_owned_booking_survives_new_chat_and_restart_and_is_private(app, client):
    reservation = book(conversation(client))
    booking_id = reservation["booking_id"]
    cookie = client.get_cookie("session")
    restarted = create_app({
        "TESTING": True, "DATABASE": app.config["DATABASE"], "CLOCK": app.config["CLOCK"],
        "SECRET_KEY": app.secret_key,
    })
    same_browser = restarted.test_client()
    same_browser.set_cookie(cookie.key, cookie.value)
    own_chat = conversation(same_browser)
    listed = own_chat("Show my bookings")["data"]["reservations"]
    assert len(listed) == 1
    assert listed[0]["booking_id"] == booking_id
    assert own_chat("Cancel it")["data"]["reservation"] == listed[0]
    shown = own_chat(f"View reservation {booking_id}")["data"]["reservation"]
    assert shown == listed[0]
    assert "owner_id" not in shown

    other_browser = conversation(restarted.test_client())
    assert other_browser("Show my bookings")["data"]["reservations"] == []
    for command in ("View", "Cancel", "Reschedule"):
        assert other_browser(f"{command} reservation {booking_id}")["error_code"] == "RESERVATION_NOT_FOUND"
    assert other_browser("View reservation RES-DEMO-001")["error_code"] == "RESERVATION_NOT_FOUND"


def test_cancellation_waits_for_confirmation_and_releases_the_slot(app, chat):
    booking_id = book(chat)["booking_id"]
    assert chat("Cancel my booking")["status"] == "NEEDS_CONFIRMATION"
    assert chat("Confirm reschedule")["status"] == "NEEDS_INPUT"
    assert chat("Discard reservation change")["status"] == "COMPLETED"
    assert chat("Confirm cancellation")["status"] == "NEEDS_INPUT"
    assert chat(f"View reservation {booking_id}")["data"]["reservation"]["status"] == "CONFIRMED"

    assert chat(f"Cancel reservation {booking_id}")["status"] == "NEEDS_CONFIRMATION"
    assert chat("Confirm cancellation")["data"]["reservation"]["status"] == "CANCELLED"
    assert chat(f"Cancel reservation {booking_id}")["error_code"] == "RESERVATION_INACTIVE"
    assert chat("Show my bookings")["data"]["reservations"][0]["status"] == "CANCELLED"
    assert book(conversation(app.test_client()))["booking_id"] != booking_id


def test_reschedule_skips_its_own_overlap_keeps_id_and_applies_only_on_confirmation(chat, app):
    booking_id = book(chat)["booking_id"]
    assert chat(f"Reschedule reservation {booking_id}")["status"] == "NEEDS_INPUT"
    preview = chat("8:30 PM")
    assert preview["data"]["reservation"]["start_time"] == time_at("20:00")
    assert preview["data"]["proposed"] == {"start_time": time_at("20:30"), "end_time": time_at("21:30")}
    with app.app_context(), get_db_connection() as db:
        assert db.execute("SELECT start_time FROM reservations WHERE booking_id = ?", (booking_id,)).fetchone()[0] == time_at("20:00")

    moved = chat("Confirm reschedule")["data"]["reservation"]
    assert (moved["booking_id"], moved["status"], moved["start_time"]) == (booking_id, "CONFIRMED", time_at("20:30"))
    assert chat("Confirm reschedule")["status"] == "NEEDS_INPUT"
    retry = conversation(app.test_client())
    assert retry("Book Jupiter on T03 at 9 PM under Other Observer")["error_code"] == "SLOT_CONFLICT"
    assert retry("Book Jupiter on T03 at 8 PM for 30 minutes under Other Observer")["status"] == "NEEDS_CONFIRMATION"


def test_reschedule_accepts_ranges_and_checks_the_full_visibility_window(chat):
    booking = chat("Book Orion Nebula on T01 at 7 PM under Demo Observer")
    assert booking["status"] == "NEEDS_CONFIRMATION"
    booking_id = chat("Confirm booking")["data"]["reservation"]["booking_id"]
    assert "start time or range" in chat(f"Reschedule reservation {booking_id}")["message"]

    unchanged = chat("7 pm - 8 pm")
    assert unchanged["status"] == "NEEDS_INPUT"
    assert "current slot" in unchanged["message"]
    assert chat("9 pm - 10 pm")["error_code"] == "OUTSIDE_VISIBILITY_WINDOW"
    assert chat("Confirm reschedule")["status"] == "NEEDS_INPUT"

    preview = chat("8:00 PM–9:30 PM")
    assert preview["status"] == "NEEDS_CONFIRMATION"
    assert preview["data"]["reservation"]["start_time"] == time_at("19:00")
    assert preview["data"]["proposed"] == {"start_time": time_at("20:00"), "end_time": time_at("21:30")}
    moved = chat("Confirm reschedule")["data"]["reservation"]
    assert (moved["booking_id"], moved["start_time"], moved["end_time"]) == (booking_id, time_at("20:00"), time_at("21:30"))


def test_reschedule_range_can_cross_midnight(chat):
    booking = chat("Book Moon on T03 at 11:30 PM under Demo Observer")
    assert booking["status"] == "NEEDS_CONFIRMATION"
    booking_id = chat("Confirm booking")["data"]["reservation"]["booking_id"]

    preview = chat(f"Reschedule {booking_id} to 2026-12-05 23:45-01:00")
    assert preview["status"] == "NEEDS_CONFIRMATION"
    assert preview["data"]["proposed"] == {
        "start_time": time_at("23:45"), "end_time": "2026-12-06T01:00:00+05:30",
    }


def test_reschedule_availability_uses_saved_telescope_and_keeps_move_active(chat):
    booking_id = book(chat, telescope="T01")["booking_id"]
    assert chat("Book Jupiter")["status"] == "NEEDS_INPUT"
    assert chat("Select T03")["status"] == "NEEDS_INPUT"
    assert chat("Show my bookings")["data"]["reservations"][0]["booking_id"] == booking_id
    assert chat(f"Reschedule reservation {booking_id}")["status"] == "NEEDS_INPUT"

    availability = chat("Show available slots")
    assert availability["status"] == "COMPLETED"
    assert availability["data"]["telescope_id"] == "T01"
    assert availability["data"]["available_slots"] == [{"start_time": time_at("21:00"), "end_time": time_at("23:00")}]
    assert "60-minute slots for Jupiter on T01" in availability["message"]

    preview = chat("9 PM")["data"]["reservation"]
    assert (preview["booking_id"], preview["start_time"]) == (booking_id, time_at("20:00"))
    assert chat("Confirm reschedule")["data"]["reservation"]["start_time"] == time_at("21:00")


def test_reschedule_revalidates_at_confirmation_and_preserves_original_slot(app, chat):
    booking_id = book(chat)["booking_id"]
    assert chat(f"Reschedule {booking_id} to 11 PM")["error_code"] == "OUTSIDE_VISIBILITY_WINDOW"
    assert chat("Confirm reschedule")["status"] == "NEEDS_INPUT"
    assert chat("What about 9 PM?")["status"] == "NEEDS_CONFIRMATION"
    book(conversation(app.test_client()), "9 PM")

    assert chat("Confirm reschedule")["error_code"] == "SLOT_CONFLICT"
    with app.app_context(), get_db_connection() as db:
        slot = db.execute("SELECT start_time, end_time FROM reservations WHERE booking_id = ?", (booking_id,)).fetchone()
        assert tuple(slot) == (time_at("20:00"), time_at("21:00"))
    assert chat("What about 10 PM?")["status"] == "NEEDS_CONFIRMATION"
    assert chat("Confirm reschedule")["data"]["reservation"]["start_time"] == time_at("22:00")


def test_multiple_bookings_require_a_choice_and_stale_preview_cannot_apply(client):
    owner = conversation(client)
    first = book(owner)["booking_id"]
    second = book(owner, telescope="T07")["booking_id"]
    original_chat = conversation(client)
    matches = original_chat("Reschedule my booking to 9 PM")
    assert matches["status"] == "NEEDS_INPUT"
    assert {row["booking_id"] for row in matches["data"]["reservations"]} == {first, second}
    assert original_chat(first)["data"]["proposed"]["start_time"] == time_at("21:00")

    assert owner(f"Cancel {first}")["status"] == "NEEDS_CONFIRMATION"
    assert original_chat("Confirm reschedule")["status"] == "COMPLETED"
    assert owner("Confirm cancellation")["error_code"] == "RESERVATION_CHANGED"
    assert owner(f"View {first}")["data"]["reservation"]["status"] == "CONFIRMED"


@pytest.mark.parametrize("has_owner", [False, True], ids=["m3-schema", "m4-schema"])
def test_legacy_sqlite_schema_is_migrated_without_changing_ownership(tmp_path, has_owner):
    database = tmp_path / "m3.db"
    with sqlite3.connect(database) as db:
        last_field = "equipment" if has_owner else "owner_id"
        legacy_schema = SCHEMA_PATH.read_text().split(f",\n    {last_field}", 1)[0]
        db.executescript(legacy_schema + "\n);")
        db.execute(
            """INSERT INTO reservations (booking_id, telescope_id, target_id, observer_name, start_time,
                                         end_time, status, notes, created_at) VALUES
               ('RES-LEGACY', 'T03', 'jupiter', 'Demo Observer', ?, ?, 'CONFIRMED', '', ?)""",
            (time_at("20:00"), time_at("21:00"), time_at("18:00")),
        )
        if has_owner:
            db.execute("UPDATE reservations SET owner_id = 'demo-owner' WHERE booking_id = 'RES-LEGACY'")
    config = {"TESTING": True, "DATABASE": str(database)}
    create_app(config)
    migrated = create_app(config)
    with migrated.app_context(), get_db_connection() as db:
        row = db.execute("SELECT owner_id, status, equipment FROM reservations WHERE booking_id = 'RES-LEGACY'").fetchone()
        assert tuple(row) == ("demo-owner" if has_owner else None, "CONFIRMED", "[]")

    send = conversation(migrated.test_client())
    assert send("Show my bookings")["data"]["reservations"] == []
    assert send("Book Jupiter on T03 at 8 PM under Demo Observer")["error_code"] == "SLOT_CONFLICT"
