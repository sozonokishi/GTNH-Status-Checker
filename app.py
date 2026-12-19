from flask import Flask, request
from flask_cors import CORS
import os

from extensions import db
from common import error_reply
from http_cache import shrink_response
import models #registers the tables with db before create_all
from crafts import crafts_bp
from inventory import inventory_bp
from summary import summary_bp

app = Flask(__name__)
CORS(app)
app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL")
#Test each pooled connection before use: one that sat idle and was dropped by the pooler/network is replaced instead of failing a request.
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}
#Reject request bodies over 2 MB (a 500-item chunk is only ~50-100 KB)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
#Shared secret that the in-game script must send in the X-API-Key header to be allowed to write.
#Set it as an environment variable on the host, never in the code.
app.config["UPDATE_API_KEY"] = (os.getenv("UPDATE_API_KEY") or "").strip()
db.init_app(app)

data = {}

app.register_blueprint(crafts_bp)
app.register_blueprint(inventory_bp)
app.register_blueprint(summary_bp)

with app.app_context():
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
