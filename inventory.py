from flask import Blueprint, request, jsonify, current_app
from sqlalchemy import func, delete, insert, update, select, case, exists, literal, BigInteger, DateTime, Integer
from sqlalchemy.orm import aliased
import hashlib
import re
from datetime import UTC, timedelta
from time import perf_counter

from extensions import db
from models import (InventorySnapshot, InventoryItem, InventoryHistory, InventoryLastKnown, InventoryTotalsHistory,
                    DEFAULT_BASE_ID, MAX_NAME_LEN)
from common import (require_write_key, error_reply, to_int, to_small_id, boolean_mapper, utc_now_naive, read_json_object, int_arg,
                    env_int, env_float, MAX_INT64)

inventory_bp = Blueprint("inventory", __name__)

#Inventory upload limits (see docs/design-v2.md section 4)
MAX_CHUNK_ITEMS = 1000
MAX_TAG_LEN = 100000
MAX_PAGE = 100000
DROP_GUARD_RATIO = 0.5 #refuse a commit whose in-stock count fell below this fraction of the current one
MAX_PAGE_SIZE = 1000


ITEM_KINDS = ("item", "fluid")
HISTORY_DAYS = 7 #design-v2 5b: hourly, changes only, kept 7 days
HISTORY_MIN_RATIO = 0.9 #a commit whose in-stock count fell over 10% since the last one is not used as the hour's point
CHANGE_HOURS = (1, 24, 168) #change windows offered by GET /inventory?change_hours=
SPARKLINE_HOURS = 24 #each drop carries its last 24 hours of points
MANY_KEYS = 500 #above this many keys, amounts at a past moment are read in one grouped pass instead of per key

#Significant drop (design-v2 5b; owner 2026-12-08: compared on hourly points, not the live snapshot, so a short read can't
#raise false alerts). Settings are Render environment variables.
DROP_RATIO = env_float("DROP_ALERT_RATIO", 0.25, 0.01, 1.0)                   #a fall of at least this fraction...
DROP_BASIS_POINTS = round(DROP_RATIO * 10000) #...compared in whole numbers, so amounts beyond float precision stay exact
#...since the point that many clock hours earlier. At most 167: totals rows are kept 7 days, so a point exactly 168 clock
#hours back may already be pruned, and drops would then come and go with the minutes the points drift by.
DROP_WINDOW_HOURS = min(env_int("DROP_ALERT_WINDOW_HOURS", 1, 1), 24 * HISTORY_DAYS - 1)
DROP_MIN_ITEM = env_int("DROP_ALERT_MIN_ITEM", 64, 1)      #...from at least one stack (items)
DROP_MIN_FLUID = env_int("DROP_ALERT_MIN_FLUID", 16000, 1) #...or 16 buckets (fluids, mB). Also the floor for /inventory changes.

FORMAT_CODE = re.compile("§.?", re.S) #Minecraft formatting codes: the section sign and the character after it


def plain_text(label):
    """The label without formatting codes, for search and A-Z sort ("§5Infinity" -> "Infinity")."""
    return FORMAT_CODE.sub("", label) or None #a label of only codes keeps its raw form (coalesce falls back to it)


def min_size(kind):
    return DROP_MIN_FLUID if kind == "fluid" else DROP_MIN_ITEM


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
        "name": name, "damage": damage, "tag": tag, "label": label, "plain_label": plain_text(label), "size": size,
        "craftable": craftable, "kind": kind,
    }, None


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


#Inventory upload: begin -> chunk (repeat) -> commit. Nothing is visible to readers until commit.
@inventory_bp.route("/inventory/begin", methods=["POST"])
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


@inventory_bp.route("/inventory/chunk", methods=["POST"])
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


def hour_of(t):
    return t.replace(minute=0, second=0, microsecond=0)


def iso_utc(t):
    return t.replace(tzinfo=UTC).isoformat()


