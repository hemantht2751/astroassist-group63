from pathlib import Path

from flask import Flask, jsonify, send_from_directory

from src.core.database import init_database
from src.modules.telescopes import SCHEMA_PATH
from src.modules.telescopes.seed import seed_telescopes


# Project root directory
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Frontend directory
FRONTEND_DIR = PROJECT_ROOT / "frontend"

# Default database location
DATABASE_PATH = PROJECT_ROOT / "data" / "astroassist.db"


def create_app(test_config=None):
    """
    Flask application factory.

    Creates and configures the shared AstroAssist application.
    """

    app = Flask(
        __name__,
        static_folder=str(FRONTEND_DIR),
        static_url_path="/static"
    )

    app.config.from_mapping(
        DATABASE=str(DATABASE_PATH)
    )

    # Allow test configuration to override defaults
    if test_config is not None:
        app.config.update(test_config)

    # Initialize database and insert sample telescope records
    Path(app.config["DATABASE"]).parent.mkdir(
        parents=True,
        exist_ok=True
    )

    with app.app_context():
        init_database(SCHEMA_PATH)
        seed_telescopes()

    # Home page
    @app.route("/")
    def home():
        return send_from_directory(FRONTEND_DIR, "index.html")

    # Application health check
    @app.route("/api/health", methods=["GET"])
    def health_check():
        return jsonify({
            "success": True,
            "message": "AstroAssist API is running"
        }), 200

    return app


if __name__ == "__main__":
    application = create_app()

    application.run(
        host="127.0.0.1",
        port=5000,
        debug=True
    )
