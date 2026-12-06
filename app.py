from flask import Flask, request, jsonify, Response, stream_with_context
from flask_cors import CORS
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func, delete, insert
import os
import hmac
import hashlib
from functools import wraps
from datetime import datetime, UTC, timedelta
from time import sleep, perf_counter

CUTOFF_TIME = 14 #days

#Inventory upload limits (see docs/design-v2.md section 4)
DEFAULT_BASE_ID = 1 #only one base exists today; kept as a column so a second one never needs a migration
MAX_CHUNK_ITEMS = 1000
MAX_NAME_LEN = 255   #item name and label; the columns below must be at least this long
MAX_TAG_LEN = 100000
MAX_INT32 = 2**31 - 1 #Postgres Integer limit; ids, counts, seq, page must stay inside it
MAX_PAGE = 100000
DROP_GUARD_RATIO = 0.5 #refuse a commit whose in-stock count fell below this fraction of the current one
MAX_PAGE_SIZE = 200

#Shared secret that the in-game script must send in the X-API-Key header to be allowed to write.
#Set it as an environment variable on the host, never in the code.
UPDATE_API_KEY = (os.getenv("UPDATE_API_KEY") or "").strip()

app = Flask(__name__)
CORS(app)
app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL")
#Reject request bodies over 2 MB (a 500-item chunk is only ~50-100 KB)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
db = SQLAlchemy(app)

data = {}

#db structure
class Crafts(db.Model):
    __tablename__ = "crafts"

    id = db.Column(db.Integer, primary_key=True)
    final_label = db.Column(db.String(255), nullable=False)
    remaining_size = db.Column(db.Integer, nullable=False)
    stuck_count = db.Column(db.Integer, default=0)
    created_time = db.Column(db.DateTime, default=func.now(), nullable=False)
    batch_id = db.Column(db.Integer, default=None)

    pending = db.relationship("PendingItems", back_populates="crafts", cascade="all, delete-orphan")
    active = db.relationship("ActiveItems", back_populates="crafts", cascade="all, delete-orphan")


class PendingItems(db.Model):
    __tablename__ = "pending_items"

    id = db.Column(db.Integer, primary_key=True)
    pending_label = db.Column(db.String(255), nullable=False)
    pending_size = db.Column(db.Integer, nullable=False)
    created_time = db.Column(db.DateTime, default=func.now(), nullable=False)

    craft_id = db.Column(db.Integer, db.ForeignKey("crafts.id", ondelete="CASCADE"), nullable=False)

    crafts = db.relationship("Crafts", back_populates="pending")

    
class ActiveItems(db.Model):
    __tablename__ = "active_items"

    id = db.Column(db.Integer, primary_key=True)
    active_label = db.Column(db.String(255), nullable=False)
    active_size = db.Column(db.Integer, nullable=False)
    created_time = db.Column(db.DateTime, default=func.now(), nullable=False)

    craft_id = db.Column(db.Integer, db.ForeignKey("crafts.id", ondelete="CASCADE"), nullable=False)

    crafts = db.relationship("Crafts", back_populates="active")


class InventorySnapshot(db.Model):
    __tablename__ = "inventory_snapshots"
    #SQLite would otherwise reuse the id of a deleted snapshot, so a stale script could hit a new upload. (Postgres never reuses ids; this is ignored there.)
    __table_args__ = {"sqlite_autoincrement": True}

    id = db.Column(db.Integer, primary_key=True)
    base_id = db.Column(db.Integer, nullable=False, default=DEFAULT_BASE_ID)
    started_at = db.Column(db.DateTime, nullable=False)  #naive UTC
    committed_at = db.Column(db.DateTime, default=None)  #null = still uploading
    item_count = db.Column(db.Integer, default=0)
    is_current = db.Column(db.Boolean, nullable=False, default=False)


