import sqlite3

from src.app import create_app


def test_homepage_loads(tmp_path):
    app = create_app({
        "TESTING": True,
        "DATABASE": str(tmp_path / "test_astroassist.db")
    })

    client = app.test_client()

    response = client.get("/")

    assert response.status_code == 200
    assert b"AstroAssist" in response.data


def test_health_check(tmp_path):
    app = create_app({
        "TESTING": True,
        "DATABASE": str(tmp_path / "test_astroassist.db")
    })

    client = app.test_client()

    response = client.get("/api/health")

    assert response.status_code == 200

    data = response.get_json()

    assert data["success"] is True
    assert data["message"] == "AstroAssist API is running"


def test_telescope_seed_data(tmp_path):
    database_path = tmp_path / "test_astroassist.db"

    app = create_app({
        "TESTING": True,
        "DATABASE": str(database_path)
    })

    with app.app_context():
        connection = sqlite3.connect(database_path)

        result = connection.execute(
            "SELECT COUNT(*) FROM telescopes"
        ).fetchone()

        connection.close()

    assert result[0] == 10
