from flask import Flask, request
from flask_cors import CORS
from werkzeug.middleware.proxy_fix import ProxyFix
import os

from extensions import db
from common import error_reply
from http_cache import shrink_response
import models #registers the tables with db before create_all
from auth import auth_bp
from commands import commands_bp
from crafts import crafts_bp
from inventory import inventory_bp
from schema_check import SCHEMA_SQL, missing_schema
from summary import summary_bp

app = Flask(__name__)
#Login and commands answer only the dashboard's own origins; everything else (public reads) stays open to any.
DEFAULT_CONTROL_ORIGINS = "https://gtnh-status-checker.vercel.app,http://localhost:5173"
control_origins = [o.strip().rstrip("/") for o in (os.getenv("CONTROL_ORIGINS") or "").split(",") if o.strip()]\
    or DEFAULT_CONTROL_ORIGINS.split(",")
#The patterns don't overlap, so the result doesn't depend on which one a flask-cors version tries first.
#max_age: the browser remembers a preflight this long instead of asking again before every poll
CONTROL_CORS = {"origins": control_origins, "max_age": 600}
CORS(app, resources={r"/login$": CONTROL_CORS,
                     r"/commands($|/.*)": CONTROL_CORS,
                     r"/(?!login$|commands($|/)).*": {"origins": "*"}})
#Behind a reverse proxy (Caddy) every request comes from 127.0.0.1; this takes the caller's address from the one
#X-Forwarded-For entry the proxy wrote, so the login lockout is per caller. Only set it when there IS such a proxy.
if os.getenv("TRUST_PROXY", "").strip() == "1":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=0)
app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL")
#Test each pooled connection before use: one that sat idle and was dropped by the pooler/network is replaced instead of failing a request.
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}
#Reject request bodies over 2 MB (a 500-item chunk is only ~50-100 KB)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
#Shared secret that the in-game script must send in the X-API-Key header to be allowed to write.
#Set it as an environment variable on the host, never in the code.
app.config["UPDATE_API_KEY"] = (os.getenv("UPDATE_API_KEY") or "").strip()
#Control login for request/cancel: missing or under 32 characters switches both off. Separate from the write key.
app.config["CONTROL_API_KEY"] = (os.getenv("CONTROL_API_KEY") or "").strip()
app.config["MAX_REQUEST_AMOUNT"] = os.getenv("MAX_REQUEST_AMOUNT") #optional cap on one request
db.init_app(app)

data = {}

app.register_blueprint(crafts_bp)
app.register_blueprint(inventory_bp)
app.register_blueprint(summary_bp)
app.register_blueprint(auth_bp)
app.register_blueprint(commands_bp)


def check_schema():
    """Say loudly when an existing database has not had SCHEMA_SQL run on it, and remember it: /summary (the deploy
    health check) then answers 503. True when out of date."""
    try:
        missing = missing_schema()
    except Exception:
        #fail closed: treat as out of date (no create_all, /summary 503 and re-checks until it can confirm)
        app.logger.exception("Could not check the database schema; treating it as out of date")
        app.config["SCHEMA_OUT_OF_DATE"] = True
        return True
    if missing:
        app.logger.error("DATABASE SCHEMA IS OUT OF DATE: missing %s. Run %s (see docs/db-changes.md).",
                         ", ".join(missing), SCHEMA_SQL)
    app.config["SCHEMA_OUT_OF_DATE"] = bool(missing)
    return bool(missing)


with app.app_context():
    #Out of date: no create_all. It cannot add a column, and it would make missing tables without row level security
    #(and hide them from the health check of the other worker).
    if not check_schema():
        db.create_all()


#Older Werkzeug versions only enforce MAX_CONTENT_LENGTH while parsing forms, not JSON, so check the declared size ourselves.
@app.before_request
def reject_oversized_body():
    limit = app.config["MAX_CONTENT_LENGTH"]
    if request.content_length is not None and request.content_length > limit:
        return error_reply("Request body too large (limit 2 MB).", 413)


#gzip and ETag/304 for JSON replies (less outbound traffic; the host bills bytes sent)
app.after_request(shrink_response)


#Flask's own 413 page is HTML; the script and dashboard expect JSON.
@app.errorhandler(413)
def too_large(_error):
    return error_reply("Request body too large (limit 2 MB).", 413)


if __name__ == "__main__":
    app.run(debug=True)
