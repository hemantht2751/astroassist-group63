import sqlite3

import pytest


def test_s1_search_select_and_reuse_telescope(chat):
    result = chat("Show operational optical telescopes with a CCD Camera and at least 150 mm aperture")
    assert result["status"] == "COMPLETED"
    assert [item["code"] for item in result["data"]["telescopes"]] == ["T01", "T03", "T05", "T10"]
    assert chat("Show its specifications")["status"] == "NEEDS_INPUT"
    selection = chat("Select T03")
    details = chat("Show me its specifications")
    assert selection["data"] == details["data"]
    assert details["data"]["telescope"]["aperture_mm"] == 200
    assert details["session_id"] == result["session_id"]
    assert details["data"]["simulated"] is True


def test_telescope_equipment_and_timed_maintenance(chat):
    assert chat("Select T03")["status"] == "COMPLETED"
    assert chat("Can it use a Radio Receiver?")["error_code"] == "INCOMPATIBLE_EQUIPMENT"
    maintained = chat("Is Research Telescope X available tonight at 9 PM for one hour?")
    assert maintained["error_code"] == "EQUIPMENT_UNAVAILABLE"
    assert chat("What about at 9:30 PM?")["data"]["eligible"] is True
    assert chat("Can it use a CCD Camera and a laser?")["status"] == "NEEDS_INPUT"


def test_timed_telescope_search_recovers_from_missing_duration(chat):
    question = chat("Which telescopes are available tonight at 9 PM?")
    assert question["status"] == "NEEDS_INPUT"
    results = chat("One hour")["data"]["telescopes"]
    assert results
    assert "T10" not in {item["code"] for item in results}
    assert "T03" in {item["code"] for item in results}
    assert chat("Show reflector telescopes under 300 mm")["data"]["telescopes"][0]["code"] == "T03"


def test_equipment_retains_slot_while_waiting_for_telescope(chat):
    assert chat("Is the telescope available tonight at 9 PM for an hour?")["status"] == "NEEDS_INPUT"
    assert chat("T10")["error_code"] == "EQUIPMENT_UNAVAILABLE"


def test_s2_reject_partial_window_then_offer_alternative_using_context(chat):
    rejected = chat("Can I observe Jupiter tonight at 11 PM for one hour?")
    assert rejected["status"] == "REJECTED"
    assert rejected["success"] is False
    assert rejected["error_code"] == "TARGET_NOT_VISIBLE"
    alternative = chat("When can I see it?")
    assert alternative["status"] == "COMPLETED"
    assert alternative["data"]["target"]["name"] == "Jupiter"
    assert "60 minutes" in alternative["message"]
    assert alternative["data"]["windows"][0]["start"] == "2026-12-11T20:00:00+05:30"
    assert alternative["data"]["suggested_slots"] == [
        {"start": "2026-12-11T20:00:00+05:30", "end": "2026-12-11T21:00:00+05:30"}
    ]


def test_target_lookup_visible_search_and_no_windows(chat):
    assert chat("What is M42?")["data"]["target"]["name"] == "Orion Nebula"
    assert chat("What targets are visible tonight at 9 PM?")["data"]["targets"][0]["id"] == "jupiter"
    assert chat("When can I see Saturn tonight for one hour?")["error_code"] == "TARGET_NOT_VISIBLE"


def test_radio_target_alias_and_compatible_telescopes(chat):
    lookup = chat("What is PSR B0531+21?")
    assert lookup["status"] == "COMPLETED"
    assert lookup["data"]["target"]["id"] == "crab-pulsar"
    result = chat("Which telescopes can observe Crab Pulsar?")
    assert result["status"] == "COMPLETED"
    assert [item["code"] for item in result["data"]["telescopes"]] == ["T02", "T08"]


def test_radio_visibility_starts_on_second_demo_night(chat):
    tonight = chat("Can I see Crab Pulsar tonight at 9 PM for one hour?")
    assert tonight["error_code"] == "TARGET_NOT_VISIBLE"
    tomorrow = chat("Can I see Crab Pulsar tomorrow at 9 PM for one hour?")
    assert tomorrow["status"] == "COMPLETED"
    assert tomorrow["data"]["observation"] == {
        "start": "2026-12-12T21:00:00+05:30",
        "end": "2026-12-12T22:00:00+05:30",
    }


