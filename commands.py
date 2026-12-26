"""Craft requests and cancels (design-v2 section 7). The dashboard queues a command, the in-game script picks it up in
the reply to /update-crafts and reports back in a later post.

    queued -> starting -> running -> ended        (cancel: queued -> starting -> ended)
    queued -> expired (10 min)      starting or running -> rejected

States only move forward: every change is an UPDATE that names the states it may come from, so a late or repeated
result, or a second thread, can't move a command backwards. One exception: a 'rejected' written by the server because
the game did not answer in time (reason 'timeout') is only a guess, so a real result from the game replaces it.
Likewise an 'ended' the server worked out from the CPU list (reason 'inferred') gives way to the game's 'rejected'.

Timeouts are stored by POSTs only. GET /commands never writes: it shows an overdue command as timed out, with exactly
the values the next post will store."""
import hashlib
import json
import re
from datetime import timedelta, timezone

from flask import Blueprint, Response, request, jsonify, current_app
from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from auth import require_token, control_key
from common import error_reply, read_json_object, to_int, to_small_id, utc_now_naive, storable_text, MAX_INT32
from crafts import latest_filters, stack_item_key, iso_utc, valid_cpu_name
from extensions import db
from http_cache import etag_matches
from inventory import make_item_key
from models import Command, GameCaps, Crafts, FeedStatus, InventorySnapshot, InventoryItem, DEFAULT_BASE_ID, MAX_NAME_LEN

commands_bp = Blueprint("commands", __name__)

QUEUED_TTL = timedelta(minutes=10)     #not picked up: expired, never runs later
STARTING_TTL = timedelta(minutes=15)   #since the game's last report: rejected
STARTING_CAP = timedelta(minutes=60)   #since it was sent, however often the game still says 'starting': rejected
UNTRACKED_TTL = timedelta(hours=24)    #running with no known CPU: stop tracking
KEEP_FINISHED = timedelta(days=7)
LIST_WINDOW = timedelta(hours=24)
LIST_MAX = 50
SCRIPT_VERSION = 2                     #first in-game script that understands commands
MAX_MESSAGE_LEN = 500
MAX_CPU_NAMES = 500
MAX_REQUEST = 2**53 - 1                #largest request: still exact as a JSON number in the browser and in Lua
OLD_SCRIPT_MAX_REQUEST = MAX_INT32     #a script that doesn't report client.max_request refuses anything above this
#how save_caps writes the reported max_request: the first element of game_caps.cpu_names_json
STORED_MAX_REQUEST = re.compile(r'\[\{"max_request": ([0-9]{1,16})\}')
FINAL_STATES = ("ended", "rejected", "expired")
STATES = ("queued", "starting", "running") + FINAL_STATES
TIMEOUT = "timeout"                    #Command.reason of a rejection the game never sent
INFERRED = "inferred"                  #Command.reason of an end worked out from the CPU list, not reported by the game
NO_ANSWER_MESSAGE = "No answer from the game for 15 min \u2014 check in-game before requesting again."
HUNG_MESSAGE = "Still calculating after 60 min \u2014 check in-game before requesting again."
UNKNOWN_START = "started, result unknown" #the script's words after a restart in the middle of a request
UNKNOWN_END_MESSAGE = "Result unknown (game restarted mid-request); no CPU seen crafting it."
CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")


def transition(command_id, from_states, now, replace_timeout=False, replace_inferred=False, **values):
    """Change a command only if it is still in one of from_states (with replace_timeout: or was timed out by the
    server; with replace_inferred: or was ended by the server from the CPU list). True when it changed."""
    may = Command.state.in_(from_states)
    if replace_timeout:
        may = or_(may, Command.reason == TIMEOUT)
    if replace_inferred:
        may = or_(may, and_(Command.state == "ended", Command.reason == INFERRED))
    result = db.session.execute(update(Command).where(Command.id == command_id, may)
                                .values(updated_at=now, **values).execution_options(synchronize_session="fetch"))
    return result.rowcount == 1


