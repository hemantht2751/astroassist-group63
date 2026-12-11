import io
import json
from collections import deque
from urllib.error import HTTPError

import pytest

from src.app import create_app


def response_with(*parts):
    return {"candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": list(parts)}}]}


def tool_call(name, arguments=None):
    return response_with({
        "functionCall": {"name": name, "args": arguments or {}, "id": "demo-call"},
        "thoughtSignature": "example-signature",
    })


@pytest.fixture
def gemini_chat(tmp_path, monkeypatch, app):
    responses = deque()
    requests = []

    def respond(request, timeout):
        requests.append((request, json.loads(request.data)))
        response = responses.popleft()
        if isinstance(response, Exception):
            raise response
        return io.BytesIO(json.dumps(response).encode())

    monkeypatch.setattr("src.core.llm.urlopen", respond)
    configured = create_app({
        "TESTING": True, "DATABASE": str(tmp_path / "gemini.db"),
        "CLOCK": app.config["CLOCK"], "GEMINI_API_KEY": "test-key",
    })
    return configured.test_client(), responses, requests


def test_gemini_tool_reuses_context_and_grounds_the_reply(gemini_chat):
    client, responses, requests = gemini_chat
    responses.extend((
        tool_call("check_visibility", {
            "target": "PSR B0531+21", "date": "tomorrow", "time": "20:00", "duration_minutes": 90,
        }),
        response_with({"text": "The Crab Pulsar fits from 20:00 to 21:30 IST on 12 Dec in the demo."}),
        tool_call("check_visibility", {"time": "19:00"}),
    ))
    assert client.get("/api/health").json["llm"]["status"] == "untested"
    assert not requests
    result = client.post("/api/chat", json={
        "message": "Could I spend an hour and a half looking at PSR B0531+21 tomorrow evening from eight?",
    }).json
    assert result["orchestration"] == "gemini"
    assert result["status"] == "COMPLETED"
    assert result["data"]["target"]["id"] == "crab-pulsar"
    assert result["data"]["observation"]["end"] == "2026-12-12T21:30:00+05:30"
    assert result["message"].startswith("The Crab Pulsar fits")
    assert requests[0][0].get_header("X-goog-api-key") == "test-key"
    assert requests[0][1]["toolConfig"]["functionCallingConfig"]["mode"] == "ANY"
    follow_up_request = requests[1][1]
    assert follow_up_request["contents"][1]["parts"][0]["thoughtSignature"] == "example-signature"
    tool_result = follow_up_request["contents"][2]["parts"][0]["functionResponse"]
    assert tool_result["id"] == "demo-call"
    assert tool_result["response"]["simulated"] is True
    assert "20:00–21:30" in tool_result["response"]["message"]

    earlier = client.post("/api/chat", json={
        "message": "Could we move that one hour earlier?", "session_id": result["session_id"],
    }).json
    assert earlier["orchestration"] == "gemini"
    assert earlier["error_code"] == "TARGET_NOT_VISIBLE"
    assert earlier["data"]["observation"]["end"] == "2026-12-12T20:30:00+05:30"
    request_context = json.loads(requests[2][1]["contents"][0]["parts"][0]["text"])
    assert request_context["saved_context"]["target"] == "crab-pulsar"
    assert len(request_context["recent_turns"]) == 1
    assert client.get("/api/health").json["llm"]["status"] == "available"
    assert len(requests) == 3


@pytest.mark.parametrize("failed_response", [
    HTTPError("https://example.org", 429, "Quota exhausted", {}, None),
    tool_call("unknown_tool"),
    tool_call("check_visibility", {"time": "21:00+00:00"}),
])
def test_invalid_or_unavailable_gemini_falls_back_to_rules(gemini_chat, failed_response):
    client, responses, _ = gemini_chat
    responses.append(failed_response)
    result = client.post("/api/chat", json={"message": "Can I see Jupiter tonight at 9 PM for one hour?"}).json
    assert result["orchestration"] == "rules"
    assert result["data"]["visible"] is True
    assert client.get("/api/health").json["llm"]["status"] == "unavailable"