def test_radio_visibility_gap_offers_a_continuous_alternative(chat):
    rejected = chat("Can I see Crab Pulsar tomorrow at 7 PM for 90 minutes?")
    assert rejected["error_code"] == "TARGET_NOT_VISIBLE"
    alternative = chat("When can I see it?")
    assert alternative["status"] == "COMPLETED"
    assert alternative["data"]["target"]["id"] == "crab-pulsar"
    assert alternative["data"]["suggested_slots"] == [
        {"start": "2026-12-12T20:00:00+05:30", "end": "2026-12-12T21:30:00+05:30"}
    ]


def test_cross_midnight_and_explicit_target_changes(chat):
    result = chat("Can I observe Luna tonight at 11:45 PM for an hour?")
    assert result["status"] == "COMPLETED"
    assert result["data"]["observation"]["end"] == "2026-12-12T00:45:00+05:30"
    midnight = chat("Can I see Moon tonight at midnight for an hour?")
    assert midnight["data"]["observation"]["start"] == "2026-12-12T00:00:00+05:30"
    assert chat("Can I see Jupiter tonight at 10:30 PM for an hour?")["error_code"] == "TARGET_NOT_VISIBLE"


def test_invalid_date_recovers_using_existing_time_and_duration(chat):
    invalid = chat("Can I observe Jupiter on 11/12 at 9 PM for one hour?")
    assert invalid["status"] == "NEEDS_INPUT"
    corrected = chat("December 11")
    assert corrected["status"] == "COMPLETED"
    assert corrected["data"]["visible"] is True


def test_invalid_duration_and_time_do_not_reuse_old_values(chat):
    assert chat("Can I see Jupiter tonight at 9 PM for one hour?")["status"] == "COMPLETED"
    assert chat("Try for zero minutes")["status"] == "NEEDS_INPUT"
    assert chat("Try at 10 PM")["status"] == "NEEDS_INPUT"
    assert chat("Try 30 minutes")["status"] == "COMPLETED"
    assert chat("Can I see it at 25:00?")["status"] == "NEEDS_INPUT"
    assert chat("Try 45 minutes")["status"] == "NEEDS_INPUT"
    assert chat("At 10 PM")["status"] == "COMPLETED"


def test_unknown_target_requires_clarification_and_reset_clears_context(chat):
    assert chat("Can I see Jupiter tonight at 9 PM for one hour?")["status"] == "COMPLETED"
    assert chat("Can I see the Andromeda Galaxy tonight at 9 PM for one hour?")["status"] == "NEEDS_INPUT"
    assert chat("Moon and Jupiter")["status"] == "NEEDS_INPUT"
    assert chat("Jupiter")["status"] == "COMPLETED"
    assert chat("Reset")["status"] == "COMPLETED"
    assert chat("When can I see it?")["status"] == "NEEDS_INPUT"


@pytest.mark.parametrize("payload", [[], {"message": " "}, {"message": 3}, {"message": "x" * 1001}])
def test_bad_chat_payloads(client, payload):
    response = client.post("/api/chat", json=payload)
    assert response.status_code == 400
    assert response.get_json()["status"] == "REJECTED"


def test_sessions_are_owner_scoped_and_isolated(app, client, chat):
    known = chat("Can I see Jupiter tonight at 9 PM for an hour?")
    another_client = app.test_client()
    borrowed = another_client.post("/api/chat", json={
        "message": "When can I see it?", "session_id": known["session_id"],
    })
    assert borrowed.status_code == 404
    assert borrowed.get_json()["error_code"] == "SESSION_NOT_FOUND"
    for test_client in (client, another_client):
        new = test_client.post("/api/chat", json={"message": "When can I see it?"}).get_json()
        assert new["status"] == "NEEDS_INPUT"
        assert new["session_id"] != known["session_id"]


def test_unavailable_booking_and_unknown_intent_have_clear_outcomes(chat):
    res = chat("Book a telescope for Jupiter"); assert res["module"] == "booking" and res["status"] == "NEEDS_INPUT"
    assert chat("Hello")["status"] == "NEEDS_INPUT"
    assert chat("Show operational optical telescopes")["status"] == "COMPLETED"


def test_database_failure_returns_retry_response_without_losing_context(client, chat, monkeypatch):
    result = chat("Can I see Jupiter tonight at 9 PM for one hour?")

    def unavailable():
        raise sqlite3.OperationalError("Test database unavailable")

    with monkeypatch.context() as patch:
        patch.setattr("src.core.router.get_db_connection", unavailable)
        response = client.post("/api/chat", json={
            "message": "When can I see it?", "session_id": result["session_id"],
        })
        assert response.status_code == 503
        assert response.get_json()["error_code"] == "DATABASE_UNAVAILABLE"
    assert chat("When can I see it?")["data"]["target"]["id"] == "jupiter"
