from flask import Blueprint, request, jsonify, current_app
from sqlalchemy import delete
from datetime import datetime, UTC, timedelta

from extensions import db
from models import Crafts, PendingItems, ActiveItems
from common import require_write_key, error_reply, to_int, boolean_mapper, MAX_INT32, MAX_INT64

crafts_bp = Blueprint("crafts", __name__)

CUTOFF_TIME = 14 #days


#Checks the /update-crafts body before anything is written.
#Safeguard (2026-12-07): a malformed body is refused (400), but one busy CPU with a bad value is only SKIPPED,
#so a single odd craft can't take down the whole feed again (an amount over 2^31 did that for 1.5 hours).
def check_cpu_list(data):
    """Returns (error_message, skipped). error_message is set only for a body that can't be read at all;
    skipped lists {"entry", "reason"} for busy CPUs left out of this post."""
    if not isinstance(data, list):
        return "Body must be a JSON list of CPU objects.", []

    def storable_text(text):
        #Postgres refuses NUL in text, and a lone surrogate (e.g. "\ud800") can't be encoded; either would 500 the whole post
        if "\x00" in text:
            return False
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            return False
        return True

    def good_item(entry):
        ok = (isinstance(entry, dict) and isinstance(entry.get("label"), str) and len(entry["label"]) <= 255
              and storable_text(entry["label"])
              and to_int(entry.get("size")) is not None and abs(to_int(entry["size"])) <= MAX_INT64)
        if ok:
            #store a real int: a float such as 3.0e9 next to big ints in one insert could otherwise be rounded
            entry["size"] = to_int(entry["size"])
        return ok

    def describe(entry):
        #what the bad entry looked like, for the log (labels and amounts only; nothing secret)
        if not isinstance(entry, dict):
            return f"got {type(entry).__name__}"
        label = entry.get("label")
        return f"label={str(label)[:80]!r} (len {len(label) if isinstance(label, str) else '-'}), size={entry.get('size')!r}"

    def cpu_problem(cpu):
        if not good_item(cpu["finalOutput"]):
            return f"'finalOutput' needs a string 'label' and an integer 'size' ({describe(cpu['finalOutput'])})"
        for key in ("pendingItems", "activeItems"):
            items = cpu.get(key)
            if items == {}:
                #some Lua JSON libraries write an empty table as {}; the old code accepted it, so keep doing so
                items = cpu[key] = []
            if not isinstance(items, list):
                return f"'{key}' must be a list (got {type(items).__name__})"
            for item in items:
                if not good_item(item):
                    return f"'{key}' must be a list of objects with a string 'label' and an integer 'size' ({describe(item)})"
        return None

    skipped = []
    for position, cpu in enumerate(data):
        if not isinstance(cpu, dict):
            return f"Entry {position} must be an object.", []
        #only busy CPUs with a craft are read by the code below, so only those need the full check
        if cpu.get("isBusy") != True or cpu.get("finalOutput") is None:
            continue
        problem = cpu_problem(cpu)
        if problem:
            skipped.append({"entry": position, "reason": problem})
    return None, skipped