def test_gemini_telescope_filters_and_wording_failure_keep_authoritative_result(gemini_chat):
    client, responses, requests = gemini_chat
    responses.extend((
        tool_call("list_telescopes", {
            "telescope_type": "optical", "equipment": ["CCD Camera"],
            "aperture_mm": 150, "aperture_comparison": "at least", "operational_only": True,
        }),
        TimeoutError(),
    ))
    result = client.post("/api/chat", json={
        "message": "Find working optical instruments with CCD imaging and at least a fifteen centimetre aperture.",
    }).json
    assert result["orchestration"] == "gemini"
    assert [item["code"] for item in result["data"]["telescopes"]] == ["T01", "T03", "T05", "T10"]
    assert result["message"].startswith("Demo catalog matches:")
    assert client.get("/api/health").json["llm"]["status"] == "unavailable"
    assert len(requests) == 2


@pytest.mark.parametrize("use_gemini", [True, False])
def test_timed_telescope_search_keeps_context_when_only_time_changes(gemini_chat, use_gemini):
    client, responses, _ = gemini_chat
    responses.extend((
        tool_call("list_telescopes", {
            "telescope_type": "optical", "equipment": ["CCD Camera"], "aperture_mm": 150,
            "aperture_comparison": "at least", "operational_only": True,
            "date": "tonight", "time": "21:00", "duration_minutes": 60,
        }),
        response_with({"text": "Three simulated telescope matches."}),
        tool_call("list_telescopes", {"time": "22:00"}) if use_gemini else TimeoutError(),
    ))
    if use_gemini:
        responses.append(response_with({"text": "Four simulated telescope matches."}))
    initial = client.post("/api/chat", json={
        "message": "Which operational optical telescopes with a CCD Camera and at least 150 mm aperture are available tonight at 9 PM for one hour?",
    }).json
    assert [item["code"] for item in initial["data"]["telescopes"]] == ["T01", "T03", "T05"]

    follow_up = client.post("/api/chat", json={
        "message": "What about at 10 PM?", "session_id": initial["session_id"],
    }).json
    assert follow_up["orchestration"] == ("gemini" if use_gemini else "rules")
    assert follow_up["status"] == "COMPLETED"
    assert [item["code"] for item in follow_up["data"]["telescopes"]] == ["T01", "T03", "T05", "T10"]

    responses.extend((
        tool_call("list_telescopes", {"new_search": True}),
        response_with({"text": "Here is the full simulated telescope catalog."}),
    ))
    fresh = client.post("/api/chat", json={
        "message": "Start over with the full instrument catalog.", "session_id": initial["session_id"],
    }).json
    assert fresh["orchestration"] == "gemini"
    assert len(fresh["data"]["telescopes"]) == 10


def test_gemini_starts_booking_draft(gemini_chat):
    client, responses, requests = gemini_chat
    responses.append(tool_call("book_observation", {"target": "Jupiter", "telescope": "T03", "date": "tonight"}))
    result = client.post("/api/chat", json={"message": "Please reserve T03 for Jupiter tonight"}).json
    assert result["orchestration"] == "gemini"
    assert result["module"] == "booking"
    assert result["status"] == "NEEDS_INPUT"
    assert "What time" in result["message"]
    assert len(requests) == 1


