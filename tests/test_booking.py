import io
import json
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from src.app import create_app
from src.modules.booking import service as booking_service


def _confirm_if_needed(client, response, session_id):
    if response.get("status") == "NEEDS_CONFIRMATION":
        return client.post(
            "/api/chat",
            json={"message": "Confirm booking", "session_id": session_id},
        ).get_json()
    return response


def _gemini_response(*parts):
    return {"candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": list(parts)}}]}


def _gemini_tool_call(name, arguments=None):
    return _gemini_response({
        "functionCall": {"name": name, "args": arguments or {}, "id": "demo-call"},
        "thoughtSignature": "example-signature",
    })


def _client_with_gemini_responses(tmp_path, monkeypatch, payload_list):
    responses = deque(payload_list)

    def respond(request, timeout):
        response = responses.popleft()
        if isinstance(response, Exception):
            raise response
        return io.BytesIO(json.dumps(response).encode())

    monkeypatch.setattr("src.core.llm.urlopen", respond)
    configured = create_app({
        "TESTING": True,
        "DATABASE": str(tmp_path / "booking_llm.db"),
        "GEMINI_API_KEY": "test-key",
    })
    return configured.test_client()


def test_overlap_detection_on_demo_date(client):
    first_raw = client.post(
        "/api/chat",
        json={
            "message": "Book Jupiter on T03 from 2026-12-05 20:00 to 2026-12-05 21:30 under Greeshma",
        },
    ).get_json()
    sid = first_raw["session_id"]
    first = _confirm_if_needed(client, first_raw, sid)
    assert first["status"] == "COMPLETED", first
    assert first["module"] == "booking"

    overlap_raw = client.post(
        "/api/chat",
        json={
            "message": "Book Jupiter on T03 from 2026-12-05 21:00 to 2026-12-05 22:30 under Greeshma",
            "session_id": sid,
        },
    ).get_json()
    overlap = _confirm_if_needed(client, overlap_raw, sid)
    assert overlap["status"] == "REJECTED"
    assert overlap["error_code"] == "SLOT_CONFLICT"

    non_overlap_raw = client.post(
        "/api/chat",
        json={
            "message": "Book Jupiter on T03 from 2026-12-05 22:00 to 2026-12-05 23:00 under Greeshma",
            "session_id": sid,
        },
    ).get_json()
    non_overlap = _confirm_if_needed(client, non_overlap_raw, sid)
    assert non_overlap["status"] == "COMPLETED"


def test_multiturn_dry_run_within_visibility_window(app, client):
    turn1 = client.post(
        "/api/chat",
        json={
            "message": "Simulate booking Jupiter on T03 from 2026-12-05 22:00 to 2026-12-05 23:00",
        },
    ).get_json()
    sid = turn1["session_id"]
    assert turn1["status"] in ("NEEDS_INPUT", "SIMULATED"), turn1

    if turn1["status"] == "NEEDS_INPUT":
        turn2 = client.post(
            "/api/chat",
            json={"message": "Greeshma", "session_id": sid},
        ).get_json()
    else:
        turn2 = turn1

    assert turn2["status"] == "SIMULATED"

    with app.app_context():
        conflicts = booking_service.check_slot_conflicts(
            "T03",
            "2026-12-05T22:00:00+05:30",
            "2026-12-05T23:00:00+05:30",
        )
    assert conflicts["available"] is True
    assert conflicts["conflicts"] == []


def test_concurrent_booking_on_valid_window(app):
    def attempt(observer):
        c = app.test_client()
        res = c.post(
            "/api/chat",
            json={
                "message": f"Book Jupiter on T03 from 2026-12-05 20:00 to 2026-12-05 21:00 under {observer}",
            },
        ).get_json()
        sid = res.get("session_id")
        if res.get("status") == "NEEDS_CONFIRMATION" and sid:
            res = c.post(
                "/api/chat",
                json={"message": "Confirm booking", "session_id": sid},
            ).get_json()
        return res

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ["Observer One", "Observer Two"]))

    statuses = [r.get("status") for r in results]
    codes = [r.get("error_code") for r in results]
    assert len(results) == 2
    assert statuses.count("COMPLETED") == 1, results
    assert "SLOT_CONFLICT" in codes