def record_history(snapshot_id, now):
    """Inventory history (B3, design-v2 5b). Runs inside the commit transaction, but only on the first commit of a new
    UTC hour (uploads come every ~5 minutes). Writes a history row for every key whose amount differs from its last
    known one (a key never seen counts as 0, so craftable-only entries at 0 add nothing), a 0 for keys that vanished,
    and one totals row. Returns True if it wrote this hour's point."""
    last_totals = InventoryTotalsHistory.query.filter_by(base_id=DEFAULT_BASE_ID)\
        .order_by(InventoryTotalsHistory.t.desc()).first()
    if last_totals is not None and hour_of(last_totals.t) >= hour_of(now):
        return False

    #The diff runs in the database (2026-12-17: loading both tables into Python cost ~1.6 MB of egress per hour). Keys that
    #appear once in the snapshot (nearly all) are diffed with INSERT ... SELECT / UPDATE; the few keys that appear on more
    #than one row (NBT duplicates) are summed here, because a SQL SUM of several huge amounts overflows SQLite's int64.
    I, K, H = InventoryItem, InventoryLastKnown, InventoryHistory
    in_snapshot = I.snapshot_id == snapshot_id
    single = select(I.item_key).where(in_snapshot).group_by(I.item_key).having(func.count() == 1)
    stamp, base = literal(now, DateTime()), literal(DEFAULT_BASE_ID, Integer())

    dup_keys = [row[0] for row in db.session.query(I.item_key).filter(in_snapshot).group_by(I.item_key).having(func.count() > 1)]
    dup_current, dup_meta = {}, {}
    for part in in_parts(dup_keys):
        for key, label, kind, size in db.session.query(I.item_key, I.label, I.kind, I.size).filter(
                in_snapshot, I.item_key.in_(part)).order_by(I.id):
            dup_current[key] = min(dup_current.get(key, 0) + size, 2**63 - 1) #summed (capped to BIGINT)
            dup_meta[key] = (label, kind)
    dup_last = {}
    for part in in_parts(dup_keys):
        dup_last.update({row.item_key: row for row in InventoryLastKnown.query.filter(
            InventoryLastKnown.base_id == DEFAULT_BASE_ID, InventoryLastKnown.item_key.in_(part))})
    dup_points = []
    for key, size in dup_current.items():
        row, (label, kind) = dup_last.get(key), dup_meta[key]
        if row is None:
            if size != 0:
                dup_points.append({"base_id": DEFAULT_BASE_ID, "item_key": key, "t": now, "size": size})
                db.session.add(InventoryLastKnown(base_id=DEFAULT_BASE_ID, item_key=key, label=label, kind=kind, size=size, t=now))
            continue
        if size != row.size:
            dup_points.append({"base_id": DEFAULT_BASE_ID, "item_key": key, "t": now, "size": size})
            row.size, row.t = size, now
        row.label, row.kind = label, kind #labels can change between game versions; keep the newest
    if dup_points:
        db.session.execute(insert(InventoryHistory), dup_points)
    db.session.flush() #the statements below read inventory_last_known, and leave the keys above alone

    not_known = ~exists().where(K.base_id == DEFAULT_BASE_ID, K.item_key == I.item_key)
    #1. a key never seen counts as 0, so it is a point (and a last-known row) only when it has an amount
    new_keys = [in_snapshot, I.size != 0, I.item_key.in_(single), not_known]
    db.session.execute(insert(H).from_select(["base_id", "item_key", "t", "size"],
                                             select(base, I.item_key, stamp, I.size).where(*new_keys)))
    #2. a known key whose amount moved
    db.session.execute(insert(H).from_select(
        ["base_id", "item_key", "t", "size"],
        select(base, I.item_key, stamp, I.size).join(K, (K.base_id == DEFAULT_BASE_ID) & (K.item_key == I.item_key))
        .where(in_snapshot, I.item_key.in_(single), I.size != K.size)))
    #3. a key that vanished (in last-known with an amount, no row at all in this snapshot) is a 0.
    #NOT EXISTS (Postgres: Hash Anti Join), not NOT IN: with a small work_mem a NOT IN SubPlan stops being hashed and
    #rescans the snapshot per row. Measured 2026-12-19, 7,300 keys (300 vanished):
    #Postgres 17 (local Docker): work_mem 4MB NOT IN 3.6 ms / NOT EXISTS 3.8 ms; work_mem 64kB NOT IN 3,542 ms / NOT EXISTS 6.7 ms.
    #SQLite (tests only): NOT IN 0.03 s / NOT EXISTS 5.7 s (a correlated lookup per row, no index on item_key), fine at test sizes.
    #Production is Postgres, so NOT EXISTS wins; do not 'fix' it back for SQLite.
    gone = [K.base_id == DEFAULT_BASE_ID, K.size != 0, ~exists().where(in_snapshot, I.item_key == K.item_key)]
    db.session.execute(insert(H).from_select(["base_id", "item_key", "t", "size"],
                                             select(base, K.item_key, stamp, literal(0, BigInteger())).where(*gone)))
    #the history points are written; now bring inventory_last_known up to date (UPDATE ... FROM = a join, not a subquery per row)
    db.session.execute(insert(K).from_select(["base_id", "item_key", "label", "kind", "size", "t"],
                                             select(base, I.item_key, I.label, I.kind, I.size, stamp).where(*new_keys)))
    joined = [K.base_id == DEFAULT_BASE_ID, K.item_key == I.item_key, in_snapshot, I.item_key.in_(single)]
    db.session.execute(update(K).where(*joined, K.size != I.size).values(size=I.size, t=now)
                       .execution_options(synchronize_session=False))
    db.session.execute(update(K).where(*joined, (K.label != I.label) | (K.kind != I.kind)).values(label=I.label, kind=I.kind)
                       .execution_options(synchronize_session=False)) #keep the newest label
    db.session.execute(update(K).where(*gone).values(size=0, t=now).execution_options(synchronize_session=False))

    in_stock = dict(db.session.query(I.kind, func.count()).filter(in_snapshot, I.size > 0, I.item_key.in_(single)).group_by(I.kind).all())
    for key, size in dup_current.items():
        if size > 0:
            in_stock[dup_meta[key][1]] = in_stock.get(dup_meta[key][1], 0) + 1
    craftables = db.session.query(func.count(func.distinct(I.item_key))).filter(in_snapshot, I.craftable.is_(True)).scalar()

    db.session.add(InventoryTotalsHistory(
        base_id=DEFAULT_BASE_ID, t=now, craftables=craftables,
        items_in_stock=in_stock.get("item", 0), fluids_in_stock=in_stock.get("fluid", 0)))
    db.session.flush()
    prune_history(now)
    return True