def overdue(now, more=timedelta(0)):
    """SQL condition: unfinished commands whose time ran out at least `more` ago."""
    return or_(
        and_(Command.state == "queued", Command.created_at <= now - QUEUED_TTL - more),
        and_(Command.state == "starting",
             or_(Command.updated_at <= now - STARTING_TTL - more,
                 and_(Command.sent_at.isnot(None), Command.sent_at <= now - STARTING_CAP - more))),
        and_(Command.state == "running", Command.cpu_name.is_(None), Command.updated_at <= now - UNTRACKED_TTL - more))


def timeout_of(command, now):
    """What time alone has done to this command: the values to show (GET) and store (POST), or None. They are dated at
    the deadline, not at `now`, so they are the same whenever they are worked out."""
    reason = None
    if command.state == "queued":
        at = command.created_at + QUEUED_TTL
        state, message = "expired", "not picked up by the game within 10 minutes"
    elif command.state == "starting":
        at, message = command.updated_at + STARTING_TTL, NO_ANSWER_MESSAGE
        if command.sent_at is not None and command.sent_at + STARTING_CAP < at:
            at, message = command.sent_at + STARTING_CAP, HUNG_MESSAGE
        state, reason = "rejected", TIMEOUT
    elif command.state == "running" and command.cpu_name is None:
        at = command.updated_at + UNTRACKED_TTL
        state, message = "ended", "no longer tracked"
    else:
        return None
    if at > now:
        return None
    return {"state": state, "message": message, "reason": reason, "updated_at": at, "finished_at": at}


def advance_timeouts(now):
    """Store the time-based changes and clean up. POSTs only (the game posts every minute)."""
    for command in Command.query.filter(overdue(now)).all():
        values = timeout_of(command, now)
        if values is not None: #overdue(now) again in the UPDATE: a report that just arrived wins
            db.session.execute(update(Command).where(Command.id == command.id, overdue(now)).values(**values)
                               .execution_options(synchronize_session="fetch"))
    db.session.execute(delete(Command).where(Command.finished_at < now - KEEP_FINISHED)
                       .execution_options(synchronize_session="fetch"))


#---------------------------------------------------------------- the game's side (called from /update-crafts)

def clean_text(value, limit):
    if not isinstance(value, str) or not value:
        return None
    value = value.replace("\x00", "")[:limit]
    return value if value and storable_text(value) else None


def apply_results(results, now):
    """Apply the script's command_results. Returns the ids to ack: every result with a readable id, including unknown,
    finished and unusable ones, so the script stops resending them."""
    if not isinstance(results, list):
        if results not in (None, {}): #{} is how some Lua JSON libraries write an empty list
            current_app.logger.warning("update-crafts: command_results is not a list; ignored")
        return []
    acked = []
    for result in results:
        command_id = to_small_id(result.get("id")) if isinstance(result, dict) else None
        if command_id is None:
            current_app.logger.warning("update-crafts: command result without a usable id; ignored")
            continue
        if command_id not in acked:
            acked.append(command_id)
        state = result.get("state")
        command = db.session.get(Command, command_id)
        #never sent: the game can't have a result for it. It is an old one under an id that is in use again (the table was
        #recreated or restored; results carry only the id). Acked above, so the script drops it.
        if command is None or command.sent_at is None:
            continue
        #what each state may follow. 'queued' is never listed: the game has not been sent that command.
        allowed = {"starting": ("starting",), "rejected": ("starting",), "ended": ("starting",)}
        if command.kind == "request":
            #the game is authoritative: it may find out that a craft it reported as running had failed
            allowed.update({"running": ("starting",), "ended": ("starting", "running"),
                            "rejected": ("starting", "running")})
        if not isinstance(state, str) or state not in allowed:
            current_app.logger.warning("update-crafts: result for command %s has an unusable state; ignored", command_id)
            continue
        #the message belongs to the state being reported, so an empty one clears the earlier text
        values = {"state": state, "message": clean_text(result.get("message"), MAX_MESSAGE_LEN), "reason": None,
                  "finished_at": now if state in FINAL_STATES else None}
        if command.kind == "request": #a cancel's cpu_name is its target and stays as asked
            name = valid_cpu_name(result.get("cpu_name"))
            if name is not None:
                values["cpu_name"] = name
        #'starting' is not a result: it does not revive a command the server has given up on
        transition(command_id, allowed[state], now, replace_timeout=state != "starting",
                   replace_inferred=state == "rejected" and command.kind == "request", **values)
    return acked


