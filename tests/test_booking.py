"""M3: Unit & Concurrency Tests for Observation Booking."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from src.core.database import get_db_connection
from src.core.time_slots import now_local
from src.modules.booking import (
    check_slot_conflicts,
    create_reservation,
    find_available_slots,
    handle_booking_turn,
)
from src.modules.booking.seed import LEGACY_DEMO_ROWS, seed_reservations


@pytest.fixture
def booking_env(app):
    """Use a compatible telescope and the date of Jupiter's seeded window."""
    with app.app_context():
        day = now_local().date().isoformat()
    return {"app": app, "telescope_id": "T01", "target_name": "Jupiter", "date": day}


def test_available_slot_search_returns_open_windows(booking_env):
    with booking_env["app"].app_context():
        res = find_available_slots(booking_env["telescope_id"], booking_env["date"], duration_hours=2.0)
        assert res["status"] == "COMPLETED"
        assert len(res["available_slots"]) >= 1


def test_conflict_detection_rejects_overlap(booking_env):
    d = booking_env["date"]
    with booking_env["app"].app_context():
        first = create_reservation(
            telescope_id=booking_env["telescope_id"],
            target_name=booking_env["target_name"],
            start_time=f"{d}T20:00:00+05:30",
            end_time=f"{d}T22:00:00+05:30",
            observer_name="Greeshma",
        )
        assert first["status"] == "COMPLETED"

        overlap = create_reservation(
            telescope_id=booking_env["telescope_id"],
            target_name=booking_env["target_name"],
            start_time=f"{d}T21:00:00+05:30",
            end_time=f"{d}T23:00:00+05:30",
            observer_name="Teammate",
        )
        assert overlap["status"] == "REJECTED"
        assert overlap["code"] == "SLOT_CONFLICT"
        assert len(overlap["conflicts"]) >= 1


def test_multi_turn_workflow_retains_prior_slots(booking_env):
    d = booking_env["date"]
    session_slots = {}

    with booking_env["app"].app_context():
        t1 = handle_booking_turn(
            session_slots,
            {"telescope_id": booking_env["telescope_id"], "target_name": booking_env["target_name"]},
        )
        assert t1["status"] == "NEEDS_INPUT"
        assert "telescope_id" not in t1["missing_slots"]
        assert "start_time" in t1["missing_slots"]

        t2 = handle_booking_turn(
            session_slots,
            {
                "start_time": f"{d}T22:00:00+05:30",
                "end_time": f"{d}T23:00:00+05:30",
                "observer_name": "Greeshma",
                "dry_run": True,
            },
        )
        assert t2["status"] == "SIMULATED"

        avail = check_slot_conflicts(
            booking_env["telescope_id"],
            f"{d}T22:00:00+05:30",
            f"{d}T23:00:00+05:30",
        )
        assert avail["available"] is True