def prune_history(now):
    """Delete history older than 7 days, except each key's newest row from before the cutoff (the chart's baseline).
    Keys at 0 for over 7 days are forgotten entirely (if one comes back it starts again like a new key)."""
    cutoff = now - timedelta(days=HISTORY_DAYS)
    newer = aliased(InventoryHistory)
    has_newer_baseline = db.session.query(newer.id).filter(
        newer.base_id == InventoryHistory.base_id, newer.item_key == InventoryHistory.item_key,
        newer.t > InventoryHistory.t, newer.t <= cutoff).exists()
    db.session.execute(delete(InventoryHistory).where(InventoryHistory.t < cutoff, has_newer_baseline)
                       .execution_options(synchronize_session=False))
    gone = [row[0] for row in db.session.query(InventoryLastKnown.item_key).filter(
        InventoryLastKnown.base_id == DEFAULT_BASE_ID, InventoryLastKnown.size == 0, InventoryLastKnown.t < cutoff)]
    for i in range(0, len(gone), 500):
        part = gone[i:i + 500]
        db.session.execute(delete(InventoryHistory).where(InventoryHistory.base_id == DEFAULT_BASE_ID, InventoryHistory.item_key.in_(part)))
        db.session.execute(delete(InventoryLastKnown).where(InventoryLastKnown.base_id == DEFAULT_BASE_ID, InventoryLastKnown.item_key.in_(part)))
    db.session.execute(delete(InventoryTotalsHistory).where(InventoryTotalsHistory.t < cutoff))


@inventory_bp.route("/inventory/commit", methods=["POST"])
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
    previous_in_stock = None
    if previous is not None:
        previous_in_stock = InventoryItem.query.filter(InventoryItem.snapshot_id == previous.id, InventoryItem.size > 0).count()
    if previous is not None and not force:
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
    #History (B3). A doubtful read (forced past the drop guard, or over 10% fewer items in stock than the last commit)
    #is not used as the hour's point: the next commit, 5 minutes later, gets the chance instead.
    history_written, history_error = False, None
    doubtful = force or (previous_in_stock is not None and in_stock_count < previous_in_stock * HISTORY_MIN_RATIO)
    if not doubtful:
        #In a savepoint, so a history failure (database full, timeout) rolls back only the history and the inventory
        #still goes live. Nothing was written for the hour, so the next commit simply tries again.
        started = perf_counter()
        try:
            with db.session.begin_nested():
                history_written = record_history(snapshot.id, snapshot.committed_at)
        except Exception as exc:
            history_error = type(exc).__name__
            current_app.logger.exception("inventory history failed; snapshot committed without it")
        if history_written:
            #warning level: Flask drops info by default, and this once-an-hour line is how a slow history write gets noticed
            current_app.logger.warning("inventory history: hourly point written in %d ms", round((perf_counter() - started) * 1000))
    db.session.commit()

    reply = {"status":"Success", "message":"Snapshot committed.", "snapshot_id": snapshot.id,
             "item_count": item_count, "in_stock_count": in_stock_count, "history_written": history_written}
    if history_error:
        reply["history_error"] = history_error
    return jsonify(reply)


#History reads (B4): amounts at a past moment, from the changes-only hourly points
def in_parts(values, size=500):
    values = list(values)
    return [values[i:i + size] for i in range(0, len(values), size)]


def known_rows(keys=None, changed_after=None):
    """inventory_last_known rows (each key's amount at the latest hourly point), optionally only some keys,
    or only keys whose amount changed after a moment."""
    k = InventoryLastKnown
    #plain rows, not ORM objects: this can be every key (~7k), and loading objects costs several times more
    #`at`, not `t`: a SQLAlchemy Row's .t is its tuple form
    query = db.session.query(k.item_key, k.label, k.kind, k.size, k.t.label("at")).filter(k.base_id == DEFAULT_BASE_ID)
    if changed_after is not None:
        query = query.filter(k.t > changed_after)
    if keys is None:
        return query.all()
    return [row for part in in_parts(keys) for row in query.filter(k.item_key.in_(part))]


def sizes_as_of(moment, known, many=None):
    """{item_key: amount at `moment`} for the given last-known rows: the key's newest hourly point at or before it.
    A key whose last change is at or before the moment still has that amount, so only keys that changed since are looked
    up in inventory_history. A key with no point that early (newer than the moment, or history not that old) is left out.
    `many`: the count of changed keys from which the single grouped pass is used (default MANY_KEYS)."""
    sizes, changed = {}, []
    for row in known:
        if row.at <= moment:
            sizes[row.item_key] = row.size
        else:
            changed.append(row.item_key)
    h, newer = InventoryHistory, aliased(InventoryHistory)
    if len(changed) > (MANY_KEYS if many is None else many):
        #many keys (a 24 h or 7 d window touches most of them): one grouped pass over the history is far cheaper than
        #thousands of per-key lookups (measured 2026-12-08: 7,300 keys, 8 days of points: ~0.9 s down to ~0.1 s)
        #only the wanted keys are asked for (in parts, filtered in SQL), so the reply holds nothing else
        for part in in_parts(changed):
            newest = db.session.query(h.item_key.label("key"), func.max(h.t).label("t")).filter(
                h.base_id == DEFAULT_BASE_ID, h.item_key.in_(part), h.t <= moment).group_by(h.item_key).subquery()
            for key, size in db.session.query(h.item_key, h.size).join(newest, (h.item_key == newest.c.key) & (h.t == newest.c.t))\
                    .filter(h.base_id == DEFAULT_BASE_ID):
                sizes[key] = size
        return sizes
    for part in in_parts(changed):
        newest_t = select(func.max(newer.t)).where(newer.base_id == h.base_id, newer.item_key == h.item_key,
                                                   newer.t <= moment).correlate(h).scalar_subquery()
        for key, size in db.session.query(h.item_key, h.size).filter(h.base_id == DEFAULT_BASE_ID, h.item_key.in_(part),
                                                                       h.t == newest_t):
            sizes[key] = size
    return sizes