def detect_ended(command_ids, cpus, now):
    """A running request has ended when its CPU is no longer busy with that item. Without a known CPU: when no CPU is."""
    if not command_ids:
        return
    busy = [] #(cpu name, output key or None when the post doesn't say)
    for cpu in cpus:
        if isinstance(cpu, dict) and cpu.get("isBusy") == True:
            output = cpu.get("finalOutput")
            busy.append((valid_cpu_name(cpu.get("cpu_name")), stack_item_key(output) if isinstance(output, dict) else None))
    for command in Command.query.filter(Command.id.in_(command_ids), Command.state == "running").all():
        payload = json.loads(command.payload)
        #CPU stacks never carry the NBT tag, so compare without the tag suffix an inventory key may have
        wanted = make_item_key(payload["name"], payload["damage"], None, payload["kind"])
        still = any(key is None or key == wanted for name, key in busy
                    if command.cpu_name is None or name == command.cpu_name)
        if not still:
            #never confirmed: not finding it on a CPU does not tell us it was ever started
            message = UNKNOWN_END_MESSAGE if command.message == UNKNOWN_START else "finished or cancelled in-game"
            transition(command.id, ("running",), now, state="ended", message=message, reason=INFERRED, finished_at=now)


def save_caps(envelope, now):
    client = envelope.get("client") if isinstance(envelope.get("client"), dict) else {}
    names = envelope.get("cpu_names")
    if names == {}:
        names = []
    if isinstance(names, list):
        names = [n for n in names if isinstance(n, str) and len(n) <= MAX_NAME_LEN][:MAX_CPU_NAMES]
    else:
        names = None
    #no column of its own (that would need an ALTER on the live table): a first element of the names list. A dict never
    #equals a CPU name, so whatever counts names in the list, older code included, is unaffected.
    max_request = client.get("max_request")
    if type(max_request) is int and max_request >= 1: #type(): not a bool, not a float
        names = [{"max_request": min(max_request, MAX_REQUEST)}] + (names or [])
    caps = db.session.get(GameCaps, DEFAULT_BASE_ID)
    if caps is None:
        caps = GameCaps(base_id=DEFAULT_BASE_ID)
        db.session.add(caps)
    caps.version = to_small_id(client.get("version"))
    caps.ignore_missing = client.get("ignore_missing") if isinstance(client.get("ignore_missing"), bool) else None
    caps.cpu_names_json = json.dumps(names) if names is not None else None
    caps.updated_at = now #the same time as feed_status.last_craft_post_at: how we know the LAST post came from this script
    return caps


def handle_post(envelope, cpus, now):
    """Everything an accepted craft post does to commands. envelope is None for the old bare-list body, which never
    gets commands. Returns the extra reply fields. The caller commits."""
    #read before the results: a craft reported 'running' in this post may have started after its CPU list was read
    running = [row[0] for row in db.session.query(Command.id).filter(
        Command.base_id == DEFAULT_BASE_ID, Command.kind == "request", Command.state == "running")]
    acked = apply_results(envelope.get("command_results"), now) if envelope is not None else []
    advance_timeouts(now) #after the results, so one that arrives just in time still counts
    detect_ended(running, cpus, now)
    if envelope is None:
        return {}

    caps = save_caps(envelope, now)
    deliver = []
    #an unset or short CONTROL_API_KEY also stops delivery: removing the key switches control off
    if control_key() is not None and (caps.version or 0) >= SCRIPT_VERSION:
        for command in Command.query.filter(Command.base_id == DEFAULT_BASE_ID,
                                            Command.state.in_(("queued", "starting"))).order_by(Command.id).all():
            command_id, kind, payload, state = command.id, command.kind, command.payload, command.state
            #the script remembers id + created_at: ids alone repeat if the table is ever recreated or restored.
            #A fixed format from the stored value, so every redelivery is byte-identical.
            created_at = command.created_at.replace(tzinfo=timezone.utc).isoformat(timespec="microseconds")
            if state == "queued" and not transition(command_id, ("queued",), now, state="starting", sent_at=now):
                continue
            deliver.append({"id": command_id, "kind": kind, "payload": json.loads(payload), "created_at": created_at})
    return {"commands": deliver, "acked": acked}