class InventoryItem(db.Model):
    __tablename__ = "inventory_items"

    #BigInteger: ~1.9M new ids a day would overflow a 32-bit id in a few years. SQLite only auto-numbers a plain INTEGER key, hence the variant.
    id = db.Column(db.BigInteger().with_variant(db.Integer, "sqlite"), primary_key=True)
    base_id = db.Column(db.Integer, nullable=False, default=DEFAULT_BASE_ID)
    snapshot_id = db.Column(db.Integer, db.ForeignKey("inventory_snapshots.id", ondelete="CASCADE"), nullable=False, index=True)
    seq = db.Column(db.Integer, nullable=False)  #which chunk this row came from, so a re-sent chunk can replace its rows
    item_key = db.Column(db.String(320), nullable=False)  #name (255) + ':' + damage (11) + ':' + 12 hex = 280 at most
    name = db.Column(db.String(MAX_NAME_LEN), nullable=False)
    damage = db.Column(db.Integer, nullable=False)
    tag = db.Column(db.Text)  #base64 NBT as sent by the script, never decoded here
    label = db.Column(db.String(MAX_NAME_LEN), nullable=False)
    size = db.Column(db.BigInteger, nullable=False)  #amounts already exceed 141 million
    craftable = db.Column(db.Boolean, nullable=False, default=False)
    #'item' or 'fluid' (fluid sizes are in mB). Added 2026-12-06; the live table got it with
    #ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS kind VARCHAR(8) NOT NULL DEFAULT 'item'
    kind = db.Column(db.String(8), nullable=False, default="item", server_default="item")


with app.app_context():
    db.create_all()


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
        if not UPDATE_API_KEY:
            return jsonify({"status":"Error", "message":"Server has no UPDATE_API_KEY configured."}), 503

        provided_key = request.headers.get("X-API-Key", "").strip()
        #compare_digest takes the same time whether the key is nearly right or completely wrong
        if not hmac.compare_digest(provided_key.encode("utf-8"), UPDATE_API_KEY.encode("utf-8")):
            return jsonify({"status":"Error", "message":"Missing or invalid API key."}), 401

        return view(*args, **kwargs)
    return wrapper


def error_reply(message, status_code, **extra):
    return jsonify({"status":"Error", "message":message, **extra}), status_code


#Older Werkzeug versions only enforce MAX_CONTENT_LENGTH while parsing forms, not JSON, so check the declared size ourselves.
@app.before_request
def reject_oversized_body():
    limit = app.config["MAX_CONTENT_LENGTH"]
    if request.content_length is not None and request.content_length > limit:
        return error_reply("Request body too large (limit 2 MB).", 413)


#Flask's own 413 page is HTML; the script and dashboard expect JSON.
@app.errorhandler(413)
def too_large(_error):
    return error_reply("Request body too large (limit 2 MB).", 413)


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


ITEM_KINDS = ("item", "fluid")


def make_item_key(name, damage, tag, kind="item"):
    #items are "name:damage"; fluids are "fluid:name". An item key can never look like a fluid key,
    #because its second part is always an integer.
    base = f"fluid:{name}" if kind == "fluid" else f"{name}:{damage}"
    if not tag:
        return base
    #only the first 12 hex chars: enough to tell NBT variants apart, short enough to keep keys readable
    return f"{base}:" + hashlib.sha1(tag.encode("utf-8")).hexdigest()[:12]


def clean_item(raw, seq):
    """Validate one item from a chunk. Returns (row_dict, None) or (None, error_message)."""
    if not isinstance(raw, dict):
        return None, "each item must be an object"

    name, label, tag = raw.get("name"), raw.get("label"), raw.get("tag")
    damage, size, craftable = to_int(raw.get("damage")), to_int(raw.get("size")), raw.get("craftable")
    kind = raw.get("kind", "item") #scripts from before fluids send no kind
    if kind not in ITEM_KINDS:
        return None, "item 'kind' must be 'item' or 'fluid'"
    if kind == "fluid":
        damage = 0 #fluids have no damage value; whatever was sent is ignored

    if not isinstance(name, str) or not name or len(name) > MAX_NAME_LEN or "\x00" in name:
        return None, "item 'name' must be a non-empty string up to 255 characters"
    if not isinstance(label, str) or len(label) > MAX_NAME_LEN or "\x00" in label:
        return None, "item 'label' must be a string up to 255 characters"
    if damage is None or not -2**31 <= damage < 2**31:
        return None, "item 'damage' must be an integer"
    if size is None or not 0 <= size <= 2**63 - 1:
        return None, "item 'size' must be an integer from 0 up"
    if not isinstance(craftable, bool):
        return None, "item 'craftable' must be true or false"
    if tag is not None and (not isinstance(tag, str) or len(tag) > MAX_TAG_LEN or "\x00" in tag):
        return None, "item 'tag' must be a base64 string or null"

    tag = tag or None #an empty string means "no tag" too
    return {
        "base_id": DEFAULT_BASE_ID, "seq": seq,
        "item_key": make_item_key(name, damage, tag, kind),
        "name": name, "damage": damage, "tag": tag, "label": label, "size": size, "craftable": craftable, "kind": kind,
    }, None