def change_of(before, after, kind):
    """{before, pct} or None when the earlier amount is unknown or below the drop minimum (the % would be noise)."""
    if before is None or before < min_size(kind):
        return None
    return {"before": before, "pct": round((after - before) * 100 / before, 1)}


def history_since():
    first = db.session.query(func.min(InventoryTotalsHistory.t)).filter(InventoryTotalsHistory.base_id == DEFAULT_BASE_ID).scalar()
    return iso_utc(first) if first is not None else None


#Inventory reads (public)
MAX_KEYS = 500    #POST /inventory/query: most item_keys one request may ask for
MAX_EXCLUDE = 2000 #...and most it may leave out
KEY_LEN = InventoryItem.item_key.type.length


def params_int(params, name, default):
    """Like int_arg, but reads from a params mapping (GET: request.args, all strings). Returns (value, None) or (None, error)."""
    raw = params.get(name)
    if raw is None:
        return default, None
    try:
        return int(raw), None
    except (ValueError, TypeError):
        return None, error_reply(f"Parameter '{name}' must be an integer.", 400)


SPARKLINE_MANY_KEYS = 100 #above this many changed keys sizes_as_of takes its grouped pass (500 keys: ~0.13 s against ~0.78 s per-key, local Postgres, 2026-12-08)
SPARKLINE_CACHE_SETS = 8 #key sets kept
_sparkline_cache = {"entries": {}} #(latest id, latest t, frozenset(keys)) -> (points, until); replaced whole, never edited in place


def sparkline_points(keys):
    """({item_key: last-24-hours hourly points}, end time) for every key asked for, in request order. Same shape and window as
    each drop's `points`: the first point is the amount at the window start (when the key had one), then changes only.
    A key with no history at all gets []. A key first seen inside the window gets {t: window start, size: 0} first, but only
    when the history itself reaches back to the window start (record_history counts a never-seen key as 0); on a younger
    history the earlier amount is unknown, so no start point. Bulk lookups only, never one query per key.
    The window ends at the latest hourly totals point; with no history yet every key gets [] and the end is None.
    Cached per (latest point, key set): the answer only changes when a new hourly point lands.
    The returned point lists are the cached ones: callers must not edit them (copy first), or later replies change."""
    latest = latest_totals()
    if latest is None or not keys:
        return {key: [] for key in keys}, iso_utc(latest.t) if latest is not None else None
    cache_key = (latest.id, latest.t, frozenset(keys))
    entry = _sparkline_cache["entries"].get(cache_key)
    if entry is not None:
        return {key: entry[0][key] for key in keys}, entry[1]

    since = latest.t - timedelta(hours=SPARKLINE_HOURS)
    points = {key: [] for key in keys}
    start = sizes_as_of(since, known_rows(keys=list(points)), many=SPARKLINE_MANY_KEYS)
    for key, size in start.items():
        points[key].append({"t": iso_utc(since), "size": size})
    for part in in_parts(points):
        for key, t, size in db.session.query(InventoryHistory.item_key, InventoryHistory.t, InventoryHistory.size).filter(
                InventoryHistory.base_id == DEFAULT_BASE_ID, InventoryHistory.item_key.in_(part),
                InventoryHistory.t > since, InventoryHistory.t <= latest.t).order_by(InventoryHistory.t):
            points[key].append({"t": iso_utc(t), "size": size})
    oldest = db.session.query(func.min(InventoryTotalsHistory.t)).filter(InventoryTotalsHistory.base_id == DEFAULT_BASE_ID).scalar()
    if oldest is not None and oldest <= since: #the history covers the whole window, so a key with no start amount began at 0
        for key, rows in points.items():
            if rows and key not in start:
                rows.insert(0, {"t": iso_utc(since), "size": 0})
    value = (points, iso_utc(latest.t))
    #a point that landed while this ran may be mixed in: serve it, but don't cache it under the old key
    still_latest = latest_totals()
    if still_latest is not None and still_latest.id == latest.id:
        entries = dict(_sparkline_cache["entries"])
        entries[cache_key] = value
        while len(entries) > SPARKLINE_CACHE_SETS:
            del entries[next(iter(entries))] #oldest inserted
        _sparkline_cache["entries"] = entries
    return value


