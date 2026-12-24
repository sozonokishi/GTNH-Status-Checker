from flask import Blueprint, request, jsonify, current_app
from sqlalchemy import delete, false
from datetime import datetime, UTC, timedelta
import json

from extensions import db
from models import Crafts, PendingItems, ActiveItems, FeedStatus, CompletedCraft, DEFAULT_BASE_ID, MAX_NAME_LEN
from common import require_write_key, error_reply, to_int, boolean_mapper, int_arg, utc_now_naive, env_int, storable_text, MAX_INT32, MAX_INT64

crafts_bp = Blueprint("crafts", __name__)

CUTOFF_TIME = 14 #days: crafts and completed crafts
CHAIN_GAP = timedelta(minutes=1, seconds=10) #two posts at most this far apart are consecutive (posts come every 60 s)
BLOCKER_LOOKBACK = timedelta(hours=3) #how far back the "waiting on X" walk looks
MAX_COMPLETED_HOURS = 24 * CUTOFF_TIME


#Settings (Render environment variables)
SUBITEM_RETENTION_DAYS = env_int("SUBITEM_RETENTION_DAYS", 2, 1) #owner decision 2026-12-06: sub-items 2 days, crafts 14
STUCK_THRESHOLD = env_int("STUCK_THRESHOLD", 5, 1)               #stuck_count at or above this = stuck (about that many minutes)


def valid_cpu_name(value):
    """A CPU's in-game name, or None when it has none (or one that can't be stored)."""
    if not isinstance(value, str) or not value or len(value) > MAX_NAME_LEN or not storable_text(value):
        return None
    return value


def stack_item_key(stack):
    """item_key for a CPU stack, matching inventory keys: "fluid:<name>" when there is no damage (that is how CPU stacks
    report fluids, checked in-game 2026-12-07), else "<name>:<damage>". CPU stacks never carry the NBT tag, so tagged
    items get the plain key. None when the name or damage is unusable: the row is still stored, just without a key."""
    name = stack.get("name")
    if not isinstance(name, str) or not name or len(name) > MAX_NAME_LEN or not storable_text(name):
        return None
    damage = stack.get("damage")
    if damage is None:
        return f"fluid:{name}"
    damage = to_int(damage)
    if damage is None or not -2**31 <= damage < 2**31:
        return None
    return f"{name}:{damage}"


def iso_utc(value):
    return value.replace(tzinfo=UTC).isoformat() if value is not None else None


#Checks the /update-crafts body before anything is written.
#Safeguard (2026-12-07): a malformed body is refused (400), but one busy CPU with a bad value is only SKIPPED,
#so a single odd craft can't take down the whole feed again (an amount over 2^31 did that for 1.5 hours).
def check_cpu_list(data):
    """Returns (error_message, skipped). error_message is set only for a body that can't be read at all;
    skipped lists {"entry", "reason"} for busy CPUs left out of this post."""
    if not isinstance(data, list):
        return "Body must be a JSON list of CPU objects.", []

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


def record_completions(prev_batch_id, prev_post_at, current_labels, now):
    """Crafts in the previous post that are missing from this one ended (finished or cancelled). One record per label:
    crafts are told apart by label only, so two CPUs on the same output count as one (owner: fix later)."""
    seen = set()
    #created_time = the previous post's time (one timestamp per post) lets this use idx_crafts_created_time;
    #batch_id alone has no index and would scan the whole table every minute
    rows = Crafts.query.filter(Crafts.created_time == prev_post_at, Crafts.batch_id == prev_batch_id).order_by(Crafts.id).all()
    for row in rows:
        if row.final_label in current_labels or row.final_label in seen:
            continue
        seen.add(row.final_label)
        db.session.add(CompletedCraft(base_id=DEFAULT_BASE_ID, output_label=row.final_label, item_key=row.item_key,
                                      last_remaining_size=row.remaining_size, completed_at=now))