def test_booking_draft_keeps_state_on_conflict_and_suggests_alternatives(client):
    b1_raw = client.post(
        "/api/chat",
        json={
            "message": "Book Jupiter on T03 from 2026-12-05 20:00 to 2026-12-05 21:00 under Observer A",
        },
    ).get_json()
    b1 = _confirm_if_needed(client, b1_raw, b1_raw["session_id"])
    assert b1["status"] == "COMPLETED", b1

    b2_raw = client.post(
        "/api/chat",
        json={
            "message": "Book Jupiter on T03 from 2026-12-05 20:00 to 2026-12-05 21:00 under Observer B",
        },
    ).get_json()
    sid = b2_raw["session_id"]
    b2 = _confirm_if_needed(client, b2_raw, sid)
    assert b2["status"] == "REJECTED"
    assert b2["error_code"] == "SLOT_CONFLICT"

    alt = client.post(
        "/api/chat",
        json={
            "message": "Is any other telescope available at the same time?",
            "session_id": sid,
        },
    ).get_json()
    assert alt["module"] == "booking"
    alt_codes = [t.get("code") for t in (alt.get("data") or {}).get("telescopes", [])]
    assert "T03" not in alt_codes
    assert len(alt_codes) > 0


def test_rejects_target_without_visibility_window_and_maintenance_scope(client):
    no_window_raw = client.post(
        "/api/chat",
        json={
            "message": "Book Saturn on T03 from 2026-12-05 20:00 to 2026-12-05 21:00 under Greeshma",
        },
    ).get_json()
    no_window = _confirm_if_needed(client, no_window_raw, no_window_raw["session_id"])
    assert no_window["status"] == "REJECTED", no_window

    maintenance_raw = client.post(
        "/api/chat",
        json={
            "message": "Book Jupiter on T10 from 2026-12-05 20:00 to 2026-12-05 21:00 under Greeshma",
        },
    ).get_json()
    maintenance = _confirm_if_needed(client, maintenance_raw, maintenance_raw["session_id"])
    assert maintenance["status"] == "REJECTED", maintenance


def test_llm_book_observation_asks_for_missing_slots(tmp_path, monkeypatch):
    client = _client_with_gemini_responses(
        tmp_path,
        monkeypatch,
        [_gemini_tool_call("book_observation", {"target": "Jupiter"})],
    )
    res = client.post("/api/chat", json={"message": "Book Jupiter"}).get_json()
    assert res["status"] == "NEEDS_INPUT"
    assert res["module"] == "booking"
    assert res.get("error_code") != "FEATURE_UNAVAILABLE"


def test_llm_book_observation_full_turn_and_confirmation(tmp_path, monkeypatch):
    client = _client_with_gemini_responses(
        tmp_path,
        monkeypatch,
        [
            _gemini_tool_call("book_observation", {
                "target": "Jupiter",
                "telescope": "T03",
                "date": "2026-12-05",
                "time": "20:00",
                "duration_minutes": 60,
                "observer_name": "Greeshma",
            }),
            _gemini_response({"text": "Please confirm your Jupiter booking on T03."}),
            _gemini_tool_call("book_observation", {"observer_name": "Greeshma"}),
            _gemini_response({"text": "Booking confirmed for Jupiter on T03."}),
        ],
    )
    r1 = client.post(
        "/api/chat",
        json={"message": "Book Jupiter on T03 tonight 8 PM for 1 hour under Greeshma"},
    ).get_json()
    sid = r1["session_id"]
    assert r1["status"] in ("NEEDS_CONFIRMATION", "COMPLETED"), r1
    assert r1.get("error_code") != "FEATURE_UNAVAILABLE"

    if r1["status"] == "NEEDS_CONFIRMATION":
        r2 = client.post(
            "/api/chat",
            json={"message": "Confirm booking", "session_id": sid},
        ).get_json()
        assert r2["status"] == "COMPLETED"


def test_llm_m4_reservation_action_remains_unavailable(tmp_path, monkeypatch):
    client = _client_with_gemini_responses(
        tmp_path,
        monkeypatch,
        [_gemini_tool_call("booking_unavailable")],
    )
    res = client.post(
        "/api/chat",
        json={"message": "Cancel my reservation RES-20261205-0001"},
    ).get_json()
    assert res["status"] == "REJECTED"
    assert res["error_code"] == "FEATURE_UNAVAILABLE"