def read_json_object():
    """Parse the body as a JSON object. Returns (dict, None) or (None, error response)."""
    body = request.get_json(silent=True) #silent: bad JSON gives None instead of raising
    if not isinstance(body, dict):
        return None, error_reply("Body must be a JSON object.", 400)
    return body, None


def find_open_snapshot(body):
    """Look up the snapshot named in the body. Returns (snapshot, None) or (None, error response)."""
    snapshot_id = to_small_id(body.get("snapshot_id"))
    if snapshot_id is None:
        return None, error_reply("'snapshot_id' must be an integer from 0 to 2147483647.", 400)

    snapshot = db.session.get(InventorySnapshot, snapshot_id)
    if snapshot is None or snapshot.base_id != DEFAULT_BASE_ID:
        #discarded snapshots are deleted, so they look the same as ones that never existed
        return None, error_reply("Unknown or discarded snapshot_id.", 404)
    if snapshot.committed_at is not None:
        return None, error_reply("Snapshot is already committed.", 409, reason="already_committed")
    return snapshot, None



#Checks the /update-crafts body before anything is written, so bad input gives a 400 instead of a 500.
def check_cpu_list(data):
    """Returns an error message, or None if the body is fine."""
    if not isinstance(data, list):
        return "Body must be a JSON list of CPU objects."

    def good_item(entry):
        return (isinstance(entry, dict) and isinstance(entry.get("label"), str) and len(entry["label"]) <= 255
                and to_int(entry.get("size")) is not None and abs(to_int(entry["size"])) <= MAX_INT32)

    for position, cpu in enumerate(data):
        if not isinstance(cpu, dict):
            return f"Entry {position} must be an object."
        #only busy CPUs with a craft are read by the code below, so only those need the full check
        if cpu.get("isBusy") != True or cpu.get("finalOutput") is None:
            continue
        if not good_item(cpu["finalOutput"]):
            return f"Entry {position}: 'finalOutput' needs a string 'label' and an integer 'size'."
        for key in ("pendingItems", "activeItems"):
            items = cpu.get(key)
            if items == {}:
                #some Lua JSON libraries write an empty table as {}; the old code accepted it, so keep doing so
                items = cpu[key] = []
            if not isinstance(items, list) or not all(good_item(i) for i in items):
                return f"Entry {position}: '{key}' must be a list of objects with a string 'label' and an integer 'size'."
    return None


#APIs
@app.route("/update-crafts", methods=["POST"])
@require_write_key
def update_crafts():
    data = request.get_json(silent=True)
    if data == {}:
        data = [] #some Lua JSON libraries write an empty table as {}
    problem = check_cpu_list(data)
    if problem:
        return error_reply(problem, 400)

    cpus = [cpu for cpu in data if cpu.get("isBusy")==True]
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

    return jsonify({"status":"Success", "message":"Received data."})


@app.route("/get-crafts", methods=["GET"])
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


@app.route("/api/crafts/<int:crafts_id>", methods=["GET"])
def get_crafts_detail(crafts_id):
    craft = Crafts.query.get(crafts_id) #get the row based on the primary key value
    data = {}

    data["active"] = [{"label":active_item.active_label, "size": active_item.active_size} for active_item in craft.active]
    data["pending"] = [{"label":pending_item.pending_label, "size": pending_item.pending_size} for pending_item in craft.pending]

    return jsonify(data)


#Inventory upload: begin -> chunk (repeat) -> commit. Nothing is visible to readers until commit.
@app.route("/inventory/begin", methods=["POST"])
@require_write_key
def inventory_begin():
    #Only one upload at a time: anything still uncommitted is abandoned (this also covers the 15-minute stale rule).
    open_ids = db.session.query(InventorySnapshot.id)\
        .filter(InventorySnapshot.base_id == DEFAULT_BASE_ID, InventorySnapshot.committed_at.is_(None))
    open_ids = [row[0] for row in open_ids]
    if open_ids:
        #delete rows explicitly: SQLite ignores ON DELETE CASCADE unless told otherwise
        db.session.execute(delete(InventoryItem).where(InventoryItem.snapshot_id.in_(open_ids)))
        db.session.execute(delete(InventorySnapshot).where(InventorySnapshot.id.in_(open_ids)))

    snapshot = InventorySnapshot(base_id=DEFAULT_BASE_ID, started_at=utc_now_naive(), is_current=False)
    db.session.add(snapshot)
    db.session.commit()

    return jsonify({"status":"Success", "message":"Snapshot started.", "snapshot_id": snapshot.id})