#APIs
@crafts_bp.route("/update-crafts", methods=["POST"])
@require_write_key
def update_crafts():
    data = request.get_json(silent=True)
    #two body forms: the bare CPU list (older script), or {"cpus": [...], "cpu_names", "client", "command_results"}
    envelope = None
    if isinstance(data, dict) and "cpus" in data:
        envelope, data = data, data["cpus"]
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

    cpus = [cpu for position, cpu in enumerate(data)
            if cpu.get("isBusy") == True and cpu.get("finalOutput") is not None and position not in skipped_entries]
    now = utc_now_naive()
    chain_start = now - CHAIN_GAP

    #What the previous post reported. Read before anything below changes it.
    feed = db.session.get(FeedStatus, DEFAULT_BASE_ID)
    prev_post_at = feed.last_craft_post_at if feed else None
    prev_batch_id = feed.last_craft_batch_id if feed else None

    row = Crafts.query.order_by(Crafts.id.desc()).first()
    batch_id = (row.batch_id or 0) + 1 if row is not None else 1

    for cpu in cpus:
        final_output = cpu["finalOutput"]
        final_label = final_output["label"]
        stuck_count = 0

        #the same label within the last 70 s is most probably the same craft: if nothing moved, it's one minute more stuck
        last_same_craft_row = Crafts.query\
            .filter(Crafts.final_label == final_label)\
            .filter(Crafts.created_time >= chain_start)\
            .order_by(Crafts.id.desc()).first()
        if last_same_craft_row:
            #only the label and size columns, not whole sub-item rows (2026-12-17: the rows were ~93% of what a post read)
            last_pending_tuple = tuple(sorted([label, size] for label, size in db.session.query(
                PendingItems.pending_label, PendingItems.pending_size).filter(PendingItems.craft_id == last_same_craft_row.id)))
            last_active_tuple = tuple(sorted([label, size] for label, size in db.session.query(
                ActiveItems.active_label, ActiveItems.active_size).filter(ActiveItems.craft_id == last_same_craft_row.id)))
            pending_tuple = tuple(sorted([p["label"], p["size"]] for p in cpu["pendingItems"]))
            active_tuple = tuple(sorted([a["label"], a["size"]] for a in cpu["activeItems"]))
            if last_pending_tuple == pending_tuple and active_tuple == last_active_tuple:
                stuck_count = last_same_craft_row.stuck_count + 1

        #created_time is set here (not by the database default) so every row of one post shares one timestamp
        craft_row = Crafts(final_label=final_label, remaining_size=final_output["size"], stuck_count=stuck_count,
                           batch_id=batch_id, created_time=now, item_key=stack_item_key(final_output),
                           cpu_name=valid_cpu_name(cpu.get("cpu_name")))
        db.session.add(craft_row)
        for item in cpu["pendingItems"]:
            db.session.add(PendingItems(pending_label=item["label"], pending_size=item["size"], created_time=now,
                                        item_key=stack_item_key(item), crafts=craft_row))
        for item in cpu["activeItems"]:
            db.session.add(ActiveItems(active_label=item["label"], active_size=item["size"], created_time=now,
                                       item_key=stack_item_key(item), crafts=craft_row))

    #Ended crafts: only when the previous post is recent enough to compare with (a gap means we can't know what ended
    #when), and only when no CPU was skipped (a skipped craft is missing from this post without having ended).
    consecutive = prev_post_at is not None and timedelta(0) <= now - prev_post_at <= CHAIN_GAP
    if consecutive and prev_batch_id is not None and not skipped:
        record_completions(prev_batch_id, prev_post_at, {cpu["finalOutput"]["label"] for cpu in cpus}, now)

    #Retention. Each post only deletes about a minute's worth, using the created_time indexes.
    craft_cutoff = now - timedelta(days=CUTOFF_TIME)
    db.session.execute(delete(Crafts).where(Crafts.created_time < craft_cutoff))
    subitem_cutoff = now - timedelta(days=SUBITEM_RETENTION_DAYS)
    db.session.execute(delete(PendingItems).where(PendingItems.created_time < subitem_cutoff))
    db.session.execute(delete(ActiveItems).where(ActiveItems.created_time < subitem_cutoff))
    db.session.execute(delete(CompletedCraft).where(CompletedCraft.completed_at < craft_cutoff))

    if feed is None:
        feed = FeedStatus(base_id=DEFAULT_BASE_ID)
        db.session.add(feed)
    feed.last_craft_post_at = now
    feed.last_craft_batch_id = batch_id if cpus else None
    feed.last_skipped_count = len(skipped)
    feed.last_skipped_json = json.dumps(skipped) if skipped else None

    #Commands, in a savepoint: a fault there must never cost the craft feed. data, not cpus: skipped CPUs are busy too.
    import commands #here, not at the top: commands imports this module
    command_fields = {}
    try:
        with db.session.begin_nested():
            command_fields = commands.handle_post(envelope, data, now)
    except Exception:
        current_app.logger.exception("update-crafts: command handling failed; the craft post was still stored")

    db.session.commit()

    reply = {"status":"Success", "message":"Received data."}
    if skipped:
        #still "Success" (the script only looks for that word), plus what was left out and why
        reply["skipped"] = skipped
    reply.update(command_fields) #"commands" and "acked", only for the new body form
    return jsonify(reply)


