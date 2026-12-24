"""Control login (design-v2 section 6): one shared CONTROL_API_KEY, traded for a signed 7-day bearer token.
Never log the key or a token. Failed attempts are counted in this process's memory only."""
import hashlib
import hmac
import math
import threading
import time
from functools import wraps

from flask import Blueprint, request, jsonify, current_app
from itsdangerous import BadData, URLSafeTimedSerializer

from common import error_reply, read_json_object

auth_bp = Blueprint("auth", __name__)

MIN_KEY_LEN = 32
TOKEN_MAX_AGE = 7 * 24 * 3600 #seconds
TOKEN_SALT = "gtnh-control-v1"
MAX_FAILURES = 5
LOCKOUT_SECONDS = 60
MAX_TRACKED_ADDRESSES = 10000

#address -> (failures, time of the last one). Per gunicorn worker, gone on restart.
_failures = {}
_lock = threading.Lock()
monotonic = time.monotonic #tests replace it


def control_key():
    """The configured key, or None when it is missing or too short (control is then switched off)."""
    key = current_app.config.get("CONTROL_API_KEY") or ""
    return key if len(key) >= MIN_KEY_LEN else None


def disabled_reply():
    return error_reply("Control is not enabled on this server.", 503)


def serializer(key):
    #signed with the key itself, so changing the key invalidates every token
    return URLSafeTimedSerializer(key, salt=TOKEN_SALT, signer_kwargs={"digest_method": hashlib.sha256, "key_derivation": "hmac"})


def require_token(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        key = control_key()
        if key is None:
            return disabled_reply()
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return error_reply("Login required.", 401)
        try:
            serializer(key).loads(token.strip(), max_age=TOKEN_MAX_AGE) #also raises when expired
        except BadData:
            return error_reply("Login expired or invalid. Log in again.", 401)
        return view(*args, **kwargs)
    return wrapper


def _prune(now):
    """Forget addresses whose last failure is older than the lockout; keep the table bounded."""
    for address in [a for a, (_, last) in _failures.items() if now - last >= LOCKOUT_SECONDS]:
        del _failures[address]
    while len(_failures) >= MAX_TRACKED_ADDRESSES:
        del _failures[next(iter(_failures))]


def _locked_reply(seconds):
    response, status = error_reply("Too many failed attempts. Try again later.", 429, retry_after=seconds)
    response.headers["Retry-After"] = str(seconds)
    return response, status


@auth_bp.after_request
def no_store(response):
    response.headers["Cache-Control"] = "no-store" #a token must never be kept by any cache
    return response


@auth_bp.route("/login", methods=["POST"])
def login():
    key = control_key()
    if key is None:
        return disabled_reply()
    address = request.remote_addr or "unknown"
    body, err = read_json_object()
    #one lock around check, compare and count, so parallel threads can't all slip past the limit
    with _lock:
        now = monotonic()
        _prune(now)
        count, last = _failures.get(address, (0, now))
        if count >= MAX_FAILURES:
            return _locked_reply(max(1, math.ceil(LOCKOUT_SECONDS - (now - last))))
        if err:
            return err
        given = body.get("key")
        if not isinstance(given, str):
            return error_reply("'key' must be a string.", 400)
        #surrogatepass: a lone surrogate in the JSON must be a wrong key, not a 500
        if not hmac.compare_digest(given.encode("utf-8", "surrogatepass"), key.encode("utf-8", "surrogatepass")):
            _failures.pop(address, None) #re-insert at the end, so the size cap drops the oldest first
            _failures[address] = (count + 1, now)
            return error_reply("Wrong key.", 401)
        _failures.pop(address, None)
    return jsonify({"token": serializer(key).dumps({"v": 1}), "expires_in": TOKEN_MAX_AGE})
