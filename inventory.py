from flask import Blueprint, request, jsonify, current_app
from sqlalchemy import func, delete, insert
from sqlalchemy.orm import aliased
import hashlib
from datetime import UTC, timedelta
from time import perf_counter

from extensions import db
from models import (InventorySnapshot, InventoryItem, InventoryHistory, InventoryLastKnown, InventoryTotalsHistory,
                    DEFAULT_BASE_ID, MAX_NAME_LEN)
from common import require_write_key, error_reply, to_int, to_small_id, boolean_mapper, utc_now_naive, read_json_object, int_arg

inventory_bp = Blueprint("inventory", __name__)

#Inventory upload limits (see docs/design-v2.md section 4)
MAX_CHUNK_ITEMS = 1000
MAX_TAG_LEN = 100000
MAX_PAGE = 100000
DROP_GUARD_RATIO = 0.5 #refuse a commit whose in-stock count fell below this fraction of the current one
MAX_PAGE_SIZE = 200


ITEM_KINDS = ("item", "fluid")
HISTORY_DAYS = 7 #design-v2 5b: hourly, changes only, kept 7 days
HISTORY_MIN_RATIO = 0.9 #a commit whose in-stock count fell over 10% since the last one is not used as the hour's point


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

    current, meta, craftable_keys = {}, {}, set()
    rows = db.session.query(InventoryItem.item_key, InventoryItem.label, InventoryItem.kind, InventoryItem.size,
                            InventoryItem.craftable).filter(InventoryItem.snapshot_id == snapshot_id)
    for key, label, kind, size, craftable in rows:
        current[key] = min(current.get(key, 0) + size, 2**63 - 1) #the same key twice in one snapshot is summed (capped to BIGINT)
        meta[key] = (label, kind)
        if craftable:
            craftable_keys.add(key)

    last = {row.item_key: row for row in InventoryLastKnown.query.filter_by(base_id=DEFAULT_BASE_ID)}
    new_points = []
    for key, size in current.items():
        row = last.get(key)
        label, kind = meta[key]
        if row is None:
            if size != 0:
                new_points.append({"base_id": DEFAULT_BASE_ID, "item_key": key, "t": now, "size": size})
                db.session.add(InventoryLastKnown(base_id=DEFAULT_BASE_ID, item_key=key, label=label, kind=kind, size=size, t=now))
            continue
        if size != row.size:
            new_points.append({"base_id": DEFAULT_BASE_ID, "item_key": key, "t": now, "size": size})
            row.size, row.t = size, now
        row.label, row.kind = label, kind #labels can change between game versions; keep the newest
    for key, row in last.items():
        if key not in current and row.size != 0:
            new_points.append({"base_id": DEFAULT_BASE_ID, "item_key": key, "t": now, "size": 0})
            row.size, row.t = 0, now
    if new_points:
        db.session.execute(insert(InventoryHistory), new_points)

    db.session.add(InventoryTotalsHistory(
        base_id=DEFAULT_BASE_ID, t=now, craftables=len(craftable_keys),
        items_in_stock=sum(1 for k, v in current.items() if v > 0 and meta[k][1] == "item"),
        fluids_in_stock=sum(1 for k, v in current.items() if v > 0 and meta[k][1] == "fluid")))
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


#Inventory reads (public)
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


@inventory_bp.route("/inventory", methods=["GET"])
def get_inventory():
    return list_inventory(only_craftable=False, include_empty_arg_allowed=True)


@inventory_bp.route("/craftables", methods=["GET"])
def get_craftables():
    return list_inventory(only_craftable=True, include_empty_arg_allowed=False)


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