#---------------------------------------------------------------- the dashboard's side

@commands_bp.after_request
def private_cache(response):
    #these answers are for a logged-in browser only: never a shared cache. GET keeps 'no-cache' so ETag/304 still work.
    response.headers["Cache-Control"] = "private, no-cache" if request.method == "GET" else "no-store"
    response.vary.add("Authorization")
    return response


def command_json(command, now=None):
    payload = json.loads(command.payload)
    shown = {"state": command.state, "message": command.message,
             "updated_at": command.updated_at, "finished_at": command.finished_at}
    timed_out = timeout_of(command, now or utc_now_naive())
    if timed_out is not None:
        shown = {key: timed_out[key] for key in shown}
    elif command.state == "starting" and command.updated_at == command.sent_at:
        #sent, but the game has said nothing about it yet (a busy script leaves it for a later loop): still queued
        shown["state"] = "queued"
    return {
        "id": command.id, "kind": command.kind, "client_request_id": command.client_request_id,
        "state": shown["state"], "message": shown["message"], "cpu_name": command.cpu_name,
        "item_key": payload.get("item_key"), "label": payload.get("label"),
        "amount": payload.get("amount"), "ignore_missing": payload.get("ignore_missing"),
        "created_at": iso_utc(command.created_at), "sent_at": iso_utc(command.sent_at),
        "updated_at": iso_utc(shown["updated_at"]), "finished_at": iso_utc(shown["finished_at"]),
    }


def runs_commands(version, caps_updated_at, last_post_at):
    """Whether the LAST accepted post came from a script that runs commands."""
    return bool((version or 0) >= SCRIPT_VERSION and caps_updated_at is not None
                and last_post_at is not None and caps_updated_at >= last_post_at)


def script_max_request(cpu_names_json):
    """The script's max_request, from the stored names (or just their beginning)."""
    found = STORED_MAX_REQUEST.match(cpu_names_json or "")
    return int(found.group(1)) if found else OLD_SCRIPT_MAX_REQUEST


def env_max_request():
    """The server's own limit: MAX_REQUEST_AMOUNT if set, never above MAX_REQUEST. None: set but unreadable."""
    cap_setting = (current_app.config.get("MAX_REQUEST_AMOUNT") or "").strip()
    if not cap_setting:
        return MAX_REQUEST
    if not re.fullmatch(r"[0-9]+", cap_setting) or int(cap_setting) < 1:
        return None
    return min(int(cap_setting), MAX_REQUEST)


def game_state(now):
    """(feed, caps, supported)."""
    feed = db.session.get(FeedStatus, DEFAULT_BASE_ID)
    caps = db.session.get(GameCaps, DEFAULT_BASE_ID)
    supported = caps is not None and feed is not None \
        and runs_commands(caps.version, caps.updated_at, feed.last_craft_post_at)
    return feed, caps, supported


def find_by_client_id(client_request_id):
    return Command.query.filter_by(client_request_id=client_request_id).first()


def command_reply(command, kind):
    if command.kind != kind:
        return error_reply("That client_request_id was already used for another kind of command.", 409)
    return jsonify({"status": "Success", "command": command_json(command)})


def start_command():
    """Common start of both POSTs. Returns (body, client_request_id, None) or (None, None, response)."""
    body, err = read_json_object()
    if err:
        return None, None, err
    client_id = body.get("client_request_id")
    if not isinstance(client_id, str) or not CLIENT_ID.fullmatch(client_id):
        return None, None, error_reply("'client_request_id' must be a UUID (8 to 64 letters, digits, - or _).", 400)
    return body, client_id, None


def not_supported_reply():
    return error_reply("The in-game script has not reported that it can run commands. Is it updated and running?", 409)


