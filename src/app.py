import os
from pathlib import Path
from secrets import token_hex
from zoneinfo import ZoneInfo

from flask import Flask, jsonify, send_from_directory

from src.core.database import init_database
from src.core.router import register_routes
from src.modules.astronomy import SCHEMA_PATH as ASTRONOMY_SCHEMA
from src.modules.astronomy.seed import seed_astronomy
from src.modules.telescopes import SCHEMA_PATH as TELESCOPE_SCHEMA
from src.modules.telescopes.seed import seed_maintenance, seed_telescopes


PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
DATABASE_PATH = PROJECT_ROOT / "data" / "astroassist.db"


def create_app(test_config=None):
    app = Flask(__name__, static_folder=str(FRONTEND_DIR), static_url_path="/static")
    app.config.from_mapping(
        DATABASE=os.getenv("ASTROASSIST_DATABASE") or str(DATABASE_PATH),
        SECRET_KEY=os.getenv("ASTROASSIST_SECRET_KEY") or token_hex(32),
        OBSERVATORY_TIMEZONE=ZoneInfo("Asia/Kolkata"),
        CLOCK=None,
        MAX_CONTENT_LENGTH=16 * 1024,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if test_config is not None:
        app.config.update(test_config)

    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)
    with app.app_context():
        init_database(TELESCOPE_SCHEMA)
        init_database(ASTRONOMY_SCHEMA)
        seed_telescopes()
        seed_maintenance()
        seed_astronomy()

    @app.get("/")
    def home():
        return send_from_directory(FRONTEND_DIR, "index.html")

    @app.get("/api/health")
    def health_check():
        return jsonify({"success": True, "message": "AstroAssist API is running"}), 200

    register_routes(app)
    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000)
