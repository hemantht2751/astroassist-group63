"""M3: Unit & Concurrency Tests for Observation Booking."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from src.core.database import get_db_connection
from src.modules.astronomy import service as astronomy_service
from src.modules.booking import (
    check_slot_conflicts,
    create_reservation,
    find_available_slots,
    handle_booking_turn,
)
from src.modules.booking.seed import seed_reservations
from src.modules.telescopes import service as telescope_service

IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture
def booking_env(app):
    """Initialize booking table in temp test DB and fetch a real telescope + target."""
    with app.app_context():
        seed_reservations()
        with get_db_connection() as conn:
            scopes = [dict(r) for r in telescope_service.catalog(conn)]
            op_scope = next(s for s in scopes if telescope_service.is_operational(s))
            telescope_id = str(op_scope.get("id") or op_scope.get("telescope_id"))
            names = astronomy_service.target_names(conn)
            target_name = next(iter(names.keys() if isinstance(names, dict) else names))

    tomorrow = (datetime.now(IST) + timedelta(days=1)).strftime("%Y-%m-%d")
    return {
        "app": app,
        "telescope_id": telescope_id,
        "target_name": target_name,
        "date": tomorrow,
    }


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
                "start_time": f"{d}T22:30:00+05:30",
                "end_time": f"{d}T23:30:00+05:30",
                "observer_name": "Greeshma",
                "dry_run": True,
            },
        )
        assert t2["status"] == "SIMULATED"

        avail = check_slot_conflicts(
            booking_env["telescope_id"],
            f"{d}T22:30:00+05:30",
            f"{d}T23:30:00+05:30",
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
                start_time=f"{d}T19:00:00+05:30",
                end_time=f"{d}T20:00:00+05:30",
                observer_name=observer,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(attempt, "Observer A")
        f2 = pool.submit(attempt, "Observer B")
        results = [f1.result(), f2.result()]

    assert sorted(r["status"] for r in results) == ["COMPLETED", "REJECTED"]
    rejected = next(r for r in results if r["status"] == "REJECTED")
    assert rejected["code"] == "SLOT_CONFLICT"