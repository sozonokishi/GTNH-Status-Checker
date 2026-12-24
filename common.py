from flask import request, jsonify, current_app
import hmac
from functools import wraps
from datetime import datetime, UTC
import math
import os

MAX_INT32 = 2**31 - 1 #Postgres Integer limit; ids, counts, seq, page must stay inside it
MAX_INT64 = 2**63 - 1 #Postgres BigInteger limit; amounts (item counts, fluid mB)


#Some functions
def boolean_mapper(input_value, if_true_convert_to, if_false_convert_to):
    #only saving lowercase string, cause im just gonna compare insensitively anyway (i.e. TrUe == true)
    possible_true_values = ["true","1"]
    possible_false_values = ["false","0"]

    if type(input_value) == str:
        input_value = input_value.lower()

    if input_value in possible_true_values:
        return if_true_convert_to
    elif input_value in possible_false_values:
        return if_false_convert_to
    else:
        raise ValueError("Input value must be part of ['true','1'] or ['false','0'] case insensitive")


#Shared by every endpoint that the in-game script writes to.
def require_write_key(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        #Refuse everything if the server has no key configured, so a missing env var can never leave the endpoint open.
        update_api_key = current_app.config["UPDATE_API_KEY"]
        if not update_api_key:
            return jsonify({"status":"Error", "message":"Server has no UPDATE_API_KEY configured."}), 503

        provided_key = request.headers.get("X-API-Key", "").strip()
        #compare_digest takes the same time whether the key is nearly right or completely wrong
        if not hmac.compare_digest(provided_key.encode("utf-8"), update_api_key.encode("utf-8")):
            return jsonify({"status":"Error", "message":"Missing or invalid API key."}), 401

        return view(*args, **kwargs)
    return wrapper


def error_reply(message, status_code, **extra):
    return jsonify({"status":"Error", "message":message, **extra}), status_code


def env_int(name, default, minimum):
    """Integer setting from the environment; a missing or bad value falls back to the default (never crashes the app)."""
    try:
        return max(minimum, int(os.getenv(name, default)))
    except ValueError:
        return default


def env_float(name, default, minimum, maximum):
    """Decimal setting from the environment, kept inside [minimum, maximum]; a missing or bad value gives the default."""
    try:
        value = float(os.getenv(name, default))
    except ValueError:
        return default
    if not math.isfinite(value):
        return default
    return min(maximum, max(minimum, value))


def storable_text(text):
    #Postgres refuses NUL in text, and a lone surrogate (e.g. "\ud800") can't be encoded; either would 500 the request
    if "\x00" in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def utc_now_naive():
    return datetime.now(UTC).replace(tzinfo=None)


def to_int(value):
    """Return value as an int, or None if it isn't one. Accepts 5.0 (some JSON encoders write whole numbers that way) but not True/'5'/5.5."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def to_small_id(value):
    """Like to_int, but only 0..2^31-1, so it fits a Postgres Integer column. None if not valid."""
    number = to_int(value)
    if number is None or not 0 <= number <= MAX_INT32:
        return None
    return number


def read_json_object():
    """Parse the body as a JSON object. Returns (dict, None) or (None, error response)."""
    try:
        body = request.get_json(silent=True) #silent: bad JSON gives None instead of raising
    except RecursionError: #absurdly deep nesting is not a ValueError, so silent does not cover it
        body = None
    if not isinstance(body, dict):
        return None, error_reply("Body must be a JSON object.", 400)
    return body, None


def int_arg(name, default):
    """Read an integer query parameter. Returns (value, None) or (None, error response)."""
    raw = request.args.get(name)
    if raw is None:
        return default, None
    try:
        return int(raw), None
    except ValueError:
        return None, error_reply(f"Parameter '{name}' must be an integer.", 400)