def feed_fields(feed):
    """Freshness and skip info shared by the craft read endpoints."""
    skipped = json.loads(feed.last_skipped_json) if feed is not None and feed.last_skipped_json else []
    return {
        "updated_at": iso_utc(feed.last_craft_post_at) if feed is not None else None, #last accepted craft post; null if never
        "stuck_threshold": STUCK_THRESHOLD,
        "skipped_count": feed.last_skipped_count if feed is not None else 0, #CPUs the last post couldn't read
        "skipped": skipped,
    }


def latest_filters(feed):
    """Filters for the crafts in progress right now (the latest post), shared by /get-crafts?latest=true and /summary."""
    if feed is not None:
        #exactly what the last post reported (nothing if it had no busy CPU), WHATEVER ITS AGE: the reader judges staleness
        #from updated_at. (Until 2026-12-08 this went empty after 70 s, so one late post showed "nothing is crafting"
        #for minutes before the dashboard called the feed stale; B5 review.)
        batch = feed.last_craft_batch_id
        #never compare with None: that becomes "batch_id IS NULL" and would match old rows without a batch
        return [Crafts.batch_id == batch if batch is not None else false()]
    #no post since this code was deployed: the old rule (newest batch, if within 70 s)
    row = Crafts.query.order_by(Crafts.id.desc()).first()
    if row is None:
        return [false()]
    return [Crafts.batch_id == row.batch_id, Crafts.created_time >= utc_now_naive().replace(tzinfo=UTC) - CHAIN_GAP]


def craft_counts(feed):
    """Counts for /summary: crafts in progress, how many are stuck, and crafts completed in the last hour."""
    stuck_counts = [row[0] for row in db.session.query(Crafts.stuck_count).filter(*latest_filters(feed))]
    completed = CompletedCraft.query.filter(CompletedCraft.base_id == DEFAULT_BASE_ID,
                                            CompletedCraft.completed_at >= utc_now_naive() - timedelta(hours=1)).count()
    return {"crafts_in_progress": len(stuck_counts),
            "stuck": sum(1 for n in stuck_counts if (n or 0) >= STUCK_THRESHOLD),
            "completed_last_hour": completed}