def list_inventory(params, only_craftable, include_empty_arg_allowed, keys=None, exclude=None, sparkline=False, keys_only=False):
    """The shared read behind GET /inventory, GET /craftables and POST /inventory/query. `params` maps parameter names to
    strings (request.args, or the POST body after query_inventory turned numbers and bools into their string forms).
    `keys`: only these item_keys (include_empty then defaults to true, and the reply lists `missing`). `exclude`: these
    item_keys are left out before total and paging. `sparkline` (needs keys): page 1 also carries `points` and `points_until`
    for every requested key, whatever the paging, sort and filters; later pages leave them out.
    `keys_only`: no items; the reply is {status, updated_at, total, matched_keys} where matched_keys are all distinct item_keys
    matching the filters (not paged). `total` counts ROWS (e.g. NBT variants), not distinct keys, so it can be
    larger than len(matched_keys). Needs a non-empty `keys`, so it can never dump the whole snapshot."""
    page, err = params_int(params, "page", 1)
    if err:
        return err
    page_size, err = params_int(params, "page_size", 50)
    if err:
        return err
    if not 1 <= page <= MAX_PAGE or page_size < 1:
        return error_reply(f"'page' must be 1 to {MAX_PAGE} and 'page_size' must be 1 or more.", 400)
    page_size = min(page_size, MAX_PAGE_SIZE)

    change_hours = params.get("change_hours")
    if change_hours is not None:
        if change_hours not in tuple(str(h) for h in CHANGE_HOURS):
            return error_reply("Parameter 'change_hours' must be 1, 24 or 168.", 400)
        change_hours = int(change_hours)

    sort = params.get("sort", "label")
    if sort not in ("label", "size", "change"):
        return error_reply("Parameter 'sort' must be 'label', 'size' or 'change'.", 400)
    if sort == "change" and change_hours is None:
        return error_reply("Parameter 'sort=change' needs 'change_hours' (1, 24 or 168).", 400)
    #names read A-Z, amounts read biggest first, changes read biggest fall first: each gets its natural default direction
    order = params.get("order", "desc" if sort == "size" else "asc")
    if order not in ("asc", "desc"):
        return error_reply("Parameter 'order' must be 'asc' or 'desc'.", 400)

    include_empty = only_craftable or keys is not None #craftable-but-empty rows are the point of /craftables; a favorite at 0 must show
    if include_empty_arg_allowed and params.get("include_empty") is not None:
        try:
            include_empty = boolean_mapper(params.get("include_empty"), True, False)
        except ValueError:
            return error_reply("Parameter 'include_empty' must be one of ['true','1'] or ['false','0'] (case insensitive).", 400)

    search = params.get("search")
    if search is not None and not isinstance(search, str):
        return error_reply("Parameter 'search' must be a string.", 400)
    if "\x00" in (search or ""):
        return error_reply("Parameter 'search' must not contain NUL characters.", 400) #Postgres refuses them
    if search and not valid_utf8(search):
        return error_reply("Parameter 'search' must be valid UTF-8 text.", 400)

    kind = params.get("kind")
    if kind is not None and kind not in ITEM_KINDS:
        return error_reply("Parameter 'kind' must be 'item' or 'fluid'.", 400)

    current = InventorySnapshot.query.filter_by(base_id=DEFAULT_BASE_ID, is_current=True).first()
    reply = {"status":"Success", "updated_at": None, "total": 0, "page": page, "page_size": page_size, "items": []}
    if keys is not None:
        reply["missing"] = list(keys) #nothing is in stock when there is no snapshot, so every key is missing
    if keys_only:
        reply = {"status":"Success", "updated_at": None, "total": 0, "matched_keys": []}
    def finish():
        if sparkline and page == 1: #the points cover every requested key, so one page carries them; later pages skip the work
            reply["points"], reply["points_until"] = sparkline_points(keys)
        return jsonify(reply)

    if current is None:
        return finish()
    reply["updated_at"] = current.committed_at.replace(tzinfo=UTC).isoformat()

    filters = [InventoryItem.snapshot_id == current.id]
    if only_craftable:
        filters.append(InventoryItem.craftable.is_(True))
    if not include_empty:
        filters.append(InventoryItem.size > 0)
    if kind is not None:
        filters.append(InventoryItem.kind == kind)
    if keys is not None:
        filters.append(InventoryItem.item_key.in_(keys)) #at most MAX_KEYS
    if exclude:
        filters.append(InventoryItem.item_key.notin_(exclude)) #at most MAX_EXCLUDE (2000) bound parameters in one statement

    display_label = func.coalesce(InventoryItem.plain_label, InventoryItem.label)
    search = (search or "").strip()
    if search:
        #escape LIKE wildcards so searching for "50%" or "a_b" matches literally. '!' is the escape character
        #because a backslash is treated differently by different database settings.
        escaped = search.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        pattern = f"%{escaped}%"
        #formatting codes are ignored ("\u00a75Infinity" is found by "infinity"); rows from before B4 have no plain_label yet
        filters.append(display_label.ilike(pattern, escape="!") | InventoryItem.name.ilike(pattern, escape="!"))

    query = InventoryItem.query.filter(*filters)
    reply["total"] = query.count()
    if keys_only:
        reply["matched_keys"] = [row[0] for row in query.with_entities(InventoryItem.item_key).distinct().order_by(InventoryItem.item_key)]
        return finish()
    if keys is not None: #independent of kind, search and include_empty: has the key a row in this snapshot at all?
        present = {row[0] for row in db.session.query(InventoryItem.item_key).filter(
            InventoryItem.snapshot_id == current.id, InventoryItem.item_key.in_(keys)).distinct()}
        reply["missing"] = [key for key in keys if key not in present]
    offset = (page - 1) * page_size
    changes = None
    if sort == "change":
        #every matching row needs its change before one page can be cut, so this sorts in Python (a few thousand rows)
        listed = query.with_entities(InventoryItem.id, InventoryItem.item_key, InventoryItem.kind).all()
        changes = snapshot_changes(current.id, change_hours)
        def change_sort_key(row):
            change = changes[row.item_key]
            if change is None:
                return (1, 0, row.id) #no comparable change: always last, whatever the order
            return (0, change["pct"] if order == "asc" else -change["pct"], row.id)
        page_ids = [row.id for row in sorted(listed, key=change_sort_key)[offset:offset + page_size]]
        by_id = {row.id: row for row in InventoryItem.query.filter(InventoryItem.id.in_(page_ids))} if page_ids else {}
        rows = [by_id[i] for i in page_ids]
    else:
        sort_column = func.lower(display_label) if sort == "label" else InventoryItem.size
        direction = sort_column.desc() if order == "desc" else sort_column.asc()
        #amounts mix units (items are counts, fluids mB), so a size sort lists items first, then fluids, and never
        #compares a count with millibuckets (as the approved mockup does)
        groups = [case((InventoryItem.kind == "item", 0), else_=1)] if sort == "size" else []
        #id as the last sort key keeps paging stable when labels or sizes repeat
        rows = query.order_by(*groups, direction, InventoryItem.id).offset(offset).limit(page_size).all()
    reply["items"] = [
        {"item_key": r.item_key, "name": r.name, "damage": r.damage, "label": r.label, "size": r.size, "craftable": r.craftable,
         "kind": r.kind}
        for r in rows
    ]
    if change_hours is not None:
        if changes is None: #only this page's keys are looked up; the full pass is for sort=change
            changes = changes_for_keys(current.id, change_hours, [r.item_key for r in rows])
        reply["change_hours"] = change_hours
        reply["history_since"] = history_since() #changes can't reach back before the first hourly point
        reply["changes"] = {r.item_key: changes[r.item_key] for r in rows}
    return finish()