@app.route("/inventory/chunk", methods=["POST"])
@require_write_key
def inventory_chunk():
    started = perf_counter()
    body, err = read_json_object()
    if err:
        return err

    snapshot, err = find_open_snapshot(body)
    if err:
        return err

    seq = to_small_id(body.get("seq"))
    if seq is None:
        return error_reply("'seq' must be an integer from 0 to 2147483647.", 400)

    items = body.get("items")
    if not isinstance(items, list):
        return error_reply("'items' must be a list.", 400)
    if len(items) > MAX_CHUNK_ITEMS:
        return error_reply(f"A chunk can hold at most {MAX_CHUNK_ITEMS} items.", 400)

    #validate everything first, so a bad item never leaves a half-written chunk
    rows = []
    for position, raw in enumerate(items):
        row, problem = clean_item(raw, seq)
        if problem:
            return error_reply(f"items[{position}]: {problem}", 400)
        row["snapshot_id"] = snapshot.id
        rows.append(row)

    #same seq again = a retry, so the old rows of that chunk are replaced (one transaction)
    db.session.execute(delete(InventoryItem).where(InventoryItem.snapshot_id == snapshot.id, InventoryItem.seq == seq))
    if rows:
        db.session.execute(insert(InventoryItem), rows)
    db.session.commit()

    #server_ms = time spent inside this handler (parse, checks, database), so the script can tell it apart from network time
    return jsonify({"status":"Success", "message":"Chunk stored.", "seq": seq, "items": len(rows),
                    "server_ms": round((perf_counter() - started) * 1000)})


@app.route("/inventory/commit", methods=["POST"])
@require_write_key
def inventory_commit():
    body, err = read_json_object()
    if err:
        return err

    snapshot, err = find_open_snapshot(body)
    if err:
        return err

    chunks, expected_items = to_small_id(body.get("chunks")), to_small_id(body.get("items"))
    if chunks is None or expected_items is None:
        return error_reply("'chunks' and 'items' must be integers from 0 to 2147483647.", 400)

    force = body.get("force", False)
    if not isinstance(force, bool):
        return error_reply("'force' must be true or false.", 400)

    #every chunk 0..chunks-1 must be there, and the row total must match what the script says it sent
    seqs = {row[0] for row in db.session.query(InventoryItem.seq).filter_by(snapshot_id=snapshot.id).distinct()}
    missing = [n for n in range(chunks) if n not in seqs]
    if missing or len(seqs) != chunks:
        return error_reply(f"Chunks do not match: expected 0..{chunks - 1}, missing {missing[:10]}, extra {sorted(seqs - set(range(chunks)))[:10]}.", 400)

    item_count = InventoryItem.query.filter_by(snapshot_id=snapshot.id).count()
    if item_count != expected_items:
        return error_reply(f"Item count mismatch: server has {item_count}, commit says {expected_items}.", 400)
    if item_count == 0:
        return error_reply("Refusing to commit an empty snapshot.", 400)

    in_stock_count = InventoryItem.query.filter(InventoryItem.snapshot_id == snapshot.id, InventoryItem.size > 0).count()

    #Server-side bad-read guard (design 4.3). No current snapshot = first ever upload = always accepted.
    previous = InventorySnapshot.query.filter_by(base_id=DEFAULT_BASE_ID, is_current=True).first()
    if previous is not None and not force:
        previous_in_stock = InventoryItem.query.filter(InventoryItem.snapshot_id == previous.id, InventoryItem.size > 0).count()
        if in_stock_count < previous_in_stock * DROP_GUARD_RATIO:
            #the snapshot stays open, so the script can send the same commit again with force=true
            #HTTP 200 on purpose: OpenComputers' internet library may hide the body of a 4xx reply, and the script must be able to read this one.
            return jsonify({"status":"Refused", "reason":"drop_guard",
                            "message":f"In-stock count dropped from {previous_in_stock} to {in_stock_count} (more than 50%). Send force=true to accept.",
                            "previous_in_stock_count":previous_in_stock, "in_stock_count":in_stock_count})

    #Swap in one transaction. The previous snapshot's rows are kept until the NEXT commit, so a reader that already
    #picked it as "current" can still finish its count and page query. Anything older than that is deleted now.
    keep_ids = [previous.id] if previous is not None else []
    old_ids = [row[0] for row in db.session.query(InventorySnapshot.id).filter(
        InventorySnapshot.base_id == DEFAULT_BASE_ID, InventorySnapshot.committed_at.isnot(None), InventorySnapshot.id.notin_(keep_ids))]
    if old_ids:
        db.session.execute(delete(InventoryItem).where(InventoryItem.snapshot_id.in_(old_ids)))
        db.session.execute(delete(InventorySnapshot).where(InventorySnapshot.id.in_(old_ids)))
    if previous is not None:
        previous.is_current = False
    snapshot.committed_at = utc_now_naive()
    snapshot.item_count = item_count
    snapshot.is_current = True
    db.session.commit()

    return jsonify({"status":"Success", "message":"Snapshot committed.", "snapshot_id": snapshot.id,
                    "item_count": item_count, "in_stock_count": in_stock_count})