@crafts_bp.route("/get-crafts", methods=["GET"])
def get_crafts():
    #setting up possible filters
    now_utc = utc_now_naive().replace(tzinfo=UTC) #same clock as the writes (and the tests can move it)
    filter_statements = []

    #filter created to time
    created_to = request.args.get("to")
    try:
        created_to = datetime.fromisoformat(created_to)
    except (TypeError, ValueError):
        created_to = now_utc
    filter_statements.append(Crafts.created_time <= created_to)

    #filter created from time
    from_arg = request.args.get("from")
    try:
        created_from = datetime.fromisoformat(from_arg)
    except (TypeError, ValueError):
        created_from = created_to - timedelta(hours=1) #going to just have whatever created_to - 1 if there is no value
    from_filter = Crafts.created_time >= created_from
    filter_statements.append(from_filter)

    feed = db.session.get(FeedStatus, DEFAULT_BASE_ID)

    #filter to only take latest batch
    latest_arg = request.args.get("latest")
    echo_window = True #echo from/to; not for plain latest=true: they would be now-based and change the ETag on every call
    if latest_arg is not None:
        try:
            isLatest = boolean_mapper(latest_arg, True, False)
        except ValueError:
            return jsonify({"status":"Error", "message":"Parameter 'latest' must be one of ['true','1'] or ['false','0'] (case insensitive)."}), 400

        if isLatest:
            echo_window = request.args.get("from") is not None or request.args.get("to") is not None
            if feed is not None and from_arg is None:
                #the last post is found by its batch; the default 1-hour window would hide it after an hour without posts
                filter_statements.remove(from_filter)
            filter_statements.extend(latest_filters(feed))

    crafts_query = Crafts.query.filter(*filter_statements).order_by(Crafts.created_time.desc(), Crafts.id.desc()).all()

    data = [
        {
            "craft_id": craft.id,
            "output_label": craft.final_label,
            "item_key": craft.item_key,
            "remaining_size": craft.remaining_size,
            "batch_id": craft.batch_id,
            "stuck_count": craft.stuck_count,
            "cpu_name": craft.cpu_name #null: unnamed CPU, or a row from before the column
        }
        for craft in crafts_query
    ]

    return jsonify({
        "status": "Success",
        **feed_fields(feed),
        "from": created_from.isoformat() if echo_window else None,
        "to": created_to.isoformat() if echo_window else None,
        "data": data
    })


@crafts_bp.route("/crafts/completed", methods=["GET"])
def get_completed_crafts():
    """Crafts that ended (finished or cancelled; the game can't tell) in the last `hours` hours, newest first."""
    hours, err = int_arg("hours", 1)
    if err:
        return err
    if not 1 <= hours <= MAX_COMPLETED_HOURS:
        return error_reply(f"Parameter 'hours' must be 1 to {MAX_COMPLETED_HOURS}.", 400)
    since = utc_now_naive() - timedelta(hours=hours)
    rows = CompletedCraft.query.filter(CompletedCraft.base_id == DEFAULT_BASE_ID, CompletedCraft.completed_at >= since)\
        .order_by(CompletedCraft.completed_at.desc(), CompletedCraft.id.desc()).all()
    return jsonify({
        "status": "Success",
        "hours": hours,
        "data": [{"output_label": r.output_label, "item_key": r.item_key, "last_remaining_size": r.last_remaining_size,
                  "completed_at": iso_utc(r.completed_at)} for r in rows],
    })


UNCHANGED_FIRST_BLOCK = 20 #earlier posts read per round trip; doubles each time, up to the maximum
UNCHANGED_MAX_BLOCK = 200 #fewer round trips for a craft stuck for hours (a 3 h walk of ~180 posts: 20+40+80+160 = 4 blocks, was 5)