@pytest.mark.parametrize("date_prompt, message", [(None, "12 am"), (None, "12 Dec 12 am"), ("tonight", "12 am")])
def test_gemini_booking_uses_the_users_midnight_time(gemini_chat, date_prompt, message):
    client, responses, _ = gemini_chat
    time_args = {"date": "2026-12-07", "time": "00:00"}
    if message == "12 am":
        time_args["duration_minutes"] = 1
    responses.append(tool_call("book_observation", {"target": "Moon", "telescope": "T03"}))
    if date_prompt:
        responses.append(tool_call("book_observation", {"date": "2026-12-07"}))
    responses.extend((
        tool_call("book_observation", time_args),
        tool_call("book_observation", {"observer_name": "Hemanth/////"}),
    ))
    selection = client.post("/api/chat", json={"message": "Book Moon with T03"}).json
    session_id = selection["session_id"]
    if date_prompt:
        date_reply = client.post("/api/chat", json={"message": date_prompt, "session_id": session_id}).json
        assert "What time" in date_reply["message"]
    time_reply = client.post("/api/chat", json={"message": message, "session_id": session_id}).json
    assert "Enter the observer name" in time_reply["message"]
    preview = client.post("/api/chat", json={"message": "Hemanth/////", "session_id": session_id}).json
    assert preview["status"] == "NEEDS_CONFIRMATION"
    assert preview["data"]["draft"]["start_time"] == "2026-12-12T00:00:00+05:30"
    assert preview["data"]["draft"]["end_time"] == "2026-12-12T01:00:00+05:30"
    assert preview["data"]["draft"]["observer_name"] == "Hemanth"


def test_gemini_moon_booking_recovers_from_noon_without_saving_an_inferred_date(gemini_chat):
    client, responses, _ = gemini_chat
    responses.extend((
        tool_call("list_visible_targets", {"date": "tonight"}),
        response_with({"text": "Visible in the demo data: Jupiter, Moon, Orion Nebula."}),
        tool_call("book_observation", {"target": "Moon", "date": "2026-12-11"}),
        tool_call("book_observation", {"telescope": "T07", "date": "2026-12-11"}),
        tool_call("book_observation", {"time": "12:00", "date": "2026-12-11"}),
        tool_call("book_observation", {"time": "00:00", "date": "2026-12-11"}),
        tool_call("book_observation", {"observer_name": "Demo Observer"}),
    ))
    session_id = None

    def send(message):
        nonlocal session_id
        result = client.post("/api/chat", json={"message": message, "session_id": session_id}).json
        session_id = result["session_id"]
        assert result["orchestration"] == "gemini"
        return result

    visible = send("What targets are visible tonight?")
    assert "moon" in {target["id"] for target in visible["data"]["targets"]}
    assert send("Book Moon")["status"] == "NEEDS_INPUT"
    assert send("Select T07")["status"] == "NEEDS_INPUT"
    assert send("12PM")["error_code"] == "PAST_TIME_SLOT"

    midnight = send("12AM")
    assert midnight["status"] == "NEEDS_INPUT"
    assert "Enter the observer name" in midnight["message"]
    draft = send("Demo Observer")["data"]["draft"]
    assert draft["telescope_id"] == "T07"
    assert draft["start_time"] == "2026-12-12T00:00:00+05:30"
    assert draft["end_time"] == "2026-12-12T01:00:00+05:30"


def test_gemini_booking_uses_the_next_observing_night_for_an_undated_time(gemini_chat):
    client, responses, _ = gemini_chat
    responses.extend((
        tool_call("book_observation", {"target": "Crab Pulsar", "telescope": "T08", "date": "2026-12-11"}),
        tool_call("book_observation", {"time": "18:30", "date": "2026-12-11"}),
        tool_call("book_observation", {"observer_name": "Demo Observer"}),
    ))
    booking = client.post("/api/chat", json={"message": "Book Crab Pulsar on T08"}).json
    assert "12 Dec" in booking["message"]
    session_id = booking["session_id"]
    slot = client.post("/api/chat", json={"message": "6:30 PM", "session_id": session_id}).json
    assert slot["orchestration"] == "gemini"
    assert "Enter the observer name" in slot["message"]
    preview = client.post("/api/chat", json={"message": "Demo Observer", "session_id": session_id}).json
    assert preview["data"]["draft"]["start_time"] == "2026-12-12T18:30:00+05:30"


def test_gemini_booking_checks_the_users_equipment(gemini_chat):
    client, responses, _ = gemini_chat
    responses.append(tool_call("book_observation", {"equipment": ["CCD Camera"]}))
    result = client.post("/api/chat", json={
        "message": "Book Jupiter on T03 at 9 PM with Radio Receiver under Demo Observer",
    }).json
    assert result["orchestration"] == "gemini"
    assert result["error_code"] == "INCOMPATIBLE_EQUIPMENT"
    assert "Radio Receiver" in result["message"]