#Inventory reads (public)
def int_arg(name, default):
    """Read an integer query parameter. Returns (value, None) or (None, error response)."""
    raw = request.args.get(name)
    if raw is None:
        return default, None
    try:
        return int(raw), None
    except ValueError:
        return None, error_reply(f"Parameter '{name}' must be an integer.", 400)


def list_inventory(only_craftable, include_empty_arg_allowed):
    page, err = int_arg("page", 1)
    if err:
        return err
    page_size, err = int_arg("page_size", 50)
    if err:
        return err
    if not 1 <= page <= MAX_PAGE or page_size < 1:
        return error_reply(f"'page' must be 1 to {MAX_PAGE} and 'page_size' must be 1 or more.", 400)
    page_size = min(page_size, MAX_PAGE_SIZE)

    sort = request.args.get("sort", "label")
    if sort not in ("label", "size"):
        return error_reply("Parameter 'sort' must be 'label' or 'size'.", 400)
    #names read A-Z, amounts read biggest first, so each gets the natural default direction
    order = request.args.get("order", "asc" if sort == "label" else "desc")
    if order not in ("asc", "desc"):
        return error_reply("Parameter 'order' must be 'asc' or 'desc'.", 400)

    include_empty = only_craftable #craftable-but-empty rows are the point of /craftables
    if include_empty_arg_allowed and request.args.get("include_empty") is not None:
        try:
            include_empty = boolean_mapper(request.args.get("include_empty"), True, False)
        except ValueError:
            return error_reply("Parameter 'include_empty' must be one of ['true','1'] or ['false','0'] (case insensitive).", 400)

    if "\x00" in (request.args.get("search") or ""):
        return error_reply("Parameter 'search' must not contain NUL characters.", 400) #Postgres refuses them

    kind = request.args.get("kind")
    if kind is not None and kind not in ITEM_KINDS:
        return error_reply("Parameter 'kind' must be 'item' or 'fluid'.", 400)

    current = InventorySnapshot.query.filter_by(base_id=DEFAULT_BASE_ID, is_current=True).first()
    reply = {"status":"Success", "updated_at": None, "total": 0, "page": page, "page_size": page_size, "items": []}
    if current is None:
        return jsonify(reply)
    reply["updated_at"] = current.committed_at.replace(tzinfo=UTC).isoformat()

    filters = [InventoryItem.snapshot_id == current.id]
    if only_craftable:
        filters.append(InventoryItem.craftable.is_(True))
    if not include_empty:
        filters.append(InventoryItem.size > 0)
    if kind is not None:
        filters.append(InventoryItem.kind == kind)

    search = (request.args.get("search") or "").strip()
    if search:
        #escape LIKE wildcards so searching for "50%" or "a_b" matches literally. '!' is the escape character
        #because a backslash is treated differently by different database settings.
        escaped = search.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        pattern = f"%{escaped}%"
        filters.append(InventoryItem.label.ilike(pattern, escape="!") | InventoryItem.name.ilike(pattern, escape="!"))

    sort_column = func.lower(InventoryItem.label) if sort == "label" else InventoryItem.size
    direction = sort_column.desc() if order == "desc" else sort_column.asc()

    query = InventoryItem.query.filter(*filters)
    reply["total"] = query.count()
    #id as the last sort key keeps paging stable when labels or sizes repeat
    rows = query.order_by(direction, InventoryItem.id).offset((page - 1) * page_size).limit(page_size).all()
    reply["items"] = [
        {"item_key": r.item_key, "name": r.name, "damage": r.damage, "label": r.label, "size": r.size, "craftable": r.craftable,
         "kind": r.kind}
        for r in rows
    ]
    return jsonify(reply)


@app.route("/inventory", methods=["GET"])
def get_inventory():
    return list_inventory(only_craftable=False, include_empty_arg_allowed=True)


@app.route("/craftables", methods=["GET"])
def get_craftables():
    return list_inventory(only_craftable=True, include_empty_arg_allowed=False)


if __name__ == "__main__":
    app.run(debug=True)