def add_command(kind, client_id, payload, now, cpu_name=None):
    command = Command(base_id=DEFAULT_BASE_ID, kind=kind, client_request_id=client_id, payload=json.dumps(payload),
                      state="queued", cpu_name=cpu_name, created_at=now, updated_at=now)
    db.session.add(command)
    try:
        db.session.commit()
    except IntegrityError: #the same id arrived twice at once: the other one won
        db.session.rollback()
        command = find_by_client_id(client_id)
        if command is None:
            raise
    return command_reply(command, kind)


def item_key_arg(body):
    key = body.get("item_key")
    if not isinstance(key, str) or not key or len(key) > InventoryItem.item_key.type.length or not storable_text(key):
        return None
    return key


@commands_bp.route("/commands/request", methods=["POST"])
@require_token
def request_craft():
    body, client_id, err = start_command()
    if err:
        return err
    now = utc_now_naive()
    advance_timeouts(now)
    db.session.commit()
    existing = find_by_client_id(client_id) #a retry gets the original back, whatever has changed since
    if existing is not None:
        return command_reply(existing, "request")

    feed, caps, supported = game_state(now)
    if not supported:
        return not_supported_reply()

    item_key = item_key_arg(body)
    if item_key is None:
        return error_reply("'item_key' must be a non-empty string.", 400)

    server_limit = env_max_request()
    if server_limit is None: #refuse, rather than silently running without the cap the owner asked for
        current_app.logger.error("MAX_REQUEST_AMOUNT is set but is not a whole number above 0; refusing requests")
        return error_reply("MAX_REQUEST_AMOUNT on the server is not a valid number.", 503)
    script_limit = script_max_request(caps.cpu_names_json)
    amount = to_int(body.get("amount"))
    if amount is None or amount < 1:
        return error_reply("'amount' must be a whole number of at least 1.", 400)
    if script_limit < server_limit and amount > script_limit:
        return error_reply(f"The in-game script accepts up to {script_limit:,}. Update it in-game to request more.", 400)
    if amount > server_limit:
        return error_reply(f"'amount' is above the limit of {server_limit:,}.", 400)

    ignore_missing = body.get("ignore_missing", False)
    if not isinstance(ignore_missing, bool):
        return error_reply("'ignore_missing' must be true or false.", 400)
    if ignore_missing and caps.ignore_missing is not True:
        return error_reply("This game version can't ignore missing ingredients.", 400)

    #name, label and the rest come from the server's own inventory, never from the client
    current = InventorySnapshot.query.filter_by(base_id=DEFAULT_BASE_ID, is_current=True).first()
    item = None
    if current is not None:
        item = InventoryItem.query.filter(InventoryItem.snapshot_id == current.id, InventoryItem.item_key == item_key,
                                          InventoryItem.craftable.is_(True)).order_by(InventoryItem.id).first()
    if item is None:
        return error_reply("That item is not craftable in the latest inventory.", 400)

    payload = {"item_key": item.item_key, "name": item.name, "damage": item.damage, "kind": item.kind,
               "label": item.label, "amount": amount, "ignore_missing": ignore_missing}
    return add_command("request", client_id, payload, now)


@commands_bp.route("/commands/cancel", methods=["POST"])
@require_token
def cancel_craft():
    body, client_id, err = start_command()
    if err:
        return err
    now = utc_now_naive()
    advance_timeouts(now)
    db.session.commit()
    existing = find_by_client_id(client_id)
    if existing is not None:
        return command_reply(existing, "cancel")

    feed, caps, supported = game_state(now)
    if not supported:
        return not_supported_reply()

    cpu_name = valid_cpu_name(body.get("cpu_name"))
    if cpu_name is None:
        return error_reply("'cpu_name' must be a non-empty string. Name the CPU in-game.", 400)
    item_key = item_key_arg(body)
    if item_key is None:
        return error_reply("'item_key' must be a non-empty string.", 400)

    #the CPUs of the latest post; cpu_names (idle ones too) shows names shared with an idle CPU
    busy = Crafts.query.filter(*latest_filters(feed), Crafts.cpu_name == cpu_name).all()
    all_names = json.loads(caps.cpu_names_json) if caps.cpu_names_json else []
    if len(busy) > 1 or all_names.count(cpu_name) > 1:
        return error_reply("More than one CPU has that name. Give each CPU its own name in-game.", 409)
    if not busy:
        return error_reply("No busy CPU with that name in the latest report.", 409)
    craft = busy[0]
    if craft.item_key != item_key:
        return error_reply("That CPU is now crafting something else.", 409)
    pending = db.session.query(func.count(Command.id)).filter(
        Command.base_id == DEFAULT_BASE_ID, Command.kind == "cancel", Command.cpu_name == cpu_name,
        Command.state.in_(("queued", "starting"))).scalar()
    if pending: #a second one could hit the next craft that lands on this CPU
        return error_reply("A cancel for that CPU is already on its way.", 409)

    payload = {"cpu_name": cpu_name, "item_key": craft.item_key, "label": craft.final_label}
    return add_command("cancel", client_id, payload, now, cpu_name=cpu_name)


