from datetime import UTC, datetime

import pytest

from src.app import create_app


@pytest.fixture
def app(tmp_path):
    return create_app({
        "TESTING": True,
        "DATABASE": str(tmp_path / "astroassist.db"),
        "CLOCK": lambda: datetime(2026, 12, 11, 12, 30, tzinfo=UTC),
    })


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def chat(client):
    session_id = None

    def send(message):
        nonlocal session_id
        response = client.post("/api/chat", json={"message": message, "session_id": session_id})
        assert response.status_code == 200
        result = response.get_json()
        session_id = result["session_id"]
        return result

    return send