#hours -> ((snapshot id, hourly point used), {item_key: change}); each value replaced in one assignment
_changes_cache = {}
PAGE_CHANGES_SETS = 8 #key sets kept in _changes_cache (under tuple keys; the full passes use the hour counts)


def changes_point(hours):
    """The hourly totals point `hours` back, whose amounts the live ones are compared with (None: history not that old)."""
    return db.session.query(func.max(InventoryTotalsHistory.t)).filter(
        InventoryTotalsHistory.base_id == DEFAULT_BASE_ID, InventoryTotalsHistory.t <= utc_now_naive() - timedelta(hours=hours)).scalar()


def changes_for_keys(snapshot_id, hours, keys):
    """snapshot_changes for just these keys, without the pass over every key (2026-12-17: a 30-key Watched poll read ~1.7 MB
    from the database for it). Same values: the live amount is the sum over the key's rows in the snapshot (whether or not
    they are on the page), the earlier one comes from the key's last-known row and history. Uses the full pass's cache when it
    is current. Every key must be in the snapshot."""
    keys = list(dict.fromkeys(keys))
    point = changes_point(hours)
    entry = _changes_cache.get(hours)
    if entry is not None and entry[0] == (snapshot_id, point):
        return {key: entry[1][key] for key in keys}
    page_key = ("keys", hours, tuple(keys)) #a page asked for again (a poll) is answered without the database, until the snapshot or point moves
    cached = _changes_cache.get(page_key)
    if cached is not None and cached[0] == (snapshot_id, point):
        return cached[1]
    kinds, now_amounts = {}, {}
    for part in in_parts(keys):
        for key, kind, size in db.session.query(InventoryItem.item_key, InventoryItem.kind, InventoryItem.size).filter(
                InventoryItem.snapshot_id == snapshot_id, InventoryItem.item_key.in_(part)):
            kinds[key] = kind
            now_amounts[key] = min(now_amounts.get(key, 0) + size, MAX_INT64)
    before = sizes_as_of(point, known_rows(keys=keys)) if point is not None else {}
    value = {key: change_of(before.get(key), now_amounts[key], kinds[key]) for key in keys}
    #list(...) copies the keys in one step: other gunicorn threads insert into this dict, and iterating it directly could raise
    #"dictionary changed size during iteration" (a 500)
    page_entries = [k for k in list(_changes_cache) if isinstance(k, tuple)]
    for old_key in page_entries[:max(0, len(page_entries) - PAGE_CHANGES_SETS + 1)]:
        _changes_cache.pop(old_key, None) #oldest inserted
    _changes_cache[page_key] = ((snapshot_id, point), value)
    return value