def test_concurrent_bookings_allow_only_one_winner(booking_env):
    d = booking_env["date"]
    app = booking_env["app"]

    def attempt(observer: str):
        with app.app_context():
            return create_reservation(
                telescope_id=booking_env["telescope_id"],
                target_name=booking_env["target_name"],
                start_time=f"{d}T20:00:00+05:30",
                end_time=f"{d}T21:00:00+05:30",
                observer_name=observer,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(attempt, "Observer A")
        f2 = pool.submit(attempt, "Observer B")
        results = [f1.result(), f2.result()]

    assert sorted(r["status"] for r in results) == ["COMPLETED", "REJECTED"]
    rejected = next(r for r in results if r["status"] == "REJECTED")
    assert rejected["code"] == "SLOT_CONFLICT"


def confirmed_bookings(app):
    with app.app_context(), get_db_connection() as db:
        return db.execute("SELECT COUNT(*) FROM reservations WHERE status = 'CONFIRMED'").fetchone()[0]


def test_catalog_booking_button_opens_targets_for_selected_telescope(chat, app):
    original_count = confirmed_bookings(app)
    assert chat("Show operational optical telescopes")["status"] == "COMPLETED"
    selection = chat("Book with T03")
    assert selection["status"] == "NEEDS_INPUT"
    assert "Targets observable with T03" in selection["message"]
    assert [target["id"] for target in selection["data"]["targets"]] == ["jupiter", "moon", "orion-nebula"]
    assert "What time" in chat("Book Moon")["message"]
    assert confirmed_bookings(app) == original_count


@pytest.mark.parametrize("clock", ["12 am", "12 Dec 12 am", "12 Dec 12AM-1:00 AM"])
def test_moon_booking_accepts_midnight_with_or_without_a_date(chat, clock):
    assert chat("Book with T03")["status"] == "NEEDS_INPUT"
    assert chat("Book Moon")["status"] == "NEEDS_INPUT"
    time_reply = chat(clock)
    assert time_reply["status"] == "NEEDS_INPUT"
    assert "Enter the observer name" in time_reply["message"]
    preview = chat("Hemanth/////")
    assert preview["status"] == "NEEDS_CONFIRMATION"
    draft = preview["data"]["draft"]
    assert draft["observer_name"] == "Hemanth"
    assert draft["start_time"] == "2026-12-12T00:00:00+05:30"
    assert draft["end_time"] == "2026-12-12T01:00:00+05:30"


def test_booking_remembers_tonight_across_midnight_and_duration_edits(chat):
    assert chat("Book Moon on T03")["status"] == "NEEDS_INPUT"
    assert chat("11 Dec")["status"] == "NEEDS_INPUT"
    assert chat("12 AM")["error_code"] == "PAST_TIME_SLOT"
    assert chat("Tonight")["status"] == "NEEDS_INPUT"
    assert "Enter the observer name" in chat("12 AM")["message"]
    assert "Enter the observer name" in chat("For 30 minutes")["message"]

    draft = chat("Demo Observer")["data"]["draft"]
    assert draft["start_time"] == "2026-12-12T00:00:00+05:30"
    assert draft["end_time"] == "2026-12-12T00:30:00+05:30"


def test_booking_time_defaults_to_the_targets_next_observing_night(chat):
    assert chat("Book with T08")["status"] == "NEEDS_INPUT"
    prompt = chat("Book Crab Pulsar")
    assert "12 Dec" in prompt["message"]

    assert chat("7pm")["error_code"] == "OUTSIDE_VISIBILITY_WINDOW"
    assert chat("6pm")["error_code"] == "OUTSIDE_VISIBILITY_WINDOW"
    assert "Enter the observer name" in chat("6:30 pm")["message"]

    draft = chat("Demo Observer")["data"]["draft"]
    assert draft["telescope_id"] == "T08"
    assert draft["start_time"] == "2026-12-12T18:30:00+05:30"
    assert draft["end_time"] == "2026-12-12T19:30:00+05:30"


def test_booking_does_not_change_an_explicit_date_to_the_next_observing_night(chat):
    assert chat("Book Crab Pulsar on T08")["status"] == "NEEDS_INPUT"
    assert chat("11 Dec")["status"] == "NEEDS_INPUT"
    assert chat("6:30 PM")["error_code"] == "OUTSIDE_VISIBILITY_WINDOW"
    assert "Enter the observer name" in chat("12 Dec at 6:30 PM")["message"]


def test_booking_rejects_incompatible_equipment_and_keeps_corrected_requirements(chat, app):
    original_count = confirmed_bookings(app)
    rejected = chat("Book Jupiter on T03 at 9 PM with Radio Receiver")
    assert rejected["error_code"] == "INCOMPATIBLE_EQUIPMENT"
    assert chat("Confirm booking")["status"] == "NEEDS_INPUT"
    assert confirmed_bookings(app) == original_count

    options = chat("Use CCD Camera and Barlow Lens instead")
    assert {item["code"] for item in options["data"]["telescopes"]} == {"T03", "T07"}
    assert "Enter the observer name" in chat("Select T03")["message"]
    assert chat("Demo Observer")["data"]["draft"]["equipment"] == ["Barlow Lens", "CCD Camera"]

    with app.app_context(), get_db_connection() as db:
        db.execute("UPDATE telescopes SET supported_equipment = 'CCD Camera' WHERE id = 3")
    assert chat("Confirm booking")["error_code"] == "INCOMPATIBLE_EQUIPMENT"
    assert confirmed_bookings(app) == original_count


def test_booking_clarifies_unrecognized_equipment_before_confirmation(chat):
    result = chat("Book Jupiter on T03 at 9 PM with Quantum Camera under Demo Observer")
    assert result["status"] == "NEEDS_INPUT"
    assert "Which equipment" in result["message"]
    assert chat("Confirm booking")["status"] == "NEEDS_INPUT"
    corrected = chat("Use CCD Camera instead")
    assert corrected["status"] == "NEEDS_CONFIRMATION"
    assert corrected["data"]["draft"]["equipment"] == ["CCD Camera"]


def test_booking_filters_alternatives_and_persists_equipment_for_reschedule(chat, app):
    conflict = chat("Book Orion Nebula on T05 at 8 PM for 30 minutes under Demo Observer with Autoguider")
    assert conflict["error_code"] == "SLOT_CONFLICT"
    alternatives = chat("Any other telescope available at the same time?")
    assert [scope["code"] for scope in alternatives["data"]["telescopes"]] == ["T10"]
    draft = chat("Select T10")["data"]["draft"]
    assert draft["equipment"] == ["Autoguider"]
    assert draft["observer_name"] == "Demo Observer"
    saved = chat("Confirm booking")["data"]["reservation"]
    assert chat("Show my bookings")["data"]["reservations"][0]["equipment"] == ["Autoguider"]

    with app.app_context(), get_db_connection() as db:
        db.execute("UPDATE telescopes SET supported_equipment = 'CCD Camera' WHERE id = 10")
    assert chat(f"Reschedule {saved['booking_id']} to 7 PM")["error_code"] == "INCOMPATIBLE_EQUIPMENT"
    assert chat(f"View reservation {saved['booking_id']}")["data"]["reservation"]["start_time"] == saved["start_time"]


def test_conflict_recovery_keeps_draft_and_saves_only_after_confirmation(chat, app):
    original_count = confirmed_bookings(app)
    assert chat("Book Orion Nebula")["status"] == "NEEDS_INPUT"
    assert chat("Select T05")["status"] == "NEEDS_INPUT"
    assert chat("8:30 PM")["status"] == "NEEDS_INPUT"
    conflict = chat("Demo Observer")
    assert conflict["error_code"] == "SLOT_CONFLICT"

    alternatives = chat("Any other telescope available at the same time?")
    assert [item["code"] for item in alternatives["data"]["telescopes"]] == ["T01", "T03"]
    preview = chat("Select T01")
    assert preview["status"] == "NEEDS_CONFIRMATION"
    draft = preview["data"]["draft"]
    assert draft["target_id"] == "orion-nebula"
    assert draft["observer_name"] == "Demo Observer"
    assert draft["start_time"] == "2026-12-11T20:30:00+05:30"
    assert draft["end_time"] == "2026-12-11T21:30:00+05:30"
    assert confirmed_bookings(app) == original_count

    saved = chat("Confirm booking")
    assert saved["status"] == "COMPLETED"
    assert saved["data"]["reservation"]["telescope_id"] == "T01"
    assert confirmed_bookings(app) == original_count + 1
    assert chat("Confirm booking")["status"] == "NEEDS_INPUT"
    assert confirmed_bookings(app) == original_count + 1


@pytest.mark.parametrize(("invalid", "correction"), [
    ("on 11/12 at 9 PM for one hour", "2026-12-11"),
    ("on 2026-13-40 at 9 PM for one hour", "2026-12-11"),
    ("tonight from 9 PM to 25:00", "9 PM"),
    ("tonight at 9 PM for zero minutes", "one hour"),
])
def test_booking_clarifies_invalid_input_and_retains_other_details(chat, app, invalid, correction):
    original_count = confirmed_bookings(app)
    rejected = chat(f"Book Jupiter on T03 {invalid} under Demo Observer")
    assert rejected["status"] == "NEEDS_INPUT"
    assert chat("Confirm booking")["status"] == "NEEDS_INPUT"
    reviewed = chat(correction)
    assert reviewed["status"] == "NEEDS_CONFIRMATION"
    draft = reviewed["data"]["draft"]
    assert (draft["telescope_id"], draft["target_id"], draft["observer_name"]) == ("T03", "jupiter", "Demo Observer")
    assert draft["start_time"] == "2026-12-11T21:00:00+05:30"
    assert draft["end_time"] == "2026-12-11T22:00:00+05:30"
    assert confirmed_bookings(app) == original_count


def test_iso_booking_rechecks_conflicts_at_confirmation(chat, app):
    preview = chat("Book Jupiter on T03 on 2026-12-11 at 9 PM for one hour under Demo Observer")
    assert preview["status"] == "NEEDS_CONFIRMATION"
    with app.app_context():
        rival = create_reservation(
            "T03", "Jupiter", "2026-12-11T21:00:00+05:30", "2026-12-11T22:00:00+05:30", "Other Observer",
        )
    assert rival["status"] == "COMPLETED"
    original_count = confirmed_bookings(app)
    assert chat("Confirm booking")["error_code"] == "SLOT_CONFLICT"
    assert confirmed_bookings(app) == original_count


@pytest.mark.parametrize(("telescope", "target", "code"), [
    ("T10", "Jupiter", "EQUIPMENT_UNAVAILABLE"),
    ("T03", "Saturn", "OUTSIDE_VISIBILITY_WINDOW"),
])
def test_booking_creation_enforces_shared_equipment_and_visibility_rules(app, telescope, target, code):
    original_count = confirmed_bookings(app)
    with app.app_context():
        result = create_reservation(
            telescope, target, "2026-12-11T21:00:00+05:30", "2026-12-11T22:00:00+05:30", "Demo Observer",
        )
    assert result["code"] == code
    assert confirmed_bookings(app) == original_count


def test_target_slot_search_excludes_maintenance_and_reservations(app):
    with app.app_context():
        scope = find_available_slots("T10", "2026-12-11", 1.0, target_name="Jupiter")
        assert scope["available_slots"] == [
            {"start_time": "2026-12-11T21:30:00+05:30", "end_time": "2026-12-11T23:00:00+05:30"},
        ]
        scope = find_available_slots("T05", "2026-12-11", 1.0, target_name="Orion Nebula")
        assert scope["available_slots"] == [
            {"start_time": "2026-12-11T19:00:00+05:30", "end_time": "2026-12-11T20:00:00+05:30"},
        ]
        assert find_available_slots("T06", "2026-12-11")["code"] == "EQUIPMENT_UNAVAILABLE"


def test_seed_replaces_legacy_demo_rows_without_duplicating_existing_booking(app):
    with app.app_context():
        with get_db_connection() as db:
            db.execute("DELETE FROM reservations WHERE booking_id LIKE 'RES-DEMO-%'")
            db.executemany(
                """
                INSERT INTO reservations (booking_id, telescope_id, target_id, start_time, end_time, observer_name, created_at)
                VALUES (?, ?, ?, ?, ?, 'Legacy Demo Observer', '2026-12-07T10:00:00+05:30')
                """,
                LEGACY_DEMO_ROWS,
            )
        existing = create_reservation(
            "T05", "Orion Nebula", "2026-12-11T20:00:00+05:30", "2026-12-11T21:00:00+05:30", "Demo Observer",
        )["reservation"]
        seed_reservations()
        seed_reservations()
        with get_db_connection() as db:
            rows = db.execute("SELECT booking_id, telescope_id, target_id FROM reservations ORDER BY telescope_id").fetchall()
    assert [tuple(row) for row in rows] == [
        ("RES-DEMO-002", "T02", "crab-pulsar"),
        (existing["booking_id"], "T05", "orion-nebula"),
    ]


def test_discarding_a_draft_leaves_no_reservation(chat, app):
    original_count = confirmed_bookings(app)
    result = chat("Book Jupiter on T03 tonight at 9 PM for one hour under Demo Observer")
    assert result["status"] == "NEEDS_CONFIRMATION"
    assert chat("Discard draft")["status"] == "COMPLETED"
    assert chat("Confirm booking")["status"] == "NEEDS_INPUT"
    assert confirmed_bookings(app) == original_count


def test_saved_booking_actions_do_not_start_a_new_draft(chat, app):
    original_count = confirmed_bookings(app)
    assert chat("Show my bookings")["data"]["reservations"] == []
    assert chat("Cancel my booking")["error_code"] == "RESERVATION_NOT_FOUND"
    assert chat("Reschedule reservation RES-DEMO-001")["error_code"] == "RESERVATION_NOT_FOUND"
    assert chat("Confirm booking")["status"] == "NEEDS_INPUT"
    assert chat("Select T03")["data"]["telescope"]["code"] == "T03"
    assert confirmed_bookings(app) == original_count
