from flask import Flask
from pathlib import Path
from .db import init_db

def create_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "local-development-only-change-before-any-network-use"
    app.config["DATABASE"] = str(Path(__file__).resolve().parent.parent / "data" / "studio.db")
    app.config["MAX_CONTENT_LENGTH"] = 300 * 1024 * 1024

    init_db(app.config["DATABASE"])

    from .routes import bp
    app.register_blueprint(bp)
    return app