def snapshot_changes(snapshot_id, hours):
    """{item_key: {before, pct} or None} for every key in the snapshot: its live amount (summed over its rows) against its
    amount at the newest hourly point at least `hours` old (so effectively hours to hours+1 ago).
    Cached until a new snapshot is committed (~5 min) or the window moves past another hourly point, so a public reader
    can't make every request redo the full pass (review 2026-12-08). Only sort=change needs every key; pages use changes_for_keys."""
    point = changes_point(hours)
    cache_key = (snapshot_id, point)
    entry = _changes_cache.get(hours)
    if entry is not None and entry[0] == cache_key:
        return entry[1]
    kinds, now_amounts = {}, {}
    for key, kind, size in db.session.query(InventoryItem.item_key, InventoryItem.kind, InventoryItem.size).filter(
            InventoryItem.snapshot_id == snapshot_id):
        kinds[key] = kind
        now_amounts[key] = min(now_amounts.get(key, 0) + size, MAX_INT64)
    #every history row sits at an hourly point, so the amount at `point` is the amount `hours` ago
    before = sizes_as_of(point, known_rows()) if point is not None else {}
    changes = {key: change_of(before.get(key), now_amounts[key], kind) for key, kind in kinds.items()}
    _changes_cache[hours] = (cache_key, changes)
    return changes


@inventory_bp.route("/inventory", methods=["GET"])
def get_inventory():
    return list_inventory(request.args, only_craftable=False, include_empty_arg_allowed=True)


@inventory_bp.route("/craftables", methods=["GET"])
def get_craftables():
    return list_inventory(request.args, only_craftable=True, include_empty_arg_allowed=False)


def valid_utf8(text):
    """False for a lone UTF-16 surrogate (JSON "\\ud800"): it parses, but the database driver cannot encode it."""
    try:
        text.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def key_list(body, name, limit):
    """The body's list of item_keys, de-duplicated in request order. Returns (list or None if absent, None) or (None, error)."""
    raw = body.get(name)
    if raw is None:
        return None, None
    if not isinstance(raw, list):
        return None, error_reply(f"'{name}' must be a list of item_key strings.", 400)
    if len(raw) > limit:
        return None, error_reply(f"'{name}' can hold at most {limit} item_keys.", 400)
    for position, key in enumerate(raw):
        if not isinstance(key, str) or not key or len(key) > KEY_LEN or "\x00" in key or not valid_utf8(key):
            return None, error_reply(f"{name}[{position}] must be a non-empty string up to {KEY_LEN} characters, valid UTF-8 text, without NUL.", 400)
    return list(dict.fromkeys(raw)), None


@inventory_bp.route("/inventory/query", methods=["POST"])
def query_inventory():
    """GET /inventory with the filters in a JSON body, plus `keys` (only these item_keys) and `exclude` (leave these out).
    A POST so that hundreds of keys fit (a GET request line is limited to about 4 KB). Public, like the GET.
    `sparkline: true` (needs `keys`) adds `points` and `points_until` to page 1 of the reply."""
    body, err = read_json_object()
    if err:
        return err
    keys, err = key_list(body, "keys", MAX_KEYS)
    if err:
        return err
    exclude, err = key_list(body, "exclude", MAX_EXCLUDE)
    if err:
        return err
    sparkline = body.get("sparkline")
    if sparkline is None: #null counts as absent
        sparkline = False
    if not isinstance(sparkline, bool):
        return error_reply("'sparkline' must be true or false.", 400)
    keys_only = body.get("keys_only")
    if keys_only is None: #null counts as absent
        keys_only = False
    if not isinstance(keys_only, bool):
        return error_reply("'keys_only' must be true or false.", 400)
    if keys_only and not keys:
        return error_reply("'keys_only' needs a non-empty 'keys' list.", 400)
    if keys_only and sparkline:
        return error_reply("'keys_only' cannot be combined with 'sparkline'.", 400)
    if sparkline and keys is None:
        return error_reply("'sparkline' needs 'keys': the points are for the listed item_keys only.", 400)

    params = {}
    for name in ("page", "page_size", "change_hours", "sort", "order", "include_empty", "kind", "search"):
        value = body.get(name)
        if value is None: #null counts as absent
            continue
        if name in ("page", "page_size", "change_hours") and not isinstance(value, bool):
            value = to_int(value) if isinstance(value, (int, float)) else value #JSON number -> its string form below
            value = str(value) if value is not None else "?" #a fractional number: not an integer
        elif name == "include_empty" and isinstance(value, bool):
            value = "true" if value else "false"
        elif name in ("page", "page_size", "change_hours"):
            value = "?" #a JSON bool is not a number
        params[name] = value
    return list_inventory(params, only_craftable=False, include_empty_arg_allowed=True, keys=keys, exclude=exclude, sparkline=sparkline, keys_only=keys_only)


def history_days():
    days, err = int_arg("days", HISTORY_DAYS)
    if err:
        return None, err
    if not 1 <= days <= HISTORY_DAYS:
        return None, error_reply(f"Parameter 'days' must be 1 to {HISTORY_DAYS}.", 400)
    return days, None


@inventory_bp.route("/inventory/history", methods=["GET"])
def get_item_history():
    """One key's hourly points, changes only. The first point is the amount at the start of the window (when the key
    already had one), so the chart can hold each value until the next point."""
    days, err = history_days()
    if err:
        return err
    item_key = request.args.get("item_key")
    if not item_key or len(item_key) > 320 or "\x00" in item_key:
        return error_reply("Parameter 'item_key' is required (up to 320 characters).", 400)
    known = db.session.get(InventoryLastKnown, (DEFAULT_BASE_ID, item_key))
    if known is None:
        return error_reply("No history for this item_key.", 404)

    since = utc_now_naive() - timedelta(days=days)
    base = InventoryHistory.query.filter(InventoryHistory.base_id == DEFAULT_BASE_ID, InventoryHistory.item_key == item_key,
                                         InventoryHistory.t < since).order_by(InventoryHistory.t.desc()).first()
    rows = InventoryHistory.query.filter(InventoryHistory.base_id == DEFAULT_BASE_ID, InventoryHistory.item_key == item_key,
                                         InventoryHistory.t >= since).order_by(InventoryHistory.t).all()
    points = ([{"t": iso_utc(since), "size": base.size}] if base is not None else []) + \
             [{"t": iso_utc(r.t), "size": r.size} for r in rows]
    return jsonify({"status": "Success", "item_key": item_key, "label": known.label, "kind": known.kind,
                    "days": days, "points": points})