def unchanged_minutes(craft):
    """For each sub-item of this craft: how many minutes its amount has stayed the same, walking back through the
    earlier posts of the same craft (same label, posts at most 70 s apart). Returns {("pending"|"active", label): minutes}.
    Reads only (id, time) of the earlier posts and (label, size) of their sub-items, a block of posts at a time, and stops
    as soon as every sub-item has met a post where its amount differed (2026-12-17: it used to load every post of the last
    3 hours with all its sub-items as ORM rows, ~1.7 to 3.6 MB per call)."""
    def amounts(pairs):
        #two stacks with the same label in one craft are summed (labels are what the dashboard shows)
        totals = {}
        for label, size in pairs:
            totals[label] = totals.get(label, 0) + size
        return totals

    current = {"pending": amounts((p.pending_label, p.pending_size) for p in craft.pending),
               "active": amounts((a.active_label, a.active_size) for a in craft.active)}
    #(kind, label) -> its amount, while the walk back has not yet met a post where it differed
    open_items = {(kind, label): size for kind in ("pending", "active") for label, size in current[kind].items()}
    since = {key: craft.created_time for key in open_items}

    last_time, cursor, block = craft.created_time, craft.created_time, UNCHANGED_FIRST_BLOCK
    while open_items:
        #a strict "<" on the time continues after a block: rows left over at the same time are other CPUs in a post
        #already in the chain, which the walk skips anyway
        posts = db.session.query(Crafts.id, Crafts.created_time)\
            .filter(Crafts.final_label == craft.final_label,
                    Crafts.created_time < cursor,
                    Crafts.created_time >= craft.created_time - BLOCKER_LOOKBACK)\
            .order_by(Crafts.created_time.desc(), Crafts.id.desc()).limit(block).all()
        if not posts:
            break
        cursor = posts[-1].created_time
        chain, ended = [], False
        for post_id, post_time in posts:
            if post_time >= last_time:
                continue #another CPU on the same label in the same post
            if last_time - post_time > CHAIN_GAP:
                ended = True
                break
            chain.append((post_id, post_time))
            last_time = post_time
        if chain:
            ids = [post_id for post_id, _ in chain]
            earlier = {post_id: {"pending": [], "active": []} for post_id in ids}
            for post_id, label, size in db.session.query(PendingItems.craft_id, PendingItems.pending_label, PendingItems.pending_size)\
                    .filter(PendingItems.craft_id.in_(ids)):
                earlier[post_id]["pending"].append((label, size))
            for post_id, label, size in db.session.query(ActiveItems.craft_id, ActiveItems.active_label, ActiveItems.active_size)\
                    .filter(ActiveItems.craft_id.in_(ids)):
                earlier[post_id]["active"].append((label, size))
            for post_id, post_time in chain:
                totals = {kind: amounts(earlier[post_id][kind]) for kind in ("pending", "active")}
                for key in list(open_items):
                    kind, label = key
                    if totals[kind].get(label) != open_items[key]:
                        del open_items[key] #its walk ends here
                    else:
                        since[key] = post_time
        if ended or len(posts) < block:
            break
        block = min(block * 2, UNCHANGED_MAX_BLOCK)

    result = {}
    for kind in ("pending", "active"):
        for label in current[kind]:
            #rounded, not floored: posts come every ~60 s give or take, so 5 stuck posts can span 299 s; flooring
            #would show 4 minutes and the blocker (minutes >= threshold) would never be flagged
            result[(kind, label)] = round((craft.created_time - since[(kind, label)]).total_seconds() / 60)
    return result


@crafts_bp.route("/api/crafts/<int:crafts_id>", methods=["GET"])
def get_crafts_detail(crafts_id):
    #ids above the Integer range can't exist (and SQLite would raise on them), so they are simply unknown
    craft = db.session.get(Crafts, crafts_id) if crafts_id <= MAX_INT32 else None
    if craft is None:
        #unknown id, or a craft already deleted by the 14-day cleanup: JSON 404 instead of a 500 page
        return error_reply("Unknown craft id.", 404)

    minutes = unchanged_minutes(craft)
    stuck = (craft.stuck_count or 0) >= STUCK_THRESHOLD

    #"Waiting on X" (owner decision 2026-12-07, option a): when the craft is stuck, the likely blocker is the item in a
    #machine (active) whose amount has stayed the same the longest; pending items only if nothing active qualifies.
    blockers = set()
    if stuck:
        for kind in ("active", "pending"):
            candidates = {label: m for (k, label), m in minutes.items() if k == kind and m >= STUCK_THRESHOLD}
            if candidates:
                longest = max(candidates.values())
                blockers = {(kind, label) for label, m in candidates.items() if m == longest}
                break

    def sub_items(items, kind, label_attr, size_attr):
        out = []
        for item in items:
            label = getattr(item, label_attr)
            out.append({"label": label, "size": getattr(item, size_attr), "item_key": item.item_key,
                        "unchanged_minutes": minutes.get((kind, label), 0), "unchanged": (kind, label) in blockers})
        return out

    return jsonify({
        "craft_id": craft.id,
        "output_label": craft.final_label,
        "item_key": craft.item_key,
        "stuck_count": craft.stuck_count,
        "stuck": stuck,
        "stuck_threshold": STUCK_THRESHOLD,
        "cpu_name": craft.cpu_name,
        "active": sub_items(craft.active, "active", "active_label", "active_size"),
        "pending": sub_items(craft.pending, "pending", "pending_label", "pending_size"),
    })