#APIs
@crafts_bp.route("/update-crafts", methods=["POST"])
@require_write_key
def update_crafts():
    data = request.get_json(silent=True)
    if data == {}:
        data = [] #some Lua JSON libraries write an empty table as {}
    problem, skipped = check_cpu_list(data)
    if problem:
        #logged because the in-game script can't read a 4xx body (its internet card raises on 4xx), so Render's log is the only place to see why
        current_app.logger.warning("update-crafts refused (400): %s", problem)
        return error_reply(problem, 400)
    for s in skipped:
        current_app.logger.warning("update-crafts skipped CPU entry %s: %s", s["entry"], s["reason"])
    skipped_entries = {s["entry"] for s in skipped}

    cpus = [cpu for position, cpu in enumerate(data) if cpu.get("isBusy")==True and position not in skipped_entries]
    time_baseline_on_call = datetime.now(UTC).replace(tzinfo=None)
    one_minute_ago = time_baseline_on_call - timedelta(minutes=1, seconds=10) #buffer 10 seconds

    row = Crafts.query.order_by(Crafts.id.desc()).first()
    latest_batch_id = row.batch_id if row is not None else None

    #applies when the table is empty (first run, or everything was purged) or the batch id is still null.
    if latest_batch_id == None:
        latest_batch_id = 0

    batch_id = latest_batch_id + 1


    #gather data from final outputs
    for cpu in cpus:
        #if there is even crafts to being with
        if cpu.get("finalOutput") is not None:
            #Check if it's a craft from the past, also calling the items to the added into the "Crafts" table
            final_label = cpu.get("finalOutput")["label"]
            remaining_size = cpu.get("finalOutput")["size"]
            stuck_count = 0

            #don't get confused with the craft_row, the one above creates a new row, this one below, queries the existing Crafts db
            last_same_craft_row = Crafts.query\
                .filter(Crafts.final_label == final_label)\
                .filter(Crafts.created_time >= one_minute_ago)\
                .order_by(Crafts.id.desc()).first()

            #if this label exist within the last 1 minute, it would mean that it is most probably a continuation
            if last_same_craft_row:
                #check if pending items and active items are exactly the same
                last_pending_info = last_same_craft_row.pending
                last_active_info = last_same_craft_row.active

                last_pending_tuple = tuple(sorted([p.pending_label, p.pending_size] for p in last_pending_info))
                last_active_tuple = tuple(sorted([a.active_label, a.active_size] for a in last_active_info))

                pending_tuple = tuple(sorted([p["label"], p["size"]] for p in cpu.get("pendingItems")))
                active_tuple = tuple(sorted([a["label"], a["size"]] for a in cpu.get("activeItems")))

                if last_pending_tuple == pending_tuple and active_tuple == last_active_tuple:
                    stuck_count = last_same_craft_row.stuck_count + 1


            #now we can determine the chain_count, let's add the row's value
            craft_row = Crafts(final_label=final_label, remaining_size=remaining_size, stuck_count= stuck_count, batch_id = batch_id)

            db.session.add(craft_row)

            #for Pending table
            for pending_item in cpu.get("pendingItems"):
                pending_label = pending_item["label"]
                pending_size = pending_item["size"]
                pending_item_row = PendingItems(pending_label=pending_label, pending_size=pending_size, crafts=craft_row)

                db.session.add(pending_item_row)

            #for Active table
            for active_item in cpu.get("activeItems"):
                active_label = active_item["label"]
                active_size = active_item["size"]
                active_item_row = ActiveItems(active_label=active_label, active_size=active_size, crafts=craft_row)

                db.session.add(active_item_row)


    #Delete data past cutoff time
    cutoff_datetime = datetime.now() - timedelta(days=CUTOFF_TIME)
    delete_statement = delete(Crafts).where(Crafts.created_time < cutoff_datetime)
    db.session.execute(delete_statement)

    db.session.commit()

    reply = {"status":"Success", "message":"Received data."}
    if skipped:
        #still "Success" (the script only looks for that word), plus what was left out and why
        reply["skipped"] = skipped
    return jsonify(reply)


@crafts_bp.route("/get-crafts", methods=["GET"])
def get_crafts():
    #setting up possible filters
    now_utc = datetime.now(UTC)
    filter_statements = []

    #filter created to time
    created_to = request.args.get("to")
    try:
        created_to = datetime.fromisoformat(created_to)
    except:
        created_to = now_utc
    filter_statements.append(Crafts.created_time <= created_to)

    #filter created from time
    created_from = request.args.get("from") 
    try:
        created_from = datetime.fromisoformat(created_from)
    except:
        created_from = created_to - timedelta(hours=1) #going to just have whatever created_to - 1 if there is no value
    filter_statements.append(Crafts.created_time >= created_from)

    #filter to only take latest batch
    latest_arg = request.args.get("latest")
    if latest_arg is not None:
        try:
            isLatest = boolean_mapper(latest_arg, True, False)
        except ValueError:
            return jsonify({"status":"Error", "message":"Parameter 'latest' must be one of ['true','1'] or ['false','0'] (case insensitive)."}), 400

        if isLatest:
            #get the latest batch id
            row = Crafts.query.order_by(Crafts.id.desc()).first()
            #empty table: nothing to filter on, and the query below will simply return no rows
            if row is not None:
                filter_statements.append(Crafts.batch_id == row.batch_id)
                #also make sure the craft is within 1 minute of the call (with around 10 seconds buffer)
                filter_statements.append(Crafts.created_time >= now_utc - timedelta(minutes=1, seconds=10))


    #filter and query for all
    crafts_query = Crafts.query.filter(*filter_statements).order_by(Crafts.created_time.desc()).all()

    #creating the items to be returned.
    data = []
    for craft in crafts_query:
        data.append(
            {
                "craft_id": craft.id,
                "output_label": craft.final_label,
                "remaining_size": craft.remaining_size,
                "batch_id": craft.batch_id,
                "stuck_count": craft.stuck_count
            }
        )


    return jsonify({
        "from": created_from.isoformat(),
        "to": created_to.isoformat(),
        "data": data
    })


@crafts_bp.route("/api/crafts/<int:crafts_id>", methods=["GET"])
def get_crafts_detail(crafts_id):
    #ids above the Integer range can't exist (and SQLite would raise on them), so they are simply unknown
    craft = db.session.get(Crafts, crafts_id) if crafts_id <= MAX_INT32 else None
    if craft is None:
        #unknown id, or a craft already deleted by the 14-day cleanup: JSON 404 instead of a 500 page
        return error_reply("Unknown craft id.", 404)
    data = {}

    data["active"] = [{"label":active_item.active_label, "size": active_item.active_size} for active_item in craft.active]
    data["pending"] = [{"label":pending_item.pending_label, "size": pending_item.pending_size} for pending_item in craft.pending]

    return jsonify(data)
