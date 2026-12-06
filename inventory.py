from flask import Blueprint, request, jsonify
from sqlalchemy import func, delete, insert
import hashlib
from datetime import UTC
from time import perf_counter

from extensions import db
from models import InventorySnapshot, InventoryItem, DEFAULT_BASE_ID, MAX_NAME_LEN
from common import require_write_key, error_reply, to_int, to_small_id, boolean_mapper, utc_now_naive, read_json_object, int_arg

inventory_bp = Blueprint("inventory", __name__)

#Inventory upload limits (see docs/design-v2.md section 4)
MAX_CHUNK_ITEMS = 1000
MAX_TAG_LEN = 100000
MAX_PAGE = 100000
DROP_GUARD_RATIO = 0.5 #refuse a commit whose in-stock count fell below this fraction of the current one
MAX_PAGE_SIZE = 200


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