def listed(now):
    """What GET /commands shows: finished in the last 24 h, plus anything unfinished however old (a long craft must not
    drop off the list), except what timed out more than 24 h ago and has not been stored as such yet."""
    return and_(Command.base_id == DEFAULT_BASE_ID,
                or_(and_(Command.state.in_(FINAL_STATES), Command.updated_at >= now - LIST_WINDOW),
                    and_(Command.state.notin_(FINAL_STATES), ~overdue(now, LIST_WINDOW))))


def list_fingerprint(now):
    """(game info, a tuple that changes whenever the list does), in ONE small SELECT: most polls end here with 304."""
    def of_feed(column):
        return select(column).where(FeedStatus.base_id == DEFAULT_BASE_ID).scalar_subquery()

    def of_caps(column):
        return select(column).where(GameCaps.base_id == DEFAULT_BASE_ID).scalar_subquery()

    #id-weighted so that it matters WHICH command is in which state, not only how many
    state_code = case(*[(Command.state == state, number) for number, state in enumerate(STATES, 1)], else_=0)
    row = db.session.execute(select(
        func.count(Command.id), func.max(Command.updated_at), func.max(Command.id),
        func.sum(Command.id * state_code), func.sum(case((overdue(now), Command.id), else_=0)),
        of_feed(FeedStatus.last_craft_post_at), of_caps(GameCaps.version), of_caps(GameCaps.updated_at),
        of_caps(GameCaps.ignore_missing),
        of_caps(func.substr(GameCaps.cpu_names_json, 1, 40)) #just the max_request element, not every CPU name
        ).where(listed(now))).one()
    last_post_at, version, caps_updated_at, ignore_missing, names_start = row[5:]
    supported = runs_commands(version, caps_updated_at, last_post_at)
    age = None
    if last_post_at is not None:
        #whole minutes (0, 60, 120...): an exact age would change the body, and so the ETag, on every poll
        age = max(0, int((now - last_post_at).total_seconds()) // 60 * 60)
    game = {"last_post_age_s": age, "commands_supported": supported,
            "ignore_missing_supported": ignore_missing if supported else None,
            #what POST /commands/request accepts right now. An unreadable MAX_REQUEST_AMOUNT refuses every request with
            #its own message (503), so it is left out of this number.
            "max_request": min(env_max_request() or MAX_REQUEST,
                               script_max_request(names_start) if supported else OLD_SCRIPT_MAX_REQUEST)}
    return game, tuple(row[:5])


@commands_bp.route("/commands", methods=["GET"])
@require_token
def list_commands():
    """Read-only: the dashboard polls this, so it must not write."""
    now = utc_now_naive()
    game, fingerprint = list_fingerprint(now)
    etag = 'W/"c-' + hashlib.sha1(repr((sorted(game.items()), fingerprint)).encode()).hexdigest()[:25] + '"'
    if etag_matches(request.headers.get("If-None-Match"), etag):
        response = Response(status=304, headers={"ETag": etag})
        response.headers.pop("Content-Type", None)
        response.vary.add("Accept-Encoding")
        return response
    rows = Command.query.filter(listed(now)).order_by(Command.created_at.desc(), Command.id.desc()).limit(LIST_MAX).all()
    response = jsonify({"commands": [command_json(row, now) for row in rows], "game": game})
    response.headers["ETag"] = etag
    return response