@inventory_bp.route("/inventory/totals-history", methods=["GET"])
def get_totals_history():
    days, err = history_days()
    if err:
        return err
    since = utc_now_naive() - timedelta(days=days)
    rows = InventoryTotalsHistory.query.filter(InventoryTotalsHistory.base_id == DEFAULT_BASE_ID, InventoryTotalsHistory.t >= since)\
        .order_by(InventoryTotalsHistory.t).all()
    return jsonify({"status": "Success", "days": days, "points": [
        {"t": iso_utc(r.t), "items_in_stock": r.items_in_stock, "fluids_in_stock": r.fluids_in_stock, "craftables": r.craftables}
        for r in rows]})


#One tuple (key, value), replaced in a single assignment: a reader on another thread never pairs a new key with an old value
_drops_cache = {"entry": None}


def latest_totals():
    return InventoryTotalsHistory.query.filter_by(base_id=DEFAULT_BASE_ID).order_by(InventoryTotalsHistory.t.desc()).first()


def compute_drops():
    """Significant drops (design-v2 5b), on hourly points only: each key's amount at the latest hourly point against its
    amount at the newest point from DROP_WINDOW_HOURS clock hours earlier or before (with the default 1, the 01:xx point is
    compared with the 00:xx one). Returns (before_at, after_at, drops).
    The answer only changes when a new hourly point lands, so it is cached per pair of points (per worker process)."""
    latest = latest_totals()
    if latest is None:
        return None, None, []
    #By clock hour, not by exact age: points drift a few seconds around the hour (live 2026-12-08: 00:01:08 then 01:01:07),
    #and "at least 1 h older" then skipped the previous hour's point, making the window about 2 h.
    ref = InventoryTotalsHistory.query.filter(InventoryTotalsHistory.base_id == DEFAULT_BASE_ID,
                                              InventoryTotalsHistory.t < hour_of(latest.t) - timedelta(hours=DROP_WINDOW_HOURS - 1))\
        .order_by(InventoryTotalsHistory.t.desc()).first()
    if ref is None:
        return None, iso_utc(latest.t), [] #history not old enough yet
    cache_key = (latest.id, latest.t, ref.id, ref.t)
    entry = _drops_cache["entry"]
    if entry is not None and entry[0] == cache_key:
        return entry[1]

    #inventory_last_known holds every key's amount at the latest point; only keys that changed since ref can have dropped
    changed = known_rows(changed_after=ref.t)
    before = sizes_as_of(ref.t, changed)
    dropped = []
    for row in changed:
        was = before.get(row.item_key)
        if was is None or was < min_size(row.kind) or row.size * 10000 > was * (10000 - DROP_BASIS_POINTS):
            continue
        dropped.append(row)

    #each drop's last 24 hours of points (same shape as /inventory/history), so the page needs one request
    since = latest.t - timedelta(hours=SPARKLINE_HOURS)
    start = sizes_as_of(since, dropped)
    points = {row.item_key: ([{"t": iso_utc(since), "size": start[row.item_key]}] if row.item_key in start else [])
              for row in dropped}
    for part in in_parts(points):
        for key, t, size in db.session.query(InventoryHistory.item_key, InventoryHistory.t, InventoryHistory.size).filter(
                InventoryHistory.base_id == DEFAULT_BASE_ID, InventoryHistory.item_key.in_(part),
                InventoryHistory.t > since).order_by(InventoryHistory.t):
            points[key].append({"t": iso_utc(t), "size": size})

    drops = [{"item_key": row.item_key, "label": row.label, "kind": row.kind, "before": before[row.item_key],
              "after": row.size, "pct_change": round((row.size - before[row.item_key]) * 100 / before[row.item_key], 1),
              "before_at": iso_utc(ref.t), "after_at": iso_utc(latest.t), "points": points[row.item_key]}
             for row in dropped]
    drops.sort(key=lambda d: (d["pct_change"], d["label"].lower(), d["item_key"])) #biggest fall first
    value = (iso_utc(ref.t), iso_utc(latest.t), drops)
    #an hourly point that landed while this ran may be mixed into the answer: serve it, but don't cache it under the old key
    still_latest = latest_totals()
    if still_latest is not None and still_latest.id == latest.id:
        _drops_cache["entry"] = (cache_key, value)
    return value


@inventory_bp.route("/inventory/drops", methods=["GET"])
def get_drops():
    before_at, after_at, drops = compute_drops()
    return jsonify({"status": "Success", "ratio": DROP_RATIO, "window_hours": DROP_WINDOW_HOURS,
                    "min_item": DROP_MIN_ITEM, "min_fluid": DROP_MIN_FLUID,
                    "before_at": before_at, "after_at": after_at, "data": drops})