def test_gemini_booking_conflict_stays_in_booking_context(gemini_chat):
    client, responses, requests = gemini_chat
    responses.extend((
        tool_call("book_observation", {
            "target": "Orion Nebula", "telescope": "T05", "date": "tonight", "time": "20:30",
            "duration_minutes": 60, "observer_name": "Demo Observer",
        }),
        # Even if the model selects the general catalog, the active booking controls the search.
        tool_call("list_telescopes", {"target": "Orion Nebula"}),
        tool_call("get_telescope_specs", {"telescope": "T01"}),
    ))
    conflict = client.post("/api/chat", json={
        "message": "Book Orion Nebula on T05 tonight at 8:30 PM for one hour under Demo Observer",
    }).json
    assert conflict["error_code"] == "SLOT_CONFLICT"
    session = conflict["session_id"]
    choices = client.post("/api/chat", json={
        "message": "Any other telescope available at the same time?", "session_id": session,
    }).json
    assert choices["module"] == "booking"
    assert [item["code"] for item in choices["data"]["telescopes"]] == ["T01", "T03"]
    preview = client.post("/api/chat", json={"message": "Select T01", "session_id": session}).json
    assert preview["status"] == "NEEDS_CONFIRMATION"
    assert preview["data"]["draft"]["end_time"] == "2026-12-11T21:30:00+05:30"
    saved = client.post("/api/chat", json={"message": "Confirm booking", "session_id": session}).json
    assert saved["status"] == "COMPLETED"
    assert saved["data"]["reservation"]["telescope_id"] == "T01"
    assert len(requests) == 3


def test_gemini_prepares_reservation_changes_and_rules_apply_confirmation(gemini_chat):
    client, responses, requests = gemini_chat
    responses.extend((
        tool_call("book_observation"), tool_call("list_reservations"),
        tool_call("review_reschedule"),
        tool_call("find_available_slots", {"telescope": "T01", "duration_minutes": 180, "target": "Orion Nebula"}),
        tool_call("review_reschedule"), tool_call("review_cancellation"),
    ))
    session_id = None

    def send(message):
        nonlocal session_id
        response = client.post("/api/chat", json={"message": message, "session_id": session_id})
        assert response.status_code == 200
        result = response.json
        session_id = result["session_id"]
        return result

    assert send("Book Jupiter on T03 at 8 PM under Demo Observer")["status"] == "NEEDS_CONFIRMATION"
    booking_id = send("Confirm booking")["data"]["reservation"]["booking_id"]
    listed = send("What have I saved?")
    assert listed["orchestration"] == "gemini"
    assert [row["booking_id"] for row in listed["data"]["reservations"]] == [booking_id]

    assert send("Can we shift the observation?")["status"] == "NEEDS_INPUT"
    availability = send("Are there any openings?")
    assert availability["orchestration"] == "gemini"
    assert availability["data"]["telescope_id"] == "T03"
    assert "60-minute slots for Jupiter on T03" in availability["message"]
    preview = send("9 PM - 10 PM")
    assert preview["orchestration"] == "gemini"
    assert preview["data"]["action"] == "reschedule"
    assert preview["data"]["proposed"]["start_time"] == "2026-12-11T21:00:00+05:30"
    moved = send("Confirm reschedule")
    assert moved["orchestration"] == "rules"
    assert moved["data"]["reservation"]["booking_id"] == booking_id

    assert send("I'd like to drop that observation")["data"]["action"] == "cancel"
    assert send("Confirm cancellation")["data"]["reservation"]["status"] == "CANCELLED"
    assert len(requests) == 6


def test_test_mode_ignores_an_inherited_live_key(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "inherited-value")
    client = create_app({"TESTING": True, "DATABASE": str(tmp_path / "offline.db")}).test_client()
    assert client.get("/api/health").json["llm"]["status"] == "disabled"
    assert client.post("/api/chat", json={"message": "What is M42?"}).json["orchestration"] == "rules"
