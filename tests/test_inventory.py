"""Tests for the phase 1 inventory endpoints. Run: python tests/test_inventory.py

Uses a throwaway SQLite file and a dummy API key; never touches the real database.
SQLite differs from Postgres in timezones, FK cascades and string collation (see report notes).

Postgres mode: set TEST_DATABASE_URL to a throwaway local Postgres, e.g. the Docker container from
docs/testing.md: postgresql+psycopg://postgres:localtest@127.0.0.1:55432/gtnh_test?connect_timeout=5
The app's tables (crafts, pending_items, active_items, inventory_*) are DROPPED and recreated at the start.
Guards, all checked before anything is dropped:
- the URL must be postgresql on localhost / 127.0.0.1 / ::1, with only harmless query parameters
  (libpq would honour ?host= or ?hostaddr= over the URL's host);
- PGHOST/PGHOSTADDR/PGSERVICE must not be set (libpq reads them too);
- once connected, the database must be named gtnh_test and must have no 'auth' schema (every Supabase
  database has one), which also catches a localhost port tunnelled to a remote server.
"""
import datetime
import os
import sys
import tempfile

# app.py needs Python 3.11's datetime.UTC; patch it for the local 3.8
datetime.UTC = datetime.timezone.utc

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
ALLOWED_QUERY_KEYS = {"connect_timeout", "sslmode", "application_name"}
TEST_DB_NAME = "gtnh_test"
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()
if TEST_DATABASE_URL:
    from sqlalchemy.engine import make_url
    try:
        _url = make_url(TEST_DATABASE_URL)
    except Exception:
        sys.exit("Refusing TEST_DATABASE_URL: not a valid database URL.")
    #guard in code, not by convention: refuse anything that could reach a database other than a local one
    _problems = []
    if not _url.drivername.lower().startswith("postgresql"):
        _problems.append("not a postgresql URL")
    if (_url.host or "").lower() not in LOCAL_HOSTS:
        _problems.append(f"host {_url.host!r} is not local")
    if _url.database != TEST_DB_NAME:
        _problems.append(f"database must be {TEST_DB_NAME!r}")
    _bad_keys = sorted(set(k.lower() for k in _url.query) - ALLOWED_QUERY_KEYS)
    if _bad_keys:
        _problems.append(f"query parameters not allowed: {_bad_keys}")
    _bad_env = [v for v in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE") if os.environ.get(v)]
    if _bad_env:
        _problems.append(f"unset these environment variables first: {_bad_env}")
    if _problems:
        sys.exit("Refusing TEST_DATABASE_URL: " + "; ".join(_problems) + ".")
    #Last guard, on a real connection and BEFORE importing app (whose create_all() would already write):
    #right name, and not a Supabase database (they all have an 'auth' schema). Catches tunnels to remote servers.
    import sqlalchemy as _sa
    _engine = _sa.create_engine(_url)
    with _engine.connect() as _conn:
        _name, _auth = _conn.execute(_sa.text("SELECT current_database(), to_regnamespace('auth') IS NOT NULL")).one()
    _engine.dispose()
    if _name != TEST_DB_NAME or _auth:
        sys.exit(f"Refusing TEST_DATABASE_URL: connected database is {_name!r} (auth schema present: {_auth}).")
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
    ON_POSTGRES = True
else:
    TMP_DIR = tempfile.mkdtemp(prefix="gtnh_test_")
    os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(TMP_DIR, "test.db").replace("\\", "/")
    ON_POSTGRES = False
os.environ["UPDATE_API_KEY"] = "dummy-test-key"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import types  # noqa: E402
import app as app_module  # noqa: E402
import extensions, models, inventory  # noqa: E402
# the app is split into modules now; this namespace keeps the old appmod.<name> spellings below working
appmod = types.SimpleNamespace(
    app=app_module.app, db=extensions.db,
    Crafts=models.Crafts, InventoryItem=models.InventoryItem, InventorySnapshot=models.InventorySnapshot,
    MAX_NAME_LEN=models.MAX_NAME_LEN, make_item_key=inventory.make_item_key)

if ON_POSTGRES:
    #start from empty tables: a reused database may hold rows or an older schema from a previous run
    with appmod.app.app_context():
        appmod.db.drop_all()
        appmod.db.create_all()
print("Database:", "local Postgres" if ON_POSTGRES else "throwaway SQLite")

client = appmod.app.test_client()
H = {"X-API-Key": "dummy-test-key"}
failures = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(extra)) if (extra and not cond) else ""))
    if not cond:
        failures.append(name)


def item(name, size, craftable=False, label=None, damage=0, tag=None):
    return {"name": name, "damage": damage, "label": label or name, "size": size, "craftable": craftable, "tag": tag}


def post(path, body=None, headers=H, **kw):
    return client.post(path, json=body, headers=headers, **kw)


def begin():
    return post("/inventory/begin").get_json()["snapshot_id"]


def upload(items, chunk_size=3, force=False):
    """Full begin -> chunks -> commit. Returns the commit response."""
    sid = begin()
    chunks = [items[i:i + chunk_size] for i in range(0, len(items), chunk_size)]
    for n, c in enumerate(chunks):
        r = post("/inventory/chunk", {"snapshot_id": sid, "seq": n, "items": c})
        assert r.status_code == 200, r.get_json()
    body = {"snapshot_id": sid, "chunks": len(chunks), "items": len(items)}
    if force:
        body["force"] = True
    return post("/inventory/commit", body)


def reset_db():
    with appmod.app.app_context():
        appmod.db.session.query(appmod.InventoryItem).delete()
        appmod.db.session.query(appmod.InventorySnapshot).delete()
        appmod.db.session.commit()


def counts():
    with appmod.app.app_context():
        return (appmod.InventorySnapshot.query.count(), appmod.InventoryItem.query.count())


STOCK = [item("minecraft:stone", 9090779, label="Stone"),
         item("minecraft:dirt", 500, label="Dirt"),
         item("gregtech:gt.metaitem.01", 12, label="Copper Ingot", damage=11),
         item("gregtech:gt.metaitem.01", 7, label="Tin Ingot", damage=57),
         item("ae2:pattern", 0, craftable=True, label="Empty Craftable"),
         item("minecraft:iron_ingot", 4000, craftable=True, label="Iron Ingot")]

# ---------------------------------------------------------------- empty DB reads
for path in ["/inventory", "/craftables"]:
    r = client.get(path)
    j = r.get_json()
    check(f"empty DB {path} -> 200", r.status_code == 200, r.status_code)
    check(f"empty DB {path} updated_at null, no items", j["updated_at"] is None and j["items"] == [] and j["total"] == 0, j)

# ---------------------------------------------------------------- auth on all three write endpoints
for path in ["/inventory/begin", "/inventory/chunk", "/inventory/commit"]:
    r = post(path, {}, headers={})
    check(f"{path} no key -> 401", r.status_code == 401 and r.get_json()["status"] == "Error", r.status_code)
    r = post(path, {}, headers={"X-API-Key": "wrong"})
    check(f"{path} wrong key -> 401", r.status_code == 401, r.status_code)
check("401s created no snapshot", counts() == (0, 0), counts())

real_key = appmod.app.config["UPDATE_API_KEY"]
appmod.app.config["UPDATE_API_KEY"] = ""
for path in ["/inventory/begin", "/inventory/chunk", "/inventory/commit", "/update-crafts"]:
    r = post(path, {}, headers=H)
    check(f"{path} server key unset -> 503", r.status_code == 503, r.status_code)
appmod.app.config["UPDATE_API_KEY"] = real_key
check("503s created no snapshot", counts() == (0, 0), counts())

# ---------------------------------------------------------------- happy path
r = upload(STOCK)
j = r.get_json()
check("first upload commit -> 200", r.status_code == 200 and j["status"] == "Success", j)
check("commit reply counts", j.get("item_count") == 6 and j.get("in_stock_count") == 5, j)
first_snapshot = j["snapshot_id"]

r = client.get("/inventory?page_size=200")
j = r.get_json()
check("GET /inventory default hides empty rows", j["total"] == 5 and all(i["size"] > 0 for i in j["items"]), j["total"])
check("GET /inventory updated_at is ISO UTC", j["updated_at"] and j["updated_at"].endswith("+00:00"), j["updated_at"])
check("item fields", set(j["items"][0]) == {"item_key", "name", "damage", "label", "size", "craftable", "kind"}, j["items"][0])
check("rows sent without 'kind' (old script) are items", all(i["kind"] == "item" for i in j["items"]), j["items"][0])
check("default sort label asc (case-insensitive)", [i["label"] for i in j["items"]] == ["Copper Ingot", "Dirt", "Iron Ingot", "Stone", "Tin Ingot"], [i["label"] for i in j["items"]])
check("big size survives (bigint)", any(i["size"] == 9090779 for i in j["items"]))

# ---------------------------------------------------------------- GET options
j = client.get("/inventory?sort=size").get_json()
check("sort=size defaults to biggest first", j["items"][0]["label"] == "Stone", [i["label"] for i in j["items"]])
j = client.get("/inventory?sort=size&order=asc").get_json()
check("sort=size&order=asc", j["items"][0]["label"] == "Tin Ingot", [i["label"] for i in j["items"]])
j = client.get("/inventory?sort=label&order=desc").get_json()
check("sort=label&order=desc", j["items"][0]["label"] == "Tin Ingot")
j = client.get("/inventory?search=INGOT").get_json()
check("search case-insensitive on label", j["total"] == 3, j["total"])
j = client.get("/inventory?search=minecraft:dirt").get_json()
check("search matches name", j["total"] == 1 and j["items"][0]["label"] == "Dirt", j)
j = client.get("/inventory?search=%25").get_json()
check("search '%' is literal, not a wildcard", j["total"] == 0, j["total"])
j = client.get("/inventory?search=zzz").get_json()
check("search no match -> total 0", j["total"] == 0 and j["items"] == [])
j = client.get("/inventory?page_size=2&page=1").get_json()
j2 = client.get("/inventory?page_size=2&page=3").get_json()
check("paging page 1 has 2 of 5", len(j["items"]) == 2 and j["total"] == 5 and j["page_size"] == 2, j)
check("paging last page has 1", len(j2["items"]) == 1, j2)
check("paging past the end -> empty items", client.get("/inventory?page=99").get_json()["items"] == [])
check("page_size capped at 1000", client.get("/inventory?page_size=100000").get_json()["page_size"] == 1000)
j = client.get("/inventory?include_empty=true").get_json()
check("include_empty=true adds empty craftable row", j["total"] == 6, j["total"])
check("include_empty=0 hides it", client.get("/inventory?include_empty=0").get_json()["total"] == 5)
for q in ["page=0", "page=abc", "page_size=0", "page_size=-5", "sort=bogus", "order=up", "include_empty=maybe"]:
    r = client.get("/inventory?" + q)
    check(f"GET /inventory?{q} -> 400 JSON", r.status_code == 400 and r.get_json()["status"] == "Error", r.status_code)

# ---------------------------------------------------------------- /craftables
j = client.get("/craftables").get_json()
check("/craftables returns craftable rows incl. empty", j["total"] == 2 and {i["label"] for i in j["items"]} == {"Empty Craftable", "Iron Ingot"}, j)
check("/craftables search", client.get("/craftables?search=iron").get_json()["total"] == 1)
check("/craftables paging", len(client.get("/craftables?page_size=1").get_json()["items"]) == 1)
check("/craftables bad param -> 400", client.get("/craftables?sort=x").status_code == 400)

# ---------------------------------------------------------------- item_key with / without tag
reset_db()
upload([item("mod:thing", 5, damage=3), item("mod:thing", 6, damage=3, tag="QUJD"), item("mod:thing", 7, damage=3, tag="REVG"), item("mod:thing", 8, damage=3, tag="")])
keys = [i["item_key"] for i in client.get("/inventory?sort=size&order=asc").get_json()["items"]]
check("item_key without tag = name:damage", keys[0] == "mod:thing:3", keys)
import hashlib  # noqa: E402
check("item_key with tag = name:damage:sha1[:12]", keys[1] == "mod:thing:3:" + hashlib.sha1(b"QUJD").hexdigest()[:12], keys)
check("different tags -> different keys", keys[1] != keys[2], keys)
check("empty-string tag treated as no tag", keys[3] == "mod:thing:3", keys)
with appmod.app.app_context():
    check("tag stored as sent (not decoded)", appmod.InventoryItem.query.filter_by(size=6).one().tag == "QUJD")

# ---------------------------------------------------------------- seq retry replaces
reset_db()
sid = begin()
post("/inventory/chunk", {"snapshot_id": sid, "seq": 0, "items": [item("a:a", 1), item("a:b", 2)]})
r = post("/inventory/chunk", {"snapshot_id": sid, "seq": 0, "items": [item("a:c", 3)]})
check("re-sent seq -> 200", r.status_code == 200, r.get_json())
r = post("/inventory/commit", {"snapshot_id": sid, "chunks": 1, "items": 1})
check("commit counts only the replacement rows", r.status_code == 200 and r.get_json()["item_count"] == 1, r.get_json())
check("retry left only replacement row", [i["name"] for i in client.get("/inventory").get_json()["items"]] == ["a:c"])

# ---------------------------------------------------------------- commit refusals
reset_db()
sid = begin()
post("/inventory/chunk", {"snapshot_id": sid, "seq": 0, "items": [item("a:a", 1)]})
post("/inventory/chunk", {"snapshot_id": sid, "seq": 2, "items": [item("a:b", 1)]})
r = post("/inventory/commit", {"snapshot_id": sid, "chunks": 3, "items": 2})
check("missing chunk 1 -> 400", r.status_code == 400 and "missing [1]" in r.get_json()["message"], r.get_json())
r = post("/inventory/commit", {"snapshot_id": sid, "chunks": 1, "items": 2})
check("extra chunk beyond 'chunks' -> 400", r.status_code == 400, r.get_json())
post("/inventory/chunk", {"snapshot_id": sid, "seq": 1, "items": [item("a:c", 1)]})
r = post("/inventory/commit", {"snapshot_id": sid, "chunks": 3, "items": 99})
check("item count mismatch -> 400", r.status_code == 400 and "mismatch" in r.get_json()["message"], r.get_json())
check("refused commits published nothing", client.get("/inventory").get_json()["updated_at"] is None)
r = post("/inventory/commit", {"snapshot_id": 99999, "chunks": 1, "items": 1})
check("commit unknown snapshot -> 404", r.status_code == 404, r.status_code)
r = post("/inventory/chunk", {"snapshot_id": 99999, "seq": 0, "items": []})
check("chunk unknown snapshot -> 404", r.status_code == 404, r.status_code)

# empty snapshot
reset_db()
sid = begin()
r = post("/inventory/commit", {"snapshot_id": sid, "chunks": 0, "items": 0})
check("empty snapshot commit -> 400", r.status_code == 400, r.get_json())

# second begin discards open snapshot
reset_db()
old = begin()
post("/inventory/chunk", {"snapshot_id": old, "seq": 0, "items": [item("a:a", 1)]})
new = begin()
check("second begin gives a new id", new != old)
check("second begin deleted the open snapshot's rows", counts() == (1, 0), counts())
r = post("/inventory/chunk", {"snapshot_id": old, "seq": 1, "items": []})
check("chunk to discarded snapshot -> 404", r.status_code == 404, r.status_code)
r = post("/inventory/commit", {"snapshot_id": old, "chunks": 1, "items": 1})
check("commit of discarded snapshot -> 404", r.status_code == 404, r.status_code)

# committed snapshot can't take more
reset_db()
r = upload(STOCK)
done = r.get_json()["snapshot_id"]
r = post("/inventory/chunk", {"snapshot_id": done, "seq": 9, "items": [item("a:a", 1)]})
check("chunk to committed snapshot -> 409", r.status_code == 409 and r.get_json().get("reason") == "already_committed", r.get_json())
r = post("/inventory/commit", {"snapshot_id": done, "chunks": 1, "items": 1})
check("double commit -> 409", r.status_code == 409, r.status_code)

# stale open snapshot (older than 15 min) is discarded by begin
with appmod.app.app_context():
    s = appmod.InventorySnapshot(started_at=datetime.datetime(2000, 1, 1), is_current=False)
    appmod.db.session.add(s)
    appmod.db.session.commit()
    stale_id = s.id
begin()
with appmod.app.app_context():
    check("stale open snapshot discarded by begin", appmod.db.session.get(appmod.InventorySnapshot, stale_id) is None)

# ---------------------------------------------------------------- swap + 50% drop guard
reset_db()
big = [item(f"m:i{n}", 10 + n, label=f"Item {n:03d}") for n in range(10)]
r = upload(big)
snap_a = r.get_json()["snapshot_id"]
check("first-ever snapshot accepted", r.status_code == 200)

small = [item(f"m:i{n}", 10) for n in range(4)]  # 4 < 50% of 10
r = upload(small)
j = r.get_json()
check("drop below 50% -> 200 Refused drop_guard", r.status_code == 200 and j["reason"] == "drop_guard" and j["status"] == "Refused" and j["message"], (r.status_code, j))
check("refusal left current inventory untouched", client.get("/inventory").get_json()["total"] == 10)
with appmod.app.app_context():
    open_snap = appmod.InventorySnapshot.query.filter_by(committed_at=None).one().id
r = post("/inventory/commit", {"snapshot_id": open_snap, "chunks": 2, "items": 4, "force": True})
check("same snapshot re-committed with force=true -> 200", r.status_code == 200, r.get_json())
check("force swapped in new data", client.get("/inventory").get_json()["total"] == 4)
with appmod.app.app_context():
    prev = appmod.db.session.get(appmod.InventorySnapshot, snap_a)
    check("previous snapshot kept (not current) after commit", prev is not None and not prev.is_current and appmod.InventoryItem.query.filter_by(snapshot_id=snap_a).count() == 10)
    check("only one current snapshot", appmod.InventorySnapshot.query.filter_by(is_current=True).count() == 1)
check("previous + new snapshot present (10 + 4 rows)", counts() == (2, 14), counts())

r = upload([item(f"m:j{n}", 1) for n in range(2)])
check("exactly 50% is allowed (4 -> 2)", r.status_code == 200, r.get_json())
with appmod.app.app_context():
    check("snapshots older than the previous one are deleted", appmod.db.session.get(appmod.InventorySnapshot, snap_a) is None and appmod.InventoryItem.query.filter_by(snapshot_id=snap_a).count() == 0)
    check("still only two snapshots after next commit", appmod.InventorySnapshot.query.count() == 2)
r = upload([item("m:k", 1), item("m:z", 0, craftable=True)])
check("guard counts in-stock only: 2 -> 1 in stock is fine", r.status_code == 200, r.get_json())
r = upload([item("m:z", 0, craftable=True), item("m:y", 0, craftable=True)])
check("all-empty upload (1 -> 0 in stock) -> Refused", r.status_code == 200 and r.get_json()["status"] == "Refused", r.get_json())
r = upload([item("m:k", 1)], force=True)
check("force=true on tiny upload ok", r.status_code == 200)
check("force must be bool", post("/inventory/commit", {"snapshot_id": begin(), "chunks": 0, "items": 0, "force": "yes"}).status_code == 400)

# ---------------------------------------------------------------- malformed bodies -> 400 not 500
reset_db()
sid = begin()
raw_headers = {**H, "Content-Type": "application/json"}
for path in ["/inventory/chunk", "/inventory/commit"]:
    r = client.post(path, data="{not json", headers=raw_headers)
    check(f"{path} malformed JSON -> 400", r.status_code == 400 and r.get_json()["status"] == "Error", r.status_code)
    r = client.post(path, data="[1,2]", headers=raw_headers)
    check(f"{path} JSON list body -> 400", r.status_code == 400, r.status_code)
    r = client.post(path, data="", headers=raw_headers)
    check(f"{path} empty body -> 400", r.status_code == 400, r.status_code)
    r = client.post(path, data="hello", headers={**H, "Content-Type": "text/plain"})
    check(f"{path} wrong content type -> 400", r.status_code == 400, r.status_code)
    r = post(path, {"snapshot_id": "abc"})
    check(f"{path} snapshot_id string -> 400", r.status_code == 400, r.status_code)
    r = post(path, {"snapshot_id": True})
    check(f"{path} snapshot_id bool -> 400", r.status_code == 400, r.status_code)
    r = post(path, {})
    check(f"{path} missing snapshot_id -> 400", r.status_code == 400, r.status_code)

good = item("a:a", 1)
bad_chunks = {
    "seq string": {"snapshot_id": sid, "seq": "0", "items": []},
    "seq negative": {"snapshot_id": sid, "seq": -1, "items": []},
    "seq missing": {"snapshot_id": sid, "items": []},
    "items not list": {"snapshot_id": sid, "seq": 0, "items": "x"},
    "items missing": {"snapshot_id": sid, "seq": 0},
    "item not object": {"snapshot_id": sid, "seq": 0, "items": [5]},
    "name missing": {"snapshot_id": sid, "seq": 0, "items": [{**good, "name": None}]},
    "size string": {"snapshot_id": sid, "seq": 0, "items": [{**good, "size": "5"}]},
    "size float": {"snapshot_id": sid, "seq": 0, "items": [{**good, "size": 5.5}]},
    "size negative": {"snapshot_id": sid, "seq": 0, "items": [{**good, "size": -1}]},
    "size too big": {"snapshot_id": sid, "seq": 0, "items": [{**good, "size": 2**63}]},
    "size bool": {"snapshot_id": sid, "seq": 0, "items": [{**good, "size": True}]},
    "damage string": {"snapshot_id": sid, "seq": 0, "items": [{**good, "damage": "0"}]},
    "craftable string": {"snapshot_id": sid, "seq": 0, "items": [{**good, "craftable": "true"}]},
    "tag number": {"snapshot_id": sid, "seq": 0, "items": [{**good, "tag": 5}]},
    "label too long": {"snapshot_id": sid, "seq": 0, "items": [{**good, "label": "x" * 300}]},
    "1001 items": {"snapshot_id": sid, "seq": 0, "items": [good] * 1001},
    "one bad among good": {"snapshot_id": sid, "seq": 0, "items": [good, good, {**good, "size": "x"}]},
}
for label, body in bad_chunks.items():
    r = post("/inventory/chunk", body)
    check(f"chunk {label} -> 400", r.status_code == 400 and r.get_json()["status"] == "Error", (r.status_code, r.get_json()))
check("bad chunks stored nothing", counts()[1] == 0, counts())
r = post("/inventory/chunk", {"snapshot_id": sid, "seq": 0, "items": [{**good, "size": 5.0}]})
check("whole-number float size accepted", r.status_code == 200, r.get_json())
r = post("/inventory/chunk", {"snapshot_id": sid, "seq": 1, "items": [good] * 1000})
check("exactly 1000 items accepted", r.status_code == 200, r.get_json())

bad_commits = {
    "chunks string": {"snapshot_id": sid, "chunks": "2", "items": 1},
    "chunks negative": {"snapshot_id": sid, "chunks": -1, "items": 1},
    "items missing": {"snapshot_id": sid, "chunks": 1},
    "items float": {"snapshot_id": sid, "chunks": 1, "items": 1.5},
}
for label, body in bad_commits.items():
    r = post("/inventory/commit", body)
    check(f"commit {label} -> 400", r.status_code == 400, (r.status_code, r.get_json()))

# ---------------------------------------------------------------- Lua uploader contract
reset_db()
r = post("/inventory/begin", {})
check("begin with body {} -> 200", r.status_code == 200 and "snapshot_id" in r.get_json(), r.get_json())
sid = r.get_json()["snapshot_id"]
no_tag_key = {"name": "a:a", "damage": 0, "label": "A", "size": 1, "craftable": False}  # 'tag' key omitted
r = post("/inventory/chunk", {"snapshot_id": sid, "seq": 0, "items": [no_tag_key, {**no_tag_key, "name": "a:b", "tag": "QUJD"}]})
check("item with 'tag' key omitted accepted", r.status_code == 200, r.get_json())
r = post("/inventory/commit", {"snapshot_id": sid, "chunks": 1, "items": 2, "force": False})
check("commit with force=false -> 200", r.status_code == 200, r.get_json())
check("omitted tag keyed like null tag", client.get("/inventory?search=a:a").get_json()["items"][0]["item_key"] == "a:a:0")

# existing endpoint: entry with extra 'name' key and idle CPUs omitted still accepted
cpu = {"name": "CPU-1", "isBusy": True, "finalOutput": {"label": "X", "size": 3}, "pendingItems": [], "activeItems": []}
r = post("/update-crafts", [cpu])
check("/update-crafts entry with 'name' accepted", r.status_code == 200, r.get_json())
r = post("/update-crafts", [])
check("/update-crafts with all idle CPUs omitted -> 200", r.status_code == 200, r.get_json())

# ---------------------------------------------------------------- reviewer round: column lengths, ranges, consistency, update-crafts
cols = appmod.InventoryItem.__table__.c
check("name column fits validator max", cols.name.type.length >= appmod.MAX_NAME_LEN)
check("label column fits validator max", cols.label.type.length >= appmod.MAX_NAME_LEN)
worst_key = appmod.make_item_key("n" * appmod.MAX_NAME_LEN, -2**31, "T" * 50)
check("longest possible item_key fits column", cols.item_key.type.length >= len(worst_key), (cols.item_key.type.length, len(worst_key)))
reset_db()
r = upload([item("n" * 255, 5, label="l" * 255, damage=-2**31, tag="T" * 1000)])
check("max-length name/label/damage item commits", r.status_code == 200, r.get_json())
check("inventory_items.id is BigInteger on Postgres", "BIGINT" in str(cols.id.type.compile(dialect=__import__("sqlalchemy.dialects.postgresql", fromlist=["x"]).dialect())))
check("id still auto-numbers on SQLite", client.get("/inventory").get_json()["total"] == 1)

reset_db()
sid = begin()
for field, value in [("snapshot_id", 2**31), ("snapshot_id", -1), ("seq", 2**31), ("seq", 10**30)]:
    body = {"snapshot_id": sid, "seq": 0, "items": [], **{field: value}}
    check(f"chunk {field}={value} out of range -> 400", post("/inventory/chunk", body).status_code == 400)
for field in ["chunks", "items"]:
    body = {"snapshot_id": sid, "chunks": 1, "items": 1, field: 2**31}
    check(f"commit {field}=2^31 -> 400", post("/inventory/commit", body).status_code == 400)
check("commit snapshot_id 2^31 -> 400", post("/inventory/commit", {"snapshot_id": 2**31, "chunks": 1, "items": 1}).status_code == 400)
check("damage 2^31 -> 400", post("/inventory/chunk", {"snapshot_id": sid, "seq": 0, "items": [{**good, "damage": 2**31}]}).status_code == 400)
check("size 2^63 -> 400", post("/inventory/chunk", {"snapshot_id": sid, "seq": 0, "items": [{**good, "size": 2**63}]}).status_code == 400)
check("size 2^63-1 accepted", post("/inventory/chunk", {"snapshot_id": sid, "seq": 0, "items": [{**good, "size": 2**63 - 1}]}).status_code == 200)
check("NUL in name -> 400", post("/inventory/chunk", {"snapshot_id": sid, "seq": 0, "items": [{**good, "name": "a\x00b"}]}).status_code == 400)
for q in ["page=100001", "page=99999999999999999999", "page=" + "9" * 5000, "search=a%00b"]:
    r = client.get("/inventory?" + q)
    check(f"GET /inventory?{q[:30]} -> 400", r.status_code == 400 and r.get_json()["status"] == "Error", r.status_code)
check("page=100000 ok", client.get("/inventory?page=100000").status_code == 200)
check("huge page_size capped, not an error", client.get("/inventory?page_size=99999999999999999999").get_json()["page_size"] == 1000)

# search escape character '!' (and '!' itself is literal)
reset_db()
upload([item("m:a", 5, label="Wow! 100%"), item("m:b", 5, label="Wow 1005"), item("m:c_d", 5, label="under_score")])
check("search '!' literal", client.get("/inventory?search=!").get_json()["total"] == 1)
check("search '100%' literal", [i["label"] for i in client.get("/inventory?search=100%25").get_json()["items"]] == ["Wow! 100%"])
check("search '_' literal", client.get("/inventory?search=_").get_json()["total"] == 1)

# read consistency: a reader that picked the old snapshot still finds its rows after a commit
reset_db()
upload([item(f"m:i{n}", 5) for n in range(6)])
with appmod.app.app_context():
    old_current = appmod.InventorySnapshot.query.filter_by(is_current=True).one().id
upload([item(f"m:j{n}", 5) for n in range(6)])
with appmod.app.app_context():
    check("rows of previous snapshot still readable right after a commit", appmod.InventoryItem.query.filter_by(snapshot_id=old_current).count() == 6)
check("GET shows only the new snapshot's rows", {i["name"][:3] for i in client.get("/inventory?page_size=200").get_json()["items"]} == {"m:j"})

# /update-crafts hardening
cpu_ok = {"isBusy": True, "finalOutput": {"label": "Z", "size": 3}, "pendingItems": [{"label": "p", "size": 1}], "activeItems": [{"label": "a", "size": 2}]}
H_JSON = {**H, "Content-Type": "application/json"}
for label, raw in [("null", "null"), ("object", '{"a":1}'), ("string", '"x"'), ("number", "5"), ("malformed", "{bad"), ("empty body", "")]:
    r = client.post("/update-crafts", data=raw, headers=H_JSON)
    check(f"/update-crafts {label} body -> JSON 400", r.status_code == 400 and r.get_json()["status"] == "Error", (r.status_code, r.get_data()[:60]))
r = post("/update-crafts", [5])
check("/update-crafts entry not an object -> 400 (body unreadable as CPUs)", r.status_code == 400 and r.get_json()["status"] == "Error", (r.status_code, r.get_data()[:60]))
# Safeguard (2026-12-07): one busy CPU with a bad value is skipped, not the whole post refused
for label, body in [("finalOutput string", [{**cpu_ok, "finalOutput": "x"}]),
                    ("finalOutput no size", [{**cpu_ok, "finalOutput": {"label": "Z"}}]),
                    ("pendingItems null", [{**cpu_ok, "pendingItems": None}]),
                    ("activeItems missing", [{k: v for k, v in cpu_ok.items() if k != "activeItems"}]),
                    ("pending item bad label", [{**cpu_ok, "pendingItems": [{"label": 5, "size": 1}]}]),
                    ("active item size string", [{**cpu_ok, "activeItems": [{"label": "a", "size": "2"}]}]),
                    ("size beyond int64", [{**cpu_ok, "finalOutput": {"label": "Z", "size": 2**63}}]),
                    ("sub-item size beyond int64", [{**cpu_ok, "pendingItems": [{"label": "a", "size": -2**63 - 1}]}])]:
    r = post("/update-crafts", body)
    j = r.get_json() or {}
    check(f"/update-crafts {label} -> 200 Success with that CPU skipped", r.status_code == 200 and j.get("status") == "Success"
          and [s_["entry"] for s_ in j.get("skipped", [])] == [0] and j["skipped"][0]["reason"], (r.status_code, j))
with appmod.app.app_context():
    check("skipped CPUs wrote nothing", appmod.Crafts.query.filter_by(final_label="Z").count() == 0)
# a bad CPU next to good ones: the good ones are still saved (this is what the outage needed)
mixed = [{"isBusy": True, "finalOutput": {"label": "Good A", "size": 5}, "pendingItems": [{"label": "pa", "size": 1}], "activeItems": []},
         {"isBusy": True, "finalOutput": {"label": "Z", "size": 2**64}, "pendingItems": [], "activeItems": []},
         {"isBusy": False},
         {"isBusy": True, "finalOutput": {"label": "Good B", "size": 7}, "pendingItems": [], "activeItems": [{"label": "ab", "size": "x"}]},
         {"isBusy": True, "finalOutput": {"label": "Good C", "size": 9}, "pendingItems": [], "activeItems": []}]
r = post("/update-crafts", mixed)
j = r.get_json()
check("mixed post: Success, skipped entries 1 and 3 (positions in the posted list)", r.status_code == 200 and j["status"] == "Success"
      and [s_["entry"] for s_ in j["skipped"]] == [1, 3], j)
with appmod.app.app_context():
    saved = {c.final_label for c in appmod.Crafts.query.filter(appmod.Crafts.final_label.in_(["Good A", "Good B", "Good C", "Z"])).all()}
    ga = appmod.Crafts.query.filter_by(final_label="Good A").order_by(appmod.Crafts.id.desc()).first()
    ga_pending = [(p_.pending_label, p_.pending_size) for p_ in ga.pending] if ga else None
check("mixed post: good CPUs saved, bad ones not", saved == {"Good A", "Good C"}, saved)
check("mixed post: saved CPU keeps its sub-items", ga_pending == [("pa", 1)], ga_pending)
# labels the database can't store (NUL: Postgres refuses it; a lone surrogate can't be encoded) must skip that CPU,
# not 500 the whole post and lose the good CPU next to it
for what, bad_label in [("NUL", "a\x00b"), ("lone surrogate", "a\ud800b")]:
    good = {"isBusy": True, "finalOutput": {"label": f"Next to {what}", "size": 1}, "pendingItems": [], "activeItems": []}
    for place, bad in [("finalOutput", {"isBusy": True, "finalOutput": {"label": bad_label, "size": 1}, "pendingItems": [], "activeItems": []}),
                       ("sub-item", {"isBusy": True, "finalOutput": {"label": "Z", "size": 1}, "pendingItems": [{"label": bad_label, "size": 1}], "activeItems": []})]:
        r = post("/update-crafts", [good, bad])
        j = r.get_json() or {}
        check(f"{what} label in {place} -> CPU skipped, post Success", r.status_code == 200 and [s_["entry"] for s_ in j.get("skipped", [])] == [1],
              (r.status_code, r.get_data()[:100]))
with appmod.app.app_context():
    n_next = appmod.Crafts.query.filter(appmod.Crafts.final_label.in_(["Next to NUL", "Next to lone surrogate"])).count()
check("good CPUs next to bad labels were saved (4 posts)", n_next == 4, n_next)
r = post("/update-crafts", [cpu_ok])
check("valid /update-crafts body unchanged (no 'skipped' key) -> 200 Success",r.status_code == 200 and r.get_json() == {"status": "Success", "message": "Received data."}, r.get_json())
with appmod.app.app_context():
    row = appmod.Crafts.query.filter_by(final_label="Z").one()
    check("valid body stored as before", row.remaining_size == 3 and len(row.pending) == 1 and len(row.active) == 1)
r = post("/update-crafts", [])
check("/update-crafts [] -> Success", r.status_code == 200 and r.get_json()["status"] == "Success")
r = post("/update-crafts", {})
check("/update-crafts {} -> Success (no CPUs)", r.status_code == 200 and r.get_json()["status"] == "Success", r.get_data()[:80])
r = post("/update-crafts", [{"isBusy": False}, {"isBusy": True, "finalOutput": None}])
check("idle / no-craft entries still accepted", r.status_code == 200, r.get_json())
# empty nested lists written as {} by some Lua JSON libraries must still be accepted (old behaviour)
with appmod.app.app_context():
    before = appmod.Crafts.query.filter_by(final_label="EmptyObj").count()
r = post("/update-crafts", [{"isBusy": True, "finalOutput": {"label": "EmptyObj", "size": 3}, "pendingItems": {}, "activeItems": {}}])
with appmod.app.app_context():
    after = appmod.Crafts.query.filter_by(final_label="EmptyObj").count()
check("busy CPU with pendingItems/activeItems as {} -> 200 and craft saved", r.status_code == 200 and after == before + 1, (r.get_json(), before, after))
r = post("/update-crafts", [{"isBusy": True, "finalOutput": {"label": "EmptyObj", "size": 3}, "pendingItems": {"a": 1}, "activeItems": []}])
check("non-empty object for pendingItems -> CPU skipped", r.status_code == 200 and [s_["entry"] for s_ in r.get_json().get("skipped", [])] == [0], r.get_json())

# ---------------------------------------------------------------- 413 on oversized body
r = client.post("/inventory/chunk", data=b"x" * (2 * 1024 * 1024 + 10), headers={**H, "Content-Type": "application/json"})
check("oversized body -> JSON 413", r.status_code == 413 and r.is_json and r.get_json()["status"] == "Error", (r.status_code, r.content_type))
big_body = {"snapshot_id": sid, "seq": 5, "items": [{**good, "tag": "A" * 90000}] * 25}
r = post("/inventory/chunk", big_body)
check("valid-JSON oversized body -> 413", r.status_code == 413, r.status_code)

# ---------------------------------------------------------------- fluids (added 2026-12-06)
reset_db()
def fluid(name, size, craftable=False, label=None, **extra):
    return {"kind": "fluid", "name": name, "label": label or name, "size": size, "craftable": craftable, **extra}
MIXED = [item("minecraft:water_bucket", 3, label="Water Bucket"),
         item("gregtech:gt.metaitem.01", 0, craftable=True, label="Empty Item Craftable", damage=5),
         fluid("water", 144000, label="Water"),
         fluid("nitricacid", 0, craftable=True, label="Nitric Acid"),
         fluid("molten.holmium", 2304, craftable=True, label="Molten Holmium", damage=7),
         fluid("lava", 1000, label="Lava", tag="QUJD")]
r = upload(MIXED)
check("mixed item + fluid upload commits", r.status_code == 200 and r.get_json()["item_count"] == 6 and r.get_json()["in_stock_count"] == 4, r.get_json())
inv = {i["label"]: i for i in client.get("/inventory?include_empty=1&page_size=200").get_json()["items"]}
check("fluid row has kind=fluid and mB size", inv["Water"]["kind"] == "fluid" and inv["Water"]["size"] == 144000, inv.get("Water"))
check("fluid key is fluid:name", inv["Water"]["item_key"] == "fluid:water", inv["Water"]["item_key"])
check("fluid damage is stored as 0 even if sent", inv["Molten Holmium"]["damage"] == 0 and inv["Molten Holmium"]["item_key"] == "fluid:molten.holmium", inv["Molten Holmium"])
check("fluid with tag gets a hashed key", inv["Lava"]["item_key"] == "fluid:lava:" + hashlib.sha1(b"QUJD").hexdigest()[:12], inv["Lava"]["item_key"])
check("item next to fluids keeps kind=item", inv["Water Bucket"]["kind"] == "item" and inv["Water Bucket"]["item_key"] == "minecraft:water_bucket:0", inv["Water Bucket"])
j = client.get("/craftables?page_size=200").get_json()
check("/craftables includes craftable fluids, empty ones too", {i["label"] for i in j["items"]} == {"Empty Item Craftable", "Nitric Acid", "Molten Holmium"}, [i["label"] for i in j["items"]])
j = client.get("/craftables?kind=fluid").get_json()
check("/craftables?kind=fluid", j["total"] == 2 and all(i["kind"] == "fluid" for i in j["items"]), j)
j = client.get("/inventory?kind=item").get_json()
check("/inventory?kind=item hides fluids", j["total"] == 1 and j["items"][0]["label"] == "Water Bucket", j)
j = client.get("/inventory?kind=fluid&search=a").get_json()
check("kind filter combines with search", {i["label"] for i in j["items"]} == {"Water", "Lava"}, j)
for q in ("kind=gas", "kind=", "kind=FLUID"):
    r = client.get("/inventory?" + q)
    check(f"GET /inventory?{q} -> 400", r.status_code == 400 and r.get_json()["status"] == "Error", r.status_code)
sid = begin()
for bad in ({**fluid("x", 1), "kind": "gas"}, {**fluid("x", 1), "kind": None}, {**fluid("x", 1), "kind": 1}):
    r = post("/inventory/chunk", {"snapshot_id": sid, "seq": 0, "items": [bad]})
    check(f"chunk with kind={bad['kind']!r} -> 400", r.status_code == 400, r.get_json())
r = post("/inventory/chunk", {"snapshot_id": sid, "seq": 0, "items": [fluid("x", -1)]})
check("negative fluid amount -> 400", r.status_code == 400, r.get_json())
r = post("/inventory/chunk", {"snapshot_id": sid, "seq": 0, "items": [fluid("x", 1), item("y", 2)]})
check("chunk reply carries server_ms", r.status_code == 200 and isinstance(r.get_json().get("server_ms"), int) and r.get_json()["server_ms"] >= 0, r.get_json())
# same name as an item and a fluid never collide
with appmod.app.app_context():
    k1 = appmod.make_item_key("water", 0, None, "fluid"); k2 = appmod.make_item_key("fluid", 0, None, "item")
check("item key and fluid key spaces don't overlap", k1 == "fluid:water" and k2 == "fluid:0" and k1 != k2, (k1, k2))

# migration: an old table without 'kind' gets the column via the documented ALTER, and old rows read as items
import sqlalchemy as sa
eng = sa.create_engine("sqlite://")
with eng.begin() as c:
    c.execute(sa.text("CREATE TABLE inventory_items (id INTEGER PRIMARY KEY, name VARCHAR(255))"))
    c.execute(sa.text("INSERT INTO inventory_items (name) VALUES ('old')"))
    c.execute(sa.text("ALTER TABLE inventory_items ADD COLUMN kind VARCHAR(8) NOT NULL DEFAULT 'item'"))
    c.execute(sa.text("INSERT INTO inventory_items (name) VALUES ('new without kind')"))
    kinds = [row[0] for row in c.execute(sa.text("SELECT kind FROM inventory_items ORDER BY id"))]
check("ALTER adds kind; existing and kind-less inserts read 'item' (sqlite stand-in for Postgres)", kinds == ["item", "item"], kinds)

# ---------------------------------------------------------------- B0: /api/crafts/<id>
r = post("/update-crafts", [{"isBusy": True, "finalOutput": {"label": "DetailCraft", "size": 7},
                             "pendingItems": [{"label": "P1", "size": 3}], "activeItems": [{"label": "A1", "size": 2}]}])
check("B0 setup: craft posted", r.status_code == 200, r.get_json())
with appmod.app.app_context():
    detail_id = appmod.Crafts.query.filter_by(final_label="DetailCraft").order_by(appmod.Crafts.id.desc()).first().id
r = client.get(f"/api/crafts/{detail_id}")
_d = r.get_json() or {}
check("known craft id -> 200 with its sub-items (label/size as before)", r.status_code == 200
      and [(i["label"], i["size"]) for i in _d.get("active", [])] == [("A1", 2)]
      and [(i["label"], i["size"]) for i in _d.get("pending", [])] == [("P1", 3)], (r.status_code, _d))
for bad_id in [detail_id + 100000, 0, 2**31 - 1, 2**31, 10**20]:
    r = client.get(f"/api/crafts/{bad_id}")
    check(f"unknown craft id {bad_id} -> JSON 404", r.status_code == 404 and r.get_json() == {"status": "Error", "message": "Unknown craft id."},
          (r.status_code, r.get_data()[:80]))
r = client.get("/api/crafts/abc")
check("non-numeric craft id -> 404 (route does not match)", r.status_code == 404, r.status_code)

# ---------------------------------------------------------------- hotfix: craft amounts above 2^31 (live outage 2026-12-07)
# A fluid craft (Mutated Living Solder, ~1e9 mB and rising) passed 2^31 and every /update-crafts post got a 400.
# On Postgres this also proves the columns are BIGINT (an INTEGER column would raise "integer out of range" -> 500).
BIG = [{"isBusy": True, "finalOutput": {"label": "Mutated Living Solder", "size": 3_233_867_572},
        "pendingItems": [{"label": "Big Pending", "size": 4_503_599_627_370_495}, {"label": "Float Amount", "size": 3.0e9}],
        "activeItems": [{"label": "Big Active", "size": 2**63 - 1}]}]
r = post("/update-crafts", BIG)
check("craft amounts above 2^31 accepted (finalOutput, sub-items, float-written whole number)",
      r.status_code == 200 and r.get_json()["status"] == "Success", (r.status_code, r.get_data()[:120]))
with appmod.app.app_context():
    big = appmod.Crafts.query.filter_by(final_label="Mutated Living Solder").order_by(appmod.Crafts.id.desc()).first()
    big_id = big.id if big else None
    check("big remaining_size stored exactly", big is not None and big.remaining_size == 3_233_867_572, big and big.remaining_size)
d = client.get(f"/api/crafts/{big_id}").get_json() if big_id else {}
check("big sub-item sizes read back exactly", {(i["label"], i["size"]) for i in d.get("pending", []) + d.get("active", [])} ==
      {("Big Pending", 4_503_599_627_370_495), ("Float Amount", 3_000_000_000), ("Big Active", 2**63 - 1)}, d)
r = post("/update-crafts", BIG)
with appmod.app.app_context():
    latest = appmod.Crafts.query.filter_by(final_label="Mutated Living Solder").order_by(appmod.Crafts.id.desc()).first()
check("identical big craft posted again -> stuck_count 1 (comparison works with big numbers)",
      r.status_code == 200 and latest.stuck_count == 1, latest.stuck_count)
j = client.get("/get-crafts?latest=true").get_json()
check("/get-crafts returns the big remaining_size", any(c["remaining_size"] == 3_233_867_572 for c in j["data"]), j)
#SQLite's INTEGER is already 64-bit, so the tests above pass even with Integer models; this proves the model change itself
_pg = __import__("sqlalchemy.dialects.postgresql", fromlist=["x"]).dialect()
for col in (models.Crafts.remaining_size, models.PendingItems.pending_size, models.ActiveItems.active_size):
    check(f"{col} compiles to BIGINT on Postgres", str(col.type.compile(dialect=_pg)) == "BIGINT", str(col.type.compile(dialect=_pg)))
if ON_POSTGRES:
    with appmod.app.app_context():
        types_ = dict(appmod.db.session.execute(appmod.db.text(
            "SELECT table_name || '.' || column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_name IN ('remaining_size','pending_size','active_size')")).all())
    check("Postgres craft amount columns are bigint", set(types_.values()) == {"bigint"} and len(types_) == 3, types_)

#a skipped CPU says what was wrong (and is logged), so the reason is visible without the in-game screen
r = post("/update-crafts", [{"isBusy": True, "finalOutput": {"label": "Too Big", "size": 2**63}, "pendingItems": [], "activeItems": []}])
reason = ((r.get_json() or {}).get("skipped") or [{}])[0].get("reason", "")
check("skip reason names the label and size", r.status_code == 200 and "'Too Big'" in reason and str(2**63) in reason, r.get_json())
r = post("/update-crafts", [{"isBusy": True, "finalOutput": {"label": "Ok", "size": 1}, "pendingItems": None, "activeItems": []}])
check("skip reason for a non-list sub-item field names the type", r.status_code == 200 and "NoneType" in r.get_json()["skipped"][0]["reason"], r.get_json())

# ---------------------------------------------------------------- B2: feed status, item_key, completed crafts, blockers, trims
# A controllable clock: crafts.py reads the time only through utc_now_naive, so the tests can step it a minute at a time.
import crafts as crafts_mod  # noqa: E402
from datetime import timedelta as _td  # noqa: E402
_real_clock = crafts_mod.utc_now_naive
CLOCK = [_real_clock() + _td(minutes=10)]
crafts_mod.utc_now_naive = lambda: CLOCK[0]


def tick(seconds=60):
    CLOCK[0] = CLOCK[0] + _td(seconds=seconds)


def iso(dt):
    return dt.replace(tzinfo=datetime.UTC).isoformat()


def cpu(label, size=10, active=(), pending=(), **out):
    return {"isBusy": True, "finalOutput": {"label": label, "size": size, **out},
            "activeItems": [{"label": l, "size": n} for l, n in active],
            "pendingItems": [{"label": l, "size": n} for l, n in pending]}


def completed(hours=1):
    return client.get(f"/crafts/completed?hours={hours}").get_json()


def detail_latest(label):
    with appmod.app.app_context():
        cid = appmod.Crafts.query.filter_by(final_label=label).order_by(appmod.Crafts.id.desc()).first().id
    return client.get(f"/api/crafts/{cid}").get_json()


with appmod.app.app_context():
    for _m in (models.PendingItems, models.ActiveItems, models.Crafts, models.CompletedCraft, models.FeedStatus):
        appmod.db.session.query(_m).delete()
    appmod.db.session.commit()

j = client.get("/get-crafts?latest=true").get_json()
check("B2 no craft post yet: updated_at null, nothing skipped, stuck_threshold 5",
      j["updated_at"] is None and j["skipped_count"] == 0 and j["skipped"] == [] and j["stuck_threshold"] == 5 and j["data"] == [], j)
j = completed()
check("B2 /crafts/completed empty", j == {"status": "Success", "hours": 1, "data": []}, j)

# heartbeat: a post with no busy CPU writes no craft rows but still says the feed is alive
r = post("/update-crafts", [])
j = client.get("/get-crafts?latest=true").get_json()
check("B2 post with no busy CPU still sets updated_at (heartbeat)",
      r.status_code == 200 and j["updated_at"] == iso(CLOCK[0]) and j["data"] == [], j)

# item_key from name/damage; an unusable name/damage stores NULL and never skips or fails the post
tick()
sub = cpu("Sub Keys", 1)
sub["activeItems"] = [{"label": "A", "size": 1, "name": "molten.tungstensteel"}]
sub["pendingItems"] = [{"label": "P", "size": 2, "name": "gregtech:gt.metaitem.01", "damage": 11316}]
r = post("/update-crafts", [cpu("Keyed Item", 5, name="gregtech:gt.metaitem.01", damage=11316),
                            cpu("Keyed Fluid", 1000, name="molten.mutatedlivingsolder"),
                            cpu("Bad Damage", 1, name="x:y", damage="abc"),
                            cpu("Huge Damage", 1, name="x:y", damage=2**31),
                            cpu("No Name", 1),
                            cpu("Long Name", 1, name="n" * 256),
                            cpu("NUL Name", 1, name="a\x00b"),
                            cpu("Float Damage", 1, name="m", damage=3.0),
                            sub])
check("B2 item_key post accepted, nothing skipped", r.status_code == 200 and "skipped" not in r.get_json(), r.get_json())
j = client.get("/get-crafts?latest=true").get_json()
keys = {c["output_label"]: c["item_key"] for c in j["data"]}
check("B2 craft item_keys (item, fluid, unusable -> null)", keys == {
    "Keyed Item": "gregtech:gt.metaitem.01:11316", "Keyed Fluid": "fluid:molten.mutatedlivingsolder",
    "Bad Damage": None, "Huge Damage": None, "No Name": None, "Long Name": None, "NUL Name": None,
    "Float Damage": "m:3", "Sub Keys": None}, keys)
d = detail_latest("Sub Keys")
check("B2 sub-item item_keys in the detail", [i["item_key"] for i in d["active"]] == ["fluid:molten.tungstensteel"]
      and [i["item_key"] for i in d["pending"]] == ["gregtech:gt.metaitem.01:11316"], d)
with appmod.app.app_context():
    times = {c.created_time for c in appmod.Crafts.query.all()} | {p.created_time for p in models.PendingItems.query.all()}
check("B2 every row of a post gets the post's time", times == {CLOCK[0]}, times)

# completed crafts: in the previous post, gone from this one
tick()
r = post("/update-crafts", [cpu("Keyed Item", 4, name="gregtech:gt.metaitem.01", damage=11316)])
c = completed()
check("B2 crafts missing from the next post are recorded as completed", sorted(x["output_label"] for x in c["data"]) == sorted(
    ["Keyed Fluid", "Bad Damage", "Huge Damage", "No Name", "Long Name", "NUL Name", "Float Damage", "Sub Keys"]), c)
fl = [x for x in c["data"] if x["output_label"] == "Keyed Fluid"]
check("B2 completed entry fields", fl == [{"output_label": "Keyed Fluid", "item_key": "fluid:molten.mutatedlivingsolder",
                                           "last_remaining_size": 1000, "completed_at": iso(CLOCK[0])}], fl)

# a gap (script down) means we can't tell when a craft ended: nothing recorded
tick(200)
post("/update-crafts", [])
tick()
post("/update-crafts", [])
check("B2 no completion across a gap over 70 s", len(completed()["data"]) == 8, len(completed()["data"]))

# owner decision 3: no completions from a post where a CPU was skipped (the skipped craft only looks gone)
tick()
post("/update-crafts", [cpu("S1"), cpu("S2")])
tick()
r = post("/update-crafts", [cpu("S2"), {"isBusy": True, "finalOutput": {"label": "S1", "size": "lots"}, "pendingItems": [], "activeItems": []}])
j = client.get("/get-crafts?latest=true").get_json()
check("B2 skipped CPU reported on /get-crafts (owner decision 4)", r.status_code == 200 and j["skipped_count"] == 1
      and j["skipped"][0]["entry"] == 1 and "'S1'" in j["skipped"][0]["reason"], j)
check("B2 no completion recorded on a post with a skipped CPU", "S1" not in [x["output_label"] for x in completed()["data"]])
tick()
post("/update-crafts", [cpu("S2")])
j = client.get("/get-crafts?latest=true").get_json()
check("B2 next clean post clears the skipped info", j["skipped_count"] == 0 and j["skipped"] == [], j)
check("B2 skipped craft still not recorded afterwards", "S1" not in [x["output_label"] for x in completed()["data"]])
tick()
post("/update-crafts", [])
check("B2 craft ending after a clean post is recorded", [x["output_label"] for x in completed()["data"]].count("S2") == 1)

# two CPUs on the same output: one record (crafts are told apart by label only; owner D6, later)
tick()
post("/update-crafts", [cpu("Dup", 3), cpu("Dup", 4)])
tick()
post("/update-crafts", [])
check("B2 same-label crafts give one completion", [x["output_label"] for x in completed()["data"]].count("Dup") == 1)

# hours parameter
for bad in ["0", "-1", "337", "abc", "1.5"]:
    r = client.get(f"/crafts/completed?hours={bad}")
    check(f"B2 /crafts/completed?hours={bad} -> 400", r.status_code == 400 and r.get_json()["status"] == "Error", (r.status_code, r.get_data()[:80]))
check("B2 /crafts/completed?hours=336 -> 200", client.get("/crafts/completed?hours=336").status_code == 200)
with appmod.app.app_context():
    appmod.db.session.add(models.CompletedCraft(output_label="Two Hours Ago", last_remaining_size=1, completed_at=CLOCK[0] - _td(hours=2)))
    appmod.db.session.commit()
check("B2 hours window excludes older completions", "Two Hours Ago" not in [x["output_label"] for x in completed(1)["data"]]
      and "Two Hours Ago" in [x["output_label"] for x in completed(3)["data"]])
check("B2 completed newest first", [x["completed_at"] for x in completed(3)["data"]] == sorted((x["completed_at"] for x in completed(3)["data"]), reverse=True))

# latest=true is exactly the last post, whatever its age (the dashboard judges staleness from updated_at)
tick()
post("/update-crafts", [cpu("L1")])
j = client.get("/get-crafts?latest=true").get_json()
check("B2 latest = the last post's crafts", [c["output_label"] for c in j["data"]] == ["L1"], j)
tick(100)
j = client.get("/get-crafts?latest=true").get_json()
check("B5 latest still the last post's crafts when it is over 70 s old, with its updated_at", [c["output_label"] for c in j["data"]] == ["L1"]
      and j["updated_at"] == iso(CLOCK[0] - _td(seconds=100)), j)
tick(2 * 3600)
j = client.get("/get-crafts?latest=true").get_json()
check("B5 latest still the last post's crafts after 2 h without posts (no 1-hour window)", [c["output_label"] for c in j["data"]] == ["L1"], j)
check("B5 ...but an explicit from still applies", client.get("/get-crafts?latest=true&from=" + iso(CLOCK[0] - _td(minutes=30)).replace("+", "%2B")).get_json()["data"] == [])
tick(-2 * 3600)
j = client.get("/get-crafts").get_json()
check("B2 default /get-crafts (last hour) still lists it", "L1" in [c["output_label"] for c in j["data"]], j)

# blockers (owner D3 rule a): A2 moved until minute 3, then nothing moved for 7 posts
tick(200)
for a2 in (7, 8, 9, 9, 9, 9, 9, 9, 9, 9):
    tick()
    post("/update-crafts", [cpu("Blocked", 50, active=[("A1", 5), ("A2", a2)], pending=[("P1", 3)])])
d = detail_latest("Blocked")
act = {i["label"]: i for i in d["active"]}
pen = {i["label"]: i for i in d["pending"]}
check("B2 stuck craft: stuck true, stuck_count 7", d["stuck"] is True and d["stuck_count"] == 7 and d["stuck_threshold"] == 5, d)
check("B2 unchanged_minutes per sub-item", (act["A1"]["unchanged_minutes"], act["A2"]["unchanged_minutes"], pen["P1"]["unchanged_minutes"]) == (9, 7, 9), d)
check("B2 only the longest-unchanged ACTIVE item is flagged", (act["A1"]["unchanged"], act["A2"]["unchanged"], pen["P1"]["unchanged"]) == (True, False, False), d)

tick(200)
for _ in range(3):
    tick()
    post("/update-crafts", [cpu("Moving", 5, active=[("A", 1)])])
d = detail_latest("Moving")
check("B2 craft below the threshold: nothing flagged, minutes still shown",
      d["stuck"] is False and d["active"][0]["unchanged"] is False and d["active"][0]["unchanged_minutes"] == 2, d)

tick(200)
for _ in range(6):
    tick()
    post("/update-crafts", [cpu("Waiting", 5, pending=[("P", 4), ("Q", 2)])])
d = detail_latest("Waiting")
check("B2 nothing active: the pending items are flagged instead", d["stuck"] is True and all(i["unchanged"] for i in d["pending"]), d)

tick(200)
for n in range(9):
    tick(200 if n == 3 else 60)
    post("/update-crafts", [cpu("Gappy", 5, active=[("A", 1)])])
d = detail_latest("Gappy")
check("B2 the unchanged walk stops at a gap over 70 s", d["stuck_count"] == 5 and d["active"][0]["unchanged_minutes"] == 5, d)

# review fix: posts slightly under 60 s apart (script jitter) must still flag the blocker
tick(200)
for _ in range(6):
    tick(59)
    post("/update-crafts", [cpu("Jittery", 5, active=[("A", 1)])])
d = detail_latest("Jittery")
check("B2 59 s spacing: stuck and blocker still flagged", d["stuck"] is True and d["active"][0]["unchanged"] is True
      and d["active"][0]["unchanged_minutes"] == 5, d)

# review fix: same label twice inside one craft is summed, so minutes follow the total
tick(200)
for n in range(6):
    tick()
    post("/update-crafts", [cpu("Twins", 5, active=[("T", 1), ("T", 2 if n < 3 else 3)])])
d = detail_latest("Twins")
check("B2 duplicate sub-item labels: minutes from the summed amount", [i["unchanged_minutes"] for i in d["active"]] == [2, 2], d)

# review fix: latest=true after a recent post with no busy CPU returns nothing, not rows whose batch_id is NULL
with appmod.app.app_context():
    appmod.db.session.add(models.Crafts(final_label="No Batch", remaining_size=1, stuck_count=0, batch_id=None, created_time=CLOCK[0]))
    appmod.db.session.commit()
tick(1)
post("/update-crafts", [])
j = client.get("/get-crafts?latest=true").get_json()
check("B2 latest after an idle post is empty (no IS NULL match)", j["data"] == [], j)
with appmod.app.app_context():
    appmod.db.session.query(models.Crafts).filter_by(final_label="No Batch").delete()
    appmod.db.session.commit()

# retention: crafts and completed 14 days, sub-items SUBITEM_RETENTION_DAYS (2)
with appmod.app.app_context():
    now = CLOCK[0]
    mk = lambda label, age: models.Crafts(final_label=label, remaining_size=1, stuck_count=0, batch_id=10**6, created_time=now - age)
    middle = mk("Three Days Old", _td(days=3))
    middle.pending.append(models.PendingItems(pending_label="old p", pending_size=1, created_time=now - _td(days=3)))
    middle.active.append(models.ActiveItems(active_label="old a", active_size=1, created_time=now - _td(days=3)))
    young = mk("One Day Old", _td(days=1))
    young.pending.append(models.PendingItems(pending_label="young p", pending_size=1, created_time=now - _td(days=1)))
    appmod.db.session.add_all([mk("Fifteen Days Old", _td(days=15)), middle, young,
                               models.CompletedCraft(output_label="Done 15 Days", last_remaining_size=1, completed_at=now - _td(days=15)),
                               models.CompletedCraft(output_label="Done 13 Days", last_remaining_size=1, completed_at=now - _td(days=13))])
    appmod.db.session.commit()
tick()
post("/update-crafts", [])
with appmod.app.app_context():
    labels = {c.final_label for c in appmod.Crafts.query.all()}
    sub_labels = {p.pending_label for p in models.PendingItems.query.all()} | {a.active_label for a in models.ActiveItems.query.all()}
    done = {c.output_label for c in models.CompletedCraft.query.all()}
check("B2 crafts older than 14 days trimmed, younger kept", "Fifteen Days Old" not in labels and {"Three Days Old", "One Day Old"} <= labels, labels)
check("B2 sub-items older than 2 days trimmed, younger kept", "old p" not in sub_labels and "old a" not in sub_labels and "young p" in sub_labels, sub_labels)
check("B2 completed crafts older than 14 days trimmed", "Done 15 Days" not in done and "Done 13 Days" in done, done)

# settings from the environment never crash the app
os.environ["GTNH_TEST_INT"] = "abc"
check("B2 env_int: bad value -> default", crafts_mod.env_int("GTNH_TEST_INT", 2, 1) == 2)
os.environ["GTNH_TEST_INT"] = "0"
check("B2 env_int: below minimum -> minimum", crafts_mod.env_int("GTNH_TEST_INT", 2, 1) == 1)
os.environ["GTNH_TEST_INT"] = "7"
check("B2 env_int: good value", crafts_mod.env_int("GTNH_TEST_INT", 2, 1) == 7)
del os.environ["GTNH_TEST_INT"]
check("B2 env_int: unset -> default", crafts_mod.env_int("GTNH_TEST_INT", 2, 1) == 2)

# schema: the model's index names match the live ones (B1 SQL), and the new tables exist
check("B2 sub-item created_time indexes named like live", {i.name for i in models.PendingItems.__table__.indexes} == {"idx_pending_items_created_time"}
      and {i.name for i in models.ActiveItems.__table__.indexes} == {"idx_active_items_created_time"})
if ON_POSTGRES:
    with appmod.app.app_context():
        tables = set(appmod.db.session.execute(appmod.db.text(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")).scalars())
    check("B2 Postgres has feed_status and completed_crafts", {"feed_status", "completed_crafts"} <= tables, tables)
crafts_mod.utc_now_naive = _real_clock

# ---------------------------------------------------------------- B3: inventory history (hourly, changes only, 7 days)
_real_inv_clock = inventory.utc_now_naive
INV_CLOCK = [None]
inventory.utc_now_naive = lambda: INV_CLOCK[0]


def at(day, hour, minute=0):
    return datetime.datetime(2030, 1, day, hour, minute)


def upload_at(when, items):
    INV_CLOCK[0] = when
    r = upload(items)
    assert r.status_code == 200 and r.get_json()["status"] == "Success", r.get_json()
    return r.get_json()


def history(key, days=7):
    return client.get("/inventory/history", query_string={"item_key": key, "days": days})


def pts(key, days=7):
    return [(p["t"][:16], p["size"]) for p in history(key, days).get_json()["points"]]


reset_db()
with appmod.app.app_context():
    for _m in (models.InventoryHistory, models.InventoryLastKnown, models.InventoryTotalsHistory):
        appmod.db.session.query(_m).delete()
    appmod.db.session.commit()
A = lambda n: item("mod:a", n, label="Alpha")
B0 = item("mod:b", 0, craftable=True, label="Beta")
F = lambda n: {"name": "water", "damage": 0, "label": "Water", "size": n, "craftable": False, "tag": None, "kind": "fluid"}
C = lambda n: item("mod:c", n, label="Gamma")

j = upload_at(at(1, 10, 5), [A(100), B0, F(5000)])
check("B3 first commit of the hour writes history", j.get("history_written") is True, j)
check("B3 first point is the baseline", pts("mod:a:0") == [("2030-01-01T10:05", 100)], pts("mod:a:0"))
r = history("mod:a:0")
check("B3 history response shape", r.get_json()["label"] == "Alpha" and r.get_json()["kind"] == "item" and r.get_json()["days"] == 7, r.get_json())
check("B3 fluid key history", pts("fluid:water") == [("2030-01-01T10:05", 5000)] and history("fluid:water").get_json()["kind"] == "fluid", pts("fluid:water"))
check("B3 craftable-only entry at 0 has no history -> 404", history("mod:b:0").status_code == 404)
t = client.get("/inventory/totals-history").get_json()
check("B3 totals row", [(p["items_in_stock"], p["fluids_in_stock"], p["craftables"]) for p in t["points"]] == [(1, 1, 1)], t)

j = upload_at(at(1, 10, 10), [A(50), B0, F(5000)])
check("B3 later commit in the same hour writes nothing", j.get("history_written") is False and pts("mod:a:0") == [("2030-01-01T10:05", 100)], (j, pts("mod:a:0")))

j = upload_at(at(1, 11, 2), [A(50), B0, C(7)])
check("B3 next hour: changed amount recorded", pts("mod:a:0") == [("2030-01-01T10:05", 100), ("2030-01-01T11:02", 50)], pts("mod:a:0"))
check("B3 next hour: new key gets a first point", pts("mod:c:0") == [("2030-01-01T11:02", 7)], pts("mod:c:0"))
check("B3 next hour: vanished key recorded as 0", pts("fluid:water") == [("2030-01-01T10:05", 5000), ("2030-01-01T11:02", 0)], pts("fluid:water"))
upload_at(at(1, 12, 1), [A(50), B0, item("mod:d", 1)]) #mod:d keeps the in-stock count level (a 50% fall would not be recorded)
check("B3 unchanged amount writes no row", pts("mod:a:0") == [("2030-01-01T10:05", 100), ("2030-01-01T11:02", 50)], pts("mod:a:0"))
upload_at(at(1, 13, 0), [A(50), B0, F(10)])
check("B3 a vanished key that comes back gets a point", pts("fluid:water")[-1] == ("2030-01-01T13:00", 10), pts("fluid:water"))
check("B3 totals one row per hour", len(client.get("/inventory/totals-history").get_json()["points"]) == 4)

# the window starts with the amount held at its start
INV_CLOCK[0] = at(2, 10, 30)
check("B3 days=1 starts with the amount at the window start", pts("mod:a:0", 1) == [("2030-01-01T10:30", 100), ("2030-01-01T11:02", 50)], pts("mod:a:0", 1))
for bad in ["0", "8", "abc"]:
    r = client.get(f"/inventory/history?item_key=mod:a:0&days={bad}")
    check(f"B3 history days={bad} -> 400", r.status_code == 400, r.status_code)
    r = client.get(f"/inventory/totals-history?days={bad}")
    check(f"B3 totals-history days={bad} -> 400", r.status_code == 400, r.status_code)
check("B3 history without item_key -> 400", client.get("/inventory/history").status_code == 400)
check("B3 history of an unknown key -> 404", history("never:seen").status_code == 404)

# pruning a week later: keep each key's newest row from before the cutoff; forget keys at 0 for over 7 days
upload_at(at(8, 14, 0), [A(50), B0, F(10)])
check("B3 prune keeps the baseline row and drops older ones", pts("mod:a:0") == [("2030-01-01T14:00", 50)], pts("mod:a:0"))
check("B3 prune keeps the fluid's latest pre-cutoff row only", pts("fluid:water") == [("2030-01-01T14:00", 10)], pts("fluid:water"))
check("B3 key at 0 for over 7 days is forgotten", history("mod:c:0").status_code == 404)
with appmod.app.app_context():
    left = sorted((h.item_key, str(h.t), h.size) for h in models.InventoryHistory.query.all())
check("B3 history rows after prune", left == [("fluid:water", "2030-01-01 13:00:00", 10), ("mod:a:0", "2030-01-01 11:02:00", 50)], left)
t = client.get("/inventory/totals-history").get_json()
check("B3 totals older than 7 days pruned", [p["t"][:16] for p in t["points"]] == ["2030-01-08T14:00"], t)

# a refused commit (drop guard) writes no history
INV_CLOCK[0] = at(8, 15, 0)
r = upload([B0])
with appmod.app.app_context():
    after = (models.InventoryHistory.query.count(), models.InventoryTotalsHistory.query.count())
check("B3 drop-guard refusal writes no history", r.get_json()["status"] == "Refused" and after == (2, 1), (r.get_json(), after))
# review fixes. Forced commit after the refusal above: inventory goes live, but it is not used as the hour's point
with appmod.app.app_context():
    _sid = appmod.InventorySnapshot.query.filter(appmod.InventorySnapshot.committed_at.is_(None)).one().id
j = post("/inventory/commit", {"snapshot_id": _sid, "chunks": 1, "items": 1, "force": True}).get_json()
with appmod.app.app_context():
    after = (models.InventoryHistory.query.count(), models.InventoryTotalsHistory.query.count())
check("B3 forced commit goes live but writes no history", j["status"] == "Success" and j["history_written"] is False and after == (2, 1), (j, after))
j = upload_at(at(8, 15, 5), [B0])
check("B3 the next normal commit in that hour writes it (A and water vanish)", j["history_written"] is True
      and pts("mod:a:0")[-1] == ("2030-01-08T15:05", 0) and pts("fluid:water")[-1] == ("2030-01-08T15:05", 0), (j, pts("mod:a:0")))

# a read over 10% short (but under the 50% guard) is not the hour's point
upload_at(at(8, 16, 0), [item(f"mod:n{i}", 5) for i in range(10)] + [B0])
j = upload_at(at(9, 10, 0), [item(f"mod:n{i}", 5) for i in range(8)] + [B0])
check("B3 a read 20% short is not used as the hour's point", j["history_written"] is False, j)
j = upload_at(at(9, 10, 5), [item(f"mod:n{i}", 5) for i in range(8)] + [B0])
check("B3 ...the next commit (now within 10% of the last) is", j["history_written"] is True and pts("mod:n9:0")[-1] == ("2030-01-09T10:05", 0), (j, pts("mod:n9:0")))

# duplicate keys in one snapshot are summed (and capped to BIGINT)
j = upload_at(at(9, 11, 0), [item(f"mod:n{i}", 5) for i in range(8)] + [B0, item("mod:dup", 3), item("mod:dup", 4), item("mod:big", 2**63 - 1), item("mod:big", 2**63 - 1)])
check("B3 duplicate keys summed, capped", pts("mod:dup:0") == [("2030-01-09T11:00", 7)] and pts("mod:big:0") == [("2030-01-09T11:00", 2**63 - 1)], (j, pts("mod:big:0")))

# a history failure never blocks the inventory: the snapshot goes live, the next commit tries again
_real_record = inventory.record_history
def _boom(snapshot_id, now):
    #a real database error part-way through (after some writes), so the savepoint rollback is what's tested
    appmod.db.session.add(models.InventoryTotalsHistory(t=now, items_in_stock=1, fluids_in_stock=0, craftables=0))
    appmod.db.session.flush()
    appmod.db.session.add(models.InventoryHistory(item_key=None, t=now, size=1))
    appmod.db.session.flush()
inventory.record_history = _boom
EXTRA = [item("mod:dup", 3), item("mod:dup", 4), item("mod:big", 2**63 - 1), item("mod:big", 1)]  #same row count as 11:00
j = upload_at(at(9, 12, 0), [item(f"mod:n{i}", 6) for i in range(8)] + [B0] + EXTRA)
inventory.record_history = _real_record
check("B3 history failure: commit still Success, inventory live", j["history_written"] is False and j.get("history_error") == "IntegrityError"
      and client.get("/inventory").get_json()["updated_at"].startswith("2030-01-09T12:00"), j)
j = upload_at(at(9, 12, 5), [item(f"mod:n{i}", 6) for i in range(8)] + [B0] + EXTRA)
check("B3 ...and the next commit in that hour writes the point", j["history_written"] is True and pts("mod:n0:0")[-1] == ("2030-01-09T12:05", 6), (j, pts("mod:n0:0")))

# ---------------------------------------------------------------- B4: drops, /inventory changes, plain_label, /summary
import common  # noqa: E402
reset_db()
with appmod.app.app_context():
    for _m in (models.InventoryHistory, models.InventoryLastKnown, models.InventoryTotalsHistory,
               models.PendingItems, models.ActiveItems, models.Crafts, models.CompletedCraft, models.FeedStatus):
        appmod.db.session.query(_m).delete()
    appmod.db.session.commit()
inventory._drops_cache.update(entry=None)
inventory._changes_cache.clear()
crafts_mod.utc_now_naive = lambda: CLOCK[0]
CLOCK[0] = at(15, 9, 0)
INV_CLOCK[0] = at(15, 9, 0)


def drops():
    return client.get("/inventory/drops").get_json()


def summary():
    return client.get("/summary").get_json()


def fl(name, n):
    return {"name": name, "damage": 0, "label": name.title(), "size": n, "craftable": False, "tag": None, "kind": "fluid"}


PADS = [item(f"mod:pad{i}", 5) for i in range(20)]  #keeps the in-stock count steady, so every hourly point is recorded
def stock(iron=1000, gold=1000, tiny=50, edge=64, lava=40000, water=15000, gone=500, rising=100, newkey=None):
    rows = [item("mod:iron", iron, label="Iron"), item("mod:gold", gold, label="Gold"), item("mod:tiny", tiny, label="Tiny"),
            item("mod:edge", edge, label="Edge"), fl("lava", lava), item("mod:rising", rising, label="Rising")]
    rows += [fl("water", water)] if water else []
    rows += [item("mod:gone", gone, label="Gone")] if gone else []
    rows += [item("mod:new", newkey, label="New")] if newkey else []
    return rows + PADS
LATER = dict(iron=700, gold=800, tiny=0, edge=48, lava=20000, water=0, gone=0, rising=200, newkey=10)

j = summary()
check("B4 /summary with nothing yet", j == {"status": "Success", "crafts_updated_at": None, "inventory_updated_at": None,
      "history_updated_at": None,
      "stuck_threshold": 5, "totals": {"items_in_stock": 0, "fluids_in_stock": 0, "craftables": 0},
      "counts": {"crafts_in_progress": 0, "stuck": 0, "completed_last_hour": 0, "drops": 0}}, j)
j = drops()
check("B4 drops with no history: empty, settings shown", j == {"status": "Success", "ratio": 0.25, "window_hours": 1, "min_item": 64,
      "min_fluid": 16000, "before_at": None, "after_at": None, "data": []}, j)

upload_at(at(15, 10, 0), stock())
j = drops()
check("B4 drops with one hourly point: nothing to compare yet", j["data"] == [] and j["before_at"] is None
      and j["after_at"].startswith("2030-01-15T10:00"), j)
upload_at(at(15, 10, 40), stock(**LATER))
check("B4 owner decision: a fall in the live snapshot is not a drop until it is an hourly point", drops()["data"] == [], drops())

j = upload_at(at(15, 11, 5), stock(**LATER))
j = drops()
got = [(d["item_key"], d["pct_change"]) for d in j["data"]]
check("B4 drops: 25%+ falls from at least the minimum, biggest fall first",
      got == [("mod:gone:0", -100.0), ("fluid:lava", -50.0), ("mod:iron:0", -30.0), ("mod:edge:0", -25.0)], got)
iron = next(d for d in j["data"] if d["item_key"] == "mod:iron:0")
check("B4 drop row fields", (iron["label"], iron["kind"], iron["before"], iron["after"], iron["before_at"][:16], iron["after_at"][:16])
      == ("Iron", "item", 1000, 700, "2030-01-15T10:00", "2030-01-15T11:05"), iron)
check("B4 drop sparkline points (24 h, changes only)", [(p["t"][:16], p["size"]) for p in iron["points"]]
      == [("2030-01-15T10:00", 1000), ("2030-01-15T11:05", 700)], iron["points"])
lava = next(d for d in j["data"] if d["item_key"] == "fluid:lava")
check("B4 fluid drop uses the fluid minimum and says kind fluid", lava["kind"] == "fluid" and lava["before"] == 40000, lava)
check("B4 not drops: -20%, below the item minimum (50), below the fluid minimum (15000 mB), new key, rise",
      not {"mod:gold:0", "mod:tiny:0", "fluid:water", "mod:new:0", "mod:rising:0"} & {d["item_key"] for d in j["data"]}, got)
with appmod.app.app_context():
    _same = inventory.compute_drops() is inventory.compute_drops()
check("B4 drops answer is cached per pair of points (same object until a new point)", _same)
inventory.MANY_KEYS = 0
inventory._drops_cache.update(entry=None)
_many = drops()
inventory.MANY_KEYS = 500
inventory._drops_cache.update(entry=None)
check("B4 many-keys path: same drops", _many == j and len(_many["data"]) == 4, _many)

# a short live read (30% fewer in stock: under the 50% guard, so it goes live) raises no false drops
r = upload_at(at(15, 11, 30), PADS)
check("B4 a short live read changes nothing in drops", [(d["item_key"], d["pct_change"]) for d in drops()["data"]] == got, drops())
upload_at(at(15, 12, 5), stock(**LATER))
check("B4 an hour later with no further fall: no drops", drops()["data"] == [] and drops()["before_at"].startswith("2030-01-15T11:05"), drops())

# /inventory?change_hours: live amount against the amount at the hourly point change_hours ago
upload_at(at(15, 12, 20), stock(**{**LATER, "iron": 350, "rising": 300}))
INV_CLOCK[0] = at(15, 12, 25)
j = client.get("/inventory?change_hours=1&page_size=50").get_json()
ch = j["changes"]
check("B4 changes: fall, no change, rise", ch["mod:iron:0"] == {"before": 700, "pct": -50.0} and ch["mod:gold:0"] == {"before": 800, "pct": 0.0}
      and ch["fluid:lava"] == {"before": 20000, "pct": 0.0} and ch["mod:rising:0"] == {"before": 200, "pct": 50.0}, ch)
check("B4 changes: null below the minimum (48 items, 10 items, 5 items)", ch["mod:edge:0"] is None and ch["mod:new:0"] is None
      and ch["mod:pad0:0"] is None, ch)
check("B4 changes: one entry per listed item, plus change_hours and history_since", set(ch) == {i["item_key"] for i in j["items"]}
      and j["change_hours"] == 1 and j["history_since"].startswith("2030-01-15T10:00"), (j.get("change_hours"), j.get("history_since")))
j = client.get("/inventory?change_hours=24").get_json()
check("B4 changes before the first hourly point are all null", all(v is None for v in j["changes"].values()) and j["changes"], j["changes"])
check("B4 no change_hours -> no changes field (old shape)", "changes" not in client.get("/inventory").get_json())

j = client.get("/inventory?change_hours=1&sort=change&page_size=50").get_json()
order = [i["item_key"] for i in j["items"]]
check("B4 sort=change: biggest fall first, unchanged by id, rise, then no-change rows last",
      order[:4] == ["mod:iron:0", "mod:gold:0", "fluid:lava", "mod:rising:0"] and all(j["changes"][k] is None for k in order[4:])
      and j["total"] == len(order), order)
j = client.get("/inventory?change_hours=1&sort=change&order=desc&page_size=50").get_json()
order = [i["item_key"] for i in j["items"]]
check("B4 sort=change desc: biggest rise first, nulls still last", order[:4] == ["mod:rising:0", "mod:gold:0", "fluid:lava", "mod:iron:0"]
      and all(j["changes"][k] is None for k in order[4:]), order)
j = client.get("/inventory?change_hours=1&sort=change&page=2&page_size=1").get_json()
check("B4 sort=change pages", [i["item_key"] for i in j["items"]] == ["mod:gold:0"] and list(j["changes"]) == ["mod:gold:0"] and j["total"] > 20, j)
j = client.get("/inventory?change_hours=1&sort=change&kind=fluid").get_json()
check("B4 sort=change respects filters", [i["item_key"] for i in j["items"]] == ["fluid:lava"], j)
# the many-keys path (one grouped pass instead of per-key lookups) gives the same answers
_by_key = client.get("/inventory?change_hours=1&sort=change&page_size=50").get_json()
inventory.MANY_KEYS = 0
inventory._changes_cache.clear()
_grouped = client.get("/inventory?change_hours=1&sort=change&page_size=50").get_json()
inventory.MANY_KEYS = 500
inventory._changes_cache.clear()
check("B4 many-keys path: same changes and order", _grouped["changes"] == _by_key["changes"]
      and [i["item_key"] for i in _grouped["items"]] == [i["item_key"] for i in _by_key["items"]], _grouped["changes"])
j = client.get("/inventory?sort=size&page_size=50").get_json()
_kinds = [i["kind"] for i in j["items"]]
check("B5 sort=size lists items first, then fluids (counts never mixed with mB), each biggest first",
      _kinds == sorted(_kinds, key=lambda k: k != "item") and "fluid" in _kinds and j["items"][-1]["item_key"] == "fluid:lava"
      and [i["size"] for i in j["items"] if i["kind"] == "item"] == sorted([i["size"] for i in j["items"] if i["kind"] == "item"], reverse=True), _kinds)
j = client.get("/inventory?sort=size&order=asc&page_size=50").get_json()
_items = [i["size"] for i in j["items"] if i["kind"] == "item"]
check("B5 sort=size asc: items first (smallest first), then fluids", [i["kind"] for i in j["items"]] == ["item"] * len(_items) + ["fluid"]
      and _items == sorted(_items) and j["items"][0]["kind"] == "item", [(i["kind"], i["size"]) for i in j["items"]])
j = client.get("/inventory?sort=size&kind=fluid").get_json()
check("B5 sort=size with kind=fluid: only fluids", [i["item_key"] for i in j["items"]] == ["fluid:lava"], j)
for qs in ["sort=change", "change_hours=2", "change_hours=abc", "change_hours=1&sort=bogus"]:
    r = client.get("/inventory?" + qs)
    check(f"B4 /inventory?{qs} -> 400", r.status_code == 400, r.get_json())

# the changes cache follows the snapshot: a new upload is reflected at once
upload_at(at(15, 12, 22), stock(**{**LATER, "iron": 140, "rising": 300}))
INV_CLOCK[0] = at(15, 12, 25)
check("B4 changes refresh on a new snapshot", client.get("/inventory?change_hours=1").get_json()["changes"]["mod:iron:0"]
      == {"before": 700, "pct": -80.0})
# ...and on the window passing another hourly point (13:10 - 1 h = 12:10: now the 12:05 point, still 700 for iron)
INV_CLOCK[0] = at(15, 13, 10)
_c = client.get("/inventory?change_hours=24").get_json()["changes"]
check("B4 changes window moves with the clock (24 h before the first point: null)", _c["mod:iron:0"] is None, _c["mod:iron:0"])
INV_CLOCK[0] = at(16, 10, 30)
_c = client.get("/inventory?change_hours=24").get_json()["changes"]
check("B4 ...24 h later the 10:00 point is in reach (before 1000)", _c["mod:iron:0"] == {"before": 1000, "pct": -86.0}, _c["mod:iron:0"])
INV_CLOCK[0] = at(15, 12, 25)
# the full pass (sort=change) is cached per (snapshot, hourly point): it must never answer a plain page after a new snapshot
inventory._changes_cache.clear()
with appmod.app.app_context():
    _pt_before = inventory.changes_point(1)
_j = client.get("/inventory?change_hours=1&sort=change&page_size=50").get_json()
check("B4 full pass cached: iron -80 % against the 700 point", _j["changes"]["mod:iron:0"] == {"before": 700, "pct": -80.0}
      and 1 in inventory._changes_cache, _j["changes"]["mod:iron:0"])
upload_at(at(15, 12, 27), stock(**{**LATER, "iron": 70}))
INV_CLOCK[0] = at(15, 12, 28)
with appmod.app.app_context():
    check("B4 (setup) the hourly point did not move, so only the snapshot id differs", inventory.changes_point(1) == _pt_before)
check("B4 a plain page after a new snapshot shows the NEW pct, not the full pass cached for the old snapshot",
      client.get("/inventory?change_hours=1").get_json()["changes"]["mod:iron:0"] == {"before": 700, "pct": -90.0})
check("B4 ...and so does sort=change", client.get("/inventory?change_hours=1&sort=change&page_size=50").get_json()["changes"]["mod:iron:0"]
      == {"before": 700, "pct": -90.0})
# the per-page cache stays bounded: 10 distinct key sets, at most PAGE_CHANGES_SETS tuple keys kept
inventory._changes_cache.clear()
for _pg in range(1, 11):
    client.get(f"/inventory?change_hours=1&page_size=2&page={_pg}")
_tuple_keys = [k for k in inventory._changes_cache if isinstance(k, tuple)]
check("B4 page cache bounded: 10 distinct page sets leave at most PAGE_CHANGES_SETS tuple keys (and some)",
      0 < len(_tuple_keys) <= inventory.PAGE_CHANGES_SETS, len(_tuple_keys))
_last = tuple(i["item_key"] for i in client.get("/inventory?change_hours=1&page_size=2&page=10").get_json()["items"])
check("B4 ...and the newest page is among those kept", any(k[2] == _last for k in _tuple_keys), _last)

# plain_label: formatting codes are ignored by search and A-Z sort; the label itself is returned unchanged
check("B4 plain_text strips codes; a label of only codes keeps no plain_label", inventory.plain_text("§5Purple §lThing§") == "Purple Thing"
      and inventory.plain_text("§5") is None)
CODED = [item("mod:purple", 3, label="§5Purple §lThing"), item("mod:aard", 3, label="§aAardvark"),
         item("mod:banana", 3, label="Banana")]
upload_at(at(15, 12, 30), stock(**LATER) + CODED)
j = client.get("/inventory?search=purple thing").get_json()
check("B4 search ignores formatting codes, label returned as sent", [i["label"] for i in j["items"]] == ["§5Purple §lThing"], j)
j = client.get("/inventory?sort=label&page_size=3").get_json()
check("B4 A-Z sort ignores formatting codes", [i["label"] for i in j["items"]] == ["§aAardvark", "Banana", "Edge"], j)
with appmod.app.app_context():
    appmod.InventoryItem.query.filter_by(name="mod:banana").update({"plain_label": None})
    appmod.db.session.commit()
j = client.get("/inventory?search=banana").get_json()
check("B4 rows without plain_label (uploaded before B4) still found by label", [i["name"] for i in j["items"]] == ["mod:banana"], j)

# /summary
CLOCK[0] = at(15, 12, 31)
post("/update-crafts", [cpu("Done Soon", 5), cpu("Alpha Craft", 9), cpu("Beta Craft", 9)])
tick()
post("/update-crafts", [cpu("Alpha Craft", 9), cpu("Beta Craft", 9)])
with appmod.app.app_context():
    _feed = appmod.db.session.get(models.FeedStatus, 1)
    appmod.Crafts.query.filter_by(final_label="Alpha Craft", batch_id=_feed.last_craft_batch_id).update({"stuck_count": 7})
    appmod.db.session.commit()
j = summary()
check("B4 /summary counts", j["counts"] == {"crafts_in_progress": 2, "stuck": 1, "completed_last_hour": 1, "drops": len(drops()["data"])}, j)
check("B4 /summary freshness", j["crafts_updated_at"] == iso(CLOCK[0]) and j["inventory_updated_at"].startswith("2030-01-15T12:30")
      and j["history_updated_at"].startswith("2030-01-15T12:05"), j)
check("B4 /summary totals (distinct keys; in stock = above 0)", j["totals"] == {"items_in_stock": 4 + 1 + 3 + 20, "fluids_in_stock": 1,
      "craftables": 0}, j["totals"])
CLOCK[0] = CLOCK[0] + _td(minutes=5)
j = summary()
check("B5 /summary: craft feed over 70 s old -> still the last report's counts (staleness from crafts_updated_at)",
      j["counts"]["crafts_in_progress"] == 2 and j["counts"]["stuck"] == 1, j)
crafts_mod.utc_now_naive = _real_clock

# drops compare clock hours: points drift around the hour, and a point a few seconds under an hour old must still be used
upload_at(at(15, 13, 6), stock(**{**LATER, "iron": 350}) + CODED)
j = drops()
check("B4 drops at 13:06 compare with the 12:05 point", [(d["item_key"], d["pct_change"]) for d in j["data"]] == [("mod:iron:0", -50.0)]
      and j["before_at"].startswith("2030-01-15T12:05"), j)
upload_at(at(15, 14, 2), stock(**{**LATER, "iron": 350}) + CODED)
j = drops()
check("B4 drops at 14:02 compare with 13:06 (under an hour earlier, but the previous clock hour): no drop",
      j["data"] == [] and j["before_at"].startswith("2030-01-15T13:06"), j)
inventory.DROP_WINDOW_HOURS = 2
inventory._drops_cache.update(entry=None)
j = drops()
check("B4 drops window 2: 14:02 compares with the 12:05 point (two clock hours back)",
      [(d["item_key"], d["pct_change"]) for d in j["data"]] == [("mod:iron:0", -50.0)] and j["before_at"].startswith("2030-01-15T12:05")
      and j["window_hours"] == 2, j)
inventory.DROP_WINDOW_HOURS = 1
inventory._drops_cache.update(entry=None)

# settings
os.environ["GTNH_TEST_F"] = "abc"
check("B4 env_float: bad value -> default", common.env_float("GTNH_TEST_F", 0.25, 0.01, 1.0) == 0.25)
os.environ["GTNH_TEST_F"] = "nan"
check("B4 env_float: nan -> default", common.env_float("GTNH_TEST_F", 0.25, 0.01, 1.0) == 0.25)
os.environ["GTNH_TEST_F"] = "5"
check("B4 env_float: clamped to maximum", common.env_float("GTNH_TEST_F", 0.25, 0.01, 1.0) == 1.0)
os.environ["GTNH_TEST_F"] = "0.4"
check("B4 env_float: good value", common.env_float("GTNH_TEST_F", 0.25, 0.01, 1.0) == 0.4)
del os.environ["GTNH_TEST_F"]
inventory.utc_now_naive = _real_inv_clock
reset_db()

# ---------------------------------------------------------------- POST /inventory/query (favorites / ignore, 2026-12-08)
def q(body=None, **kw):
    return client.post("/inventory/query", json=body, **kw)


def keys_of(j):
    return [i["item_key"] for i in j["items"]]


reset_db()
for _m in (models.InventoryHistory, models.InventoryLastKnown, models.InventoryTotalsHistory):
    with appmod.app.app_context():
        appmod.db.session.query(_m).delete()
        appmod.db.session.commit()
j = q({"keys": ["mod:a:0", "mod:b:0"]}).get_json()
check("Q no snapshot: empty reply, missing = every key (deduped, request order)",
      j["total"] == 0 and j["items"] == [] and j["updated_at"] is None and j["missing"] == ["mod:a:0", "mod:b:0"]
      and q({"keys": ["b", "a", "b"]}).get_json()["missing"] == ["b", "a"], j)
check("Q no snapshot, no keys: no 'missing' field", "missing" not in q({}).get_json())

QI = [item(f"q:i{n:02d}", 100 + n, label=f"Item {n:02d}") for n in range(10)] + [
    item("q:zero", 0, craftable=True, label="Zero Fav"),
    item("q:dup", 10, label="Dup A"), item("q:dup", 20, label="Dup B"), #same name, damage and tag = same item_key twice
    {"name": "lava", "damage": 0, "label": "Lava", "size": 50000, "craftable": False, "tag": None, "kind": "fluid"}]
upload(QI)
DUPK = appmod.make_item_key("q:dup", 0, None)
j = q({"page_size": 100}).get_json()
check("Q empty body = GET defaults (in stock only, same reply as GET)",
      j == {**client.get("/inventory?page_size=100").get_json()} and "missing" not in j and j["total"] == 13, j["total"])
j = q({"keys": ["q:i03:0", "q:i05:0"]}).get_json()
check("Q keys filter", sorted(keys_of(j)) == ["q:i03:0", "q:i05:0"] and j["total"] == 2 and j["missing"] == [], j)
j = q({"keys": ["q:zero:0", "q:i01:0"]}).get_json()
check("Q keys: 0-size favorite is returned (include_empty defaults true)", sorted(keys_of(j)) == ["q:i01:0", "q:zero:0"], j)
j = q({"keys": ["q:zero:0"], "include_empty": False}).get_json()
check("Q keys + include_empty=false: 0-size hidden, but not 'missing'", j["items"] == [] and j["missing"] == [], j)
j = q({"keys": ["q:zero:0"], "include_empty": "0"}).get_json()
check("Q include_empty accepts the string forms", j["items"] == [] and j["missing"] == [], j)
j = q({"keys": ["q:i01:0", "nope:0", "fluid:lava", "nope:0"]}).get_json()
check("Q missing: only keys with no row at all, deduped, in request order", j["missing"] == ["nope:0"] and j["total"] == 2, j)
j = q({"keys": ["q:i01:0", "fluid:lava"], "kind": "fluid", "search": "zzz"}).get_json()
check("Q missing ignores kind/search filters", j["items"] == [] and j["missing"] == [], j)
j = q({"keys": []}).get_json()
check("Q keys=[] -> no rows, missing []", j["items"] == [] and j["total"] == 0 and j["missing"] == [], j)
j = q({"keys": [DUPK, "q:i01:0"]}).get_json()
check("Q duplicate item_key (two rows, one key) -> both rows, no error",
      j["total"] == 3 and keys_of(j).count(DUPK) == 2 and j["missing"] == [], j)
j = q({"keys": [DUPK], "change_hours": 1, "sort": "change"})
check("Q duplicate key with changes: ok", j.status_code == 200 and set(j.get_json()["changes"]) == {DUPK}, j.get_json())

j = q({"exclude": [f"q:i{n:02d}:0" for n in range(5)], "page_size": 4, "sort": "label"}).get_json()
check("Q exclude: total drops and pages stay full",
      j["total"] == 8 and len(j["items"]) == 4 and not set(keys_of(j)) & {f"q:i{n:02d}:0" for n in range(5)}, j)
j2 = q({"exclude": [f"q:i{n:02d}:0" for n in range(5)], "page_size": 4, "page": 2}).get_json()
check("Q exclude: page 2 full, no overlap, no gaps", len(j2["items"]) == 4 and not set(keys_of(j)) & set(keys_of(j2)), j2)
j = q({"keys": ["q:i01:0", "q:i02:0", "q:i03:0"], "exclude": ["q:i02:0", "never:0"]}).get_json()
check("Q keys + exclude", sorted(keys_of(j)) == ["q:i01:0", "q:i03:0"] and j["total"] == 2 and j["missing"] == [], j)
j = q({"exclude": ["q:i01:0", "q:i01:0"]}).get_json()
check("Q exclude with a duplicate entry is fine", j["total"] == 12, j)
j = q({"exclude": []}).get_json()
check("Q exclude=[] changes nothing", j["total"] == 13, j)
big = [f"x:{n}:0" for n in range(2000)]
check("Q exclude of exactly 2000 keys accepted", q({"exclude": big}).status_code == 200)
check("Q keys of exactly 500 accepted", q({"keys": big[:500]}).status_code == 200)
j = q({"exclude": big[:1999] + ["q:i00:0"], "include_empty": True}).get_json()
check("Q 2000 excludes (chunked) still apply", "q:i00:0" not in keys_of(j) and j["total"] == 13, j["total"])
j = q({"keys": ["q:i01:0"], "page": "1", "page_size": "5"}).get_json()
check("Q numeric strings accepted for page/page_size", j["page"] == 1 and j["page_size"] == 5, j)
j = q({"page": 2, "page_size": 5, "sort": "size", "order": "asc"}).get_json()
check("Q JSON numbers and sort/order work like GET", j == client.get("/inventory?page=2&page_size=5&sort=size&order=asc").get_json(), j)
j = q({"kind": "fluid"}).get_json()
check("Q kind and search", keys_of(j) == ["fluid:lava"] and keys_of(q({"search": "item 03"}).get_json()) == ["q:i03:0"])
j = q({"page": None, "sort": None, "keys": None, "exclude": None, "search": None}).get_json()
check("Q null fields count as absent", j["total"] == 13 and "missing" not in j, j)
_r = q({}, headers={"Origin": "http://example.test"})
check("Q is public (no key needed) and CORS-open", _r.status_code == 200 and _r.headers.get("Access-Control-Allow-Origin") in ("*", "http://example.test"), dict(_r.headers))
_r = client.options("/inventory/query", headers={"Origin": "http://example.test", "Access-Control-Request-Method": "POST",
                                                 "Access-Control-Request-Headers": "content-type"})
check("Q CORS preflight allows POST with Content-Type", _r.status_code in (200, 204) and _r.headers.get("Access-Control-Allow-Origin") in ("*", "http://example.test")
      and "content-type" in _r.headers.get("Access-Control-Allow-Headers", "").lower(), (_r.status_code, dict(_r.headers)))

# sort=change with exclude, on real history
_qclock = inventory.utc_now_naive
inventory.utc_now_naive = lambda: INV_CLOCK[0]
reset_db()
for _m in (models.InventoryHistory, models.InventoryLastKnown, models.InventoryTotalsHistory):
    with appmod.app.app_context():
        appmod.db.session.query(_m).delete()
        appmod.db.session.commit()
CH = lambda a, b, c: [item("c:a", a, label="A"), item("c:b", b, label="B"), item("c:c", c, label="C"), item("c:d", 1000, label="D")]
upload_at(at(20, 10, 5), CH(1000, 1000, 1000))
upload_at(at(20, 11, 5), CH(500, 900, 1100))
INV_CLOCK[0] = at(20, 11, 30)
j = q({"change_hours": 1, "sort": "change"}).get_json()
check("Q sort=change baseline (same as GET)", keys_of(j) == ["c:a:0", "c:b:0", "c:d:0", "c:c:0"]
      and j == client.get("/inventory?change_hours=1&sort=change").get_json(), keys_of(j))
j = q({"change_hours": 1, "sort": "change", "exclude": ["c:a:0"], "page_size": 2}).get_json()
check("Q sort=change + exclude: total and page computed after the filter; changes only for listed rows",
      keys_of(j) == ["c:b:0", "c:d:0"] and j["total"] == 3 and set(j["changes"]) == {"c:b:0", "c:d:0"}
      and j["changes"]["c:b:0"]["pct"] == -10.0, j)
j = q({"change_hours": "1", "sort": "change", "order": "desc", "keys": ["c:a:0", "c:c:0", "gone:0"]}).get_json()
check("Q sort=change + keys + missing", keys_of(j) == ["c:c:0", "c:a:0"] and j["missing"] == ["gone:0"], j)
inventory.utc_now_naive = _qclock

# validation: same messages as GET, 400 JSON
def bad(name, body, text=None, raw=None):
    r = q(body) if raw is None else client.post("/inventory/query", data=raw, content_type="application/json")
    j = r.get_json(silent=True)
    check(f"Q 400: {name}", r.status_code == 400 and isinstance(j, dict) and j.get("status") == "Error"
          and (text is None or text in j.get("message", "")), (r.status_code, j))


bad("body is a list", [1, 2], "JSON object")
bad("body is a string", "x", "JSON object")
bad("body is null", None, "JSON object")
bad("malformed JSON", None, "JSON object", raw="{not json")
bad("empty body", None, "JSON object", raw="")
bad("keys not a list", {"keys": "q:i01:0"}, "'keys' must be a list")
bad("keys an object", {"keys": {"a": 1}}, "'keys' must be a list")
bad("exclude not a list", {"exclude": 5}, "'exclude' must be a list")
bad("keys non-string", {"keys": ["a", 5]}, "keys[1]")
bad("keys null element", {"keys": [None]}, "keys[0]")
bad("exclude non-string", {"exclude": [["a"]]}, "exclude[0]")
bad("keys empty string", {"keys": [""]}, "keys[0]")
bad("exclude empty string", {"exclude": ["ok", ""]}, "exclude[1]")
bad("keys NUL", {"keys": ["a\u0000b"]}, "keys[0]")
bad("exclude NUL", {"exclude": ["a\u0000b"]}, "exclude[0]")
bad("keys too long (321)", {"keys": ["k" * 321]}, "keys[0]")
bad("exclude too long (321)", {"exclude": ["k" * 321]}, "exclude[0]")
check("Q key of exactly 320 characters accepted", q({"keys": ["k" * 320]}).get_json()["missing"] == ["k" * 320])
bad("501 keys", {"keys": [f"k{n}" for n in range(501)]}, "at most 500")
bad("2001 exclude", {"exclude": [f"k{n}" for n in range(2001)]}, "at most 2000")
bad("page 0", {"page": 0}, "'page' must be 1 to")
bad("page_size 0", {"page_size": 0}, "'page_size'")
bad("page fractional", {"page": 1.5}, "Parameter 'page' must be an integer")
bad("page non-numeric string", {"page": "abc"}, "Parameter 'page' must be an integer")
bad("page bool", {"page": True}, "Parameter 'page' must be an integer")
bad("page list", {"page": [1]}, "Parameter 'page' must be an integer")
bad("page_size object", {"page_size": {}}, "Parameter 'page_size' must be an integer")
bad("page huge", {"page": 10**30}, "'page' must be 1 to")
bad("change_hours 5", {"change_hours": 5}, "'change_hours' must be 1, 24 or 168")
bad("change_hours bool", {"change_hours": True}, "'change_hours'")
bad("change_hours 1.5", {"change_hours": 1.5}, "'change_hours'")
bad("sort bad", {"sort": "nope"}, "'sort' must be")
bad("sort list", {"sort": ["size"]}, "'sort' must be")
bad("sort=change without change_hours", {"sort": "change"}, "needs 'change_hours'")
bad("order bad", {"order": "up"}, "'order' must be")
bad("include_empty bad", {"include_empty": "maybe"}, "'include_empty' must be")
bad("include_empty number 2", {"include_empty": 2}, "'include_empty' must be")
bad("kind bad", {"kind": "gas"}, "'kind' must be")
bad("search not a string", {"search": 5}, "'search' must be a string")
bad("search NUL", {"search": "a\u0000"}, "NUL")
bad("keys lone surrogate", None, "keys[0]", raw='{"keys": ["a\\ud800"]}')
bad("exclude lone surrogate", None, "exclude[1]", raw='{"exclude": ["ok", "\\udc00b"]}')
bad("search lone surrogate", None, "valid UTF-8", raw='{"search": "x\\ud800"}')
check("Q a valid surrogate pair (emoji) is accepted", client.post("/inventory/query", data='{"keys": ["a\\ud83d\\ude00"]}',
      content_type="application/json").status_code == 200)
_deep = "[" * 100000 + "]" * 100000
bad("deeply nested JSON (query)", None, "JSON object", raw=_deep)
_r = client.post("/inventory/chunk", data=_deep, content_type="application/json", headers=H)
check("deeply nested JSON on /inventory/chunk: 400 JSON, not 500", _r.status_code == 400 and _r.get_json()["status"] == "Error", _r.status_code)
check("Q 400 body has the usual shape", q([]).get_json().get("status") == "Error")
check("Q GET on the POST route: 405", client.get("/inventory/query").status_code == 405)

# GET unchanged
upload(QI)
check("Q GET /inventory ignores keys/exclude and has no 'missing'",
      client.get("/inventory?keys=q:i01:0&exclude=q:i01:0").get_json()["total"] == 13
      and "missing" not in client.get("/inventory").get_json())
check("Q GET errors unchanged", client.get("/inventory?page=x").get_json()["message"] == "Parameter 'page' must be an integer."
      and client.get("/inventory?include_empty=maybe").status_code == 400 and client.get("/craftables?kind=gas").status_code == 400)
check("Q GET /craftables unchanged", client.get("/craftables").status_code == 200)
reset_db()

# ---------------------------------------------------------------- POST /inventory/query sparkline (Watched panel, 2026-12-08)
def sp(body, **kw):
    return q({"sparkline": True, **body}, **kw)


def wipe_history():
    reset_db()
    with appmod.app.app_context():
        for _m in (models.InventoryHistory, models.InventoryLastKnown, models.InventoryTotalsHistory):
            appmod.db.session.query(_m).delete()
        appmod.db.session.commit()


def sp_rows(a, b):
    return [item("sp:a", a, label="Spark A"), item("sp:b", b, label="Spark B")] + [item(f"sp:pad{i}", 5) for i in range(20)]


wipe_history()
j = sp({"keys": ["sp:a:0", "sp:nohist:0"]}).get_json()
check("SP no snapshot, no history: every key -> [], points_until null", j.get("points") == {"sp:a:0": [], "sp:nohist:0": []}
      and j.get("points_until") is None and j["items"] == [], j)

inventory.utc_now_naive = lambda: INV_CLOCK[0]
upload_at(at(18, 8, 0), sp_rows(500, 50))
upload_at(at(20, 10, 0), sp_rows(100, 50))
upload_at(at(20, 11, 5), sp_rows(80, 50))
upload_at(at(20, 12, 5), sp_rows(80, 60))
INV_CLOCK[0] = at(20, 12, 10)
SPK = ["sp:a:0", "sp:b:0", "sp:nohist:0", "sp:a:0"] #duplicate key, one key with no history
j = sp({"keys": SPK}).get_json()
tp = {k: [(p["t"][:16], p["size"]) for p in v] for k, v in j["points"].items()}
check("SP points: start point at the window start, then changes only, ordered; no history -> []",
      tp == {"sp:a:0": [("2030-01-19T12:05", 500), ("2030-01-20T10:00", 100), ("2030-01-20T11:05", 80)],
             "sp:b:0": [("2030-01-19T12:05", 50), ("2030-01-20T12:05", 60)], "sp:nohist:0": []}, tp)
check("SP every requested key once, in request order; points_until = latest hourly point",
      list(j["points"]) == ["sp:a:0", "sp:b:0", "sp:nohist:0"] and j["points_until"].startswith("2030-01-20T12:05"), (list(j["points"]), j["points_until"]))
check("SP the usual fields are unchanged next to the new ones", j["total"] == 2 and j["missing"] == ["sp:nohist:0"]
      and sorted(keys_of(j)) == ["sp:a:0", "sp:b:0"], j)
j = sp({"keys": ["sp:a:0", "sp:b:0"], "page_size": 1, "sort": "size", "kind": "fluid"}).get_json()
check("SP points cover every requested key even when paged out or filtered out", j["items"] == [] and set(j["points"]) == {"sp:a:0", "sp:b:0"}
      and len(j["points"]["sp:a:0"]) == 3, j)
j = sp({"keys": ["sp:a:0", "sp:b:0"], "page_size": 1, "page": 2}).get_json()
check("SP page 2 leaves the points out", "points" not in j and "points_until" not in j and len(j["items"]) == 1, j)
check("SP sparkline false/null/absent: no points field", all("points" not in q({"keys": ["sp:a:0"], **extra}).get_json()
      for extra in ({}, {"sparkline": False}, {"sparkline": None})))
check("SP GET /inventory has no points field", "points" not in client.get("/inventory").get_json())
check("SP empty keys list: points {} and points_until", sp({"keys": []}).get_json()["points"] == {}
      and sp({"keys": []}).get_json()["points_until"].startswith("2030-01-20T12:05"))
inventory._sparkline_cache["entries"] = {}
_one = sp({"keys": SPK}).get_json()["points"]
inventory._sparkline_cache["entries"] = {} #else the second call is a cache hit and compares nothing
_saved_many = inventory.SPARKLINE_MANY_KEYS
inventory.SPARKLINE_MANY_KEYS = 0
_many = sp({"keys": SPK}).get_json()["points"]
inventory.SPARKLINE_MANY_KEYS = _saved_many
inventory._sparkline_cache["entries"] = {}
check("SP many-keys path gives the same points", _many == _one and len(_one["sp:a:0"]) == 3, _many)
check("SP 500 keys accepted", len(sp({"keys": [f"sp:k{n}:0" for n in range(500)]}).get_json()["points"]) == 500)
bad("sparkline without keys", {"sparkline": True}, "needs 'keys'")
bad("sparkline true with keys null", {"sparkline": True, "keys": None}, "needs 'keys'")
for _v in ("true", 1, 0, "yes", [], {}, 1.5):
    bad(f"sparkline not a bool ({_v!r})", {"keys": ["a"], "sparkline": _v}, "'sparkline' must be true or false")
bad("sparkline not a bool, no keys", {"sparkline": "true"}, "'sparkline' must be")
# a key first stocked inside the window starts at 0 when the history reaches back past the window start
inventory._sparkline_cache["entries"] = {}
upload_at(at(20, 13, 5), sp_rows(80, 60) + [item("sp:new", 777, label="Spark New")])
INV_CLOCK[0] = at(20, 13, 10)
j = sp({"keys": ["sp:new:0", "sp:nohist:0"]}).get_json()
tp = {k: [(p["t"][:16], p["size"]) for p in v] for k, v in j["points"].items()}
check("SP key first seen in the window: 0 at the window start, then its first amount; no history at all stays []",
      tp == {"sp:new:0": [("2030-01-19T13:05", 0), ("2030-01-20T13:05", 777)], "sp:nohist:0": []}, tp)
upload_at(at(20, 14, 5), sp_rows(80, 60) + [item("sp:new", 777, label="Spark New"), item("sp:edge", 40, label="Edge")])
upload_at(at(21, 14, 5), sp_rows(80, 60) + [item("sp:new", 777, label="Spark New"), item("sp:edge", 45, label="Edge")])
INV_CLOCK[0] = at(21, 14, 10)
j = sp({"keys": ["sp:edge:0", "sp:new:0"]}).get_json()
tp = {k: [(p["t"][:16], p["size"]) for p in v] for k, v in j["points"].items()}
check("SP a point exactly at the window start is the start point (no extra 0, no duplicate); a flat key keeps its one start point",
      tp == {"sp:edge:0": [("2030-01-20T14:05", 40), ("2030-01-21T14:05", 45)], "sp:new:0": [("2030-01-20T14:05", 777)]}, tp)

# cache: same key set (any order) and same latest point -> no new lookups; a new hourly point -> recomputed
_calls = [0]
_real_sizes = inventory.sizes_as_of
inventory.sizes_as_of = lambda *a, **kw: (_calls.__setitem__(0, _calls[0] + 1), _real_sizes(*a, **kw))[1]
inventory._sparkline_cache["entries"] = {}
_a = sp({"keys": ["sp:edge:0", "sp:new:0"]}).get_json()
_b = sp({"keys": ["sp:new:0", "sp:edge:0"]}).get_json()
check("SP cached per key set: second call (keys reordered) does no lookups, same points",
      _calls[0] == 1 and _b["points"] == _a["points"], _calls)
upload_at(at(21, 15, 5), sp_rows(80, 60) + [item("sp:new", 777, label="Spark New"), item("sp:edge", 50, label="Edge")])
_c = sp({"keys": ["sp:edge:0", "sp:new:0"]}).get_json()
check("SP a new hourly point invalidates the cache", _calls[0] == 2 and _c["points"]["sp:edge:0"][-1]["size"] == 50, _c)
for _n in range(12):
    sp({"keys": [f"sp:x{_n}:0"]})
check("SP cache stays bounded", len(inventory._sparkline_cache["entries"]) <= inventory.SPARKLINE_CACHE_SETS, len(inventory._sparkline_cache["entries"]))
inventory.sizes_as_of = _real_sizes

# a history younger than the window: the amount before the first point is unknown, so no 0 is invented
wipe_history()
inventory._sparkline_cache["entries"] = {}
upload_at(at(20, 10, 0), sp_rows(100, 50))
upload_at(at(20, 11, 5), sp_rows(80, 50) + [item("sp:new", 7, label="Spark New")])
INV_CLOCK[0] = at(20, 11, 10)
j = sp({"keys": ["sp:a:0", "sp:new:0"]}).get_json()
tp = {k: [(p["t"][:16], p["size"]) for p in v] for k, v in j["points"].items()}
check("SP history younger than 24 h: no invented 0 start, no start point at all",
      tp == {"sp:a:0": [("2030-01-20T10:00", 100), ("2030-01-20T11:05", 80)], "sp:new:0": [("2030-01-20T11:05", 7)]}, tp)

# 500 keys that all have history, all changed inside the window: grouped path, same answer as the per-key path
wipe_history()
inventory._sparkline_cache["entries"] = {}
def many_rows(add):
    return [item(f"sp:m{n:03d}", 100 + n + add, label=f"M {n:03d}") for n in range(500)] + [item(f"sp:pad{i}", 5) for i in range(20)]
for _when, _add in ((at(18, 8, 0), 0), (at(20, 10, 0), 1), (at(20, 11, 5), 2)):
    INV_CLOCK[0] = _when
    _r = upload(many_rows(_add), chunk_size=200)
    assert _r.status_code == 200, _r.get_json()
INV_CLOCK[0] = at(20, 11, 10)
MK = [f"sp:m{n:03d}:0" for n in range(500)]
_t0 = datetime.datetime.now()
j = sp({"keys": MK, "page_size": 1000}).get_json()
_secs = (datetime.datetime.now() - _t0).total_seconds()
want = {f"sp:m{n:03d}:0": [("2030-01-19T11:05", 100 + n), ("2030-01-20T10:00", 101 + n), ("2030-01-20T11:05", 102 + n)] for n in range(500)}
got = {k: [(p["t"][:16], p["size"]) for p in v] for k, v in j["points"].items()}
check(f"SP 500 keys with history: every key has its 3 points ({_secs:.2f} s on this database)", got == want and len(j["items"]) == 500, len(got))
inventory._sparkline_cache["entries"] = {}
_old = inventory.SPARKLINE_MANY_KEYS
inventory.SPARKLINE_MANY_KEYS = 10 ** 6 #force the per-key path
_slow = sp({"keys": MK}).get_json()["points"]
inventory.SPARKLINE_MANY_KEYS = _old
check("SP 500 keys: per-key path gives the same points as the grouped path", _slow == j["points"])
inventory._sparkline_cache["entries"] = {}
inventory.utc_now_naive = _real_inv_clock
reset_db()

# ---------------------------------------------------------------- gzip, ETag/304, keys_only (bandwidth reduction)
import gzip as _gzip  # noqa: E402
reset_db()
inventory.utc_now_naive = lambda: at(20, 12, 0)
_r = upload([item(f"bw:i{n:03d}", 10 + n, label=f"BW {n:03d}") for n in range(60)] + [item("bw:zero", 0, craftable=True, label="Zero")], chunk_size=100)
assert _r.status_code == 200, _r.get_json()
BIG = "/inventory?page_size=1000"
plain = client.get(BIG)
check("BW no Accept-Encoding: plain body, no Content-Encoding", plain.status_code == 200 and "Content-Encoding" not in plain.headers and len(plain.data) > 500)
check("BW plain reply still varies on Accept-Encoding and carries ETag + no-cache",
      "Accept-Encoding" in plain.headers.get("Vary", "") and plain.headers["ETag"].startswith('W/"') and plain.headers["Cache-Control"] == "no-cache")
gz = client.get(BIG, headers={"Accept-Encoding": "gzip, deflate, br"})
check("BW gzip: encoded, Content-Length right, decompresses to the plain body",
      gz.headers.get("Content-Encoding") == "gzip" and int(gz.headers["Content-Length"]) == len(gz.data)
      and _gzip.decompress(gz.data) == plain.data and len(gz.data) < len(plain.data) // 2, (len(gz.data), len(plain.data)))
check("BW gzip and plain share one ETag (computed from the uncompressed body)", gz.headers["ETag"] == plain.headers["ETag"])
_cv = client.get(BIG, headers={"Origin": "https://x.example", "Accept-Encoding": "gzip"}).headers.getlist("Vary")
check("BW Vary keeps CORS Origin and adds Accept-Encoding together", {v.strip() for h in _cv for v in h.split(",")} >= {"Origin", "Accept-Encoding"}, _cv)
check("BW gzip;q=0 means no gzip", "Content-Encoding" not in client.get(BIG, headers={"Accept-Encoding": "gzip;q=0, br"}).headers)
check("BW Accept-Encoding without gzip (br, identity): plain", "Content-Encoding" not in client.get(BIG, headers={"Accept-Encoding": "br, identity"}).headers)
check("BW Accept-Encoding: * counts as gzip", client.get(BIG, headers={"Accept-Encoding": "*"}).headers.get("Content-Encoding") == "gzip")
small = client.get("/summary", headers={"Accept-Encoding": "gzip"})
check("BW small body (<= 500 B) is not compressed", small.status_code == 200 and "Content-Encoding" not in small.headers and len(small.data) <= 500, len(small.data))
_err = client.get("/inventory?page=0&page_size=1", headers={"Accept-Encoding": "gzip"})
check("BW small JSON error stays plain", _err.status_code == 400 and "Content-Encoding" not in _err.headers and _err.get_json()["status"] == "Error")
import http_cache  # noqa: E402
with appmod.app.test_request_context("/x", headers={"Accept-Encoding": "gzip"}):
    _bigerr = http_cache.shrink_response(appmod.app.make_response(common.error_reply("x" * 2000, 400)))
check("BW big JSON error (400) is gzipped and still decodes",
      _bigerr.status_code == 400 and _bigerr.headers.get("Content-Encoding") == "gzip" and _gzip.decompress(_bigerr.data)[:1] == b"{")
check("BW 404 JSON error from the app keeps working with gzip", client.get("/api/crafts/999999", headers={"Accept-Encoding": "gzip"}).status_code == 404)
# a body over 500 B through a request WITHOUT Accept-Encoding (what the in-game client sends) is plain
_game = client.post("/inventory/query", json={"page_size": 1000}, headers={**H})
check("BW request without Accept-Encoding gets plain JSON that parses", _game.status_code == 200 and "Content-Encoding" not in _game.headers and _game.get_json()["total"] == 60)

# ETag / 304
tag = plain.headers["ETag"]
r304 = client.get(BIG, headers={"If-None-Match": tag})
check("BW 304 on matching If-None-Match: empty body, ETag/Vary/Cache-Control kept", r304.status_code == 304 and r304.data == b""
      and r304.headers["ETag"] == tag and "Accept-Encoding" in r304.headers["Vary"] and r304.headers["Cache-Control"] == "no-cache")
check("BW 304 keeps CORS headers", client.get(BIG, headers={"If-None-Match": tag, "Origin": "https://x.example"}).headers.get("Access-Control-Allow-Origin") == "https://x.example")
check("BW 304 is not gzipped / has no body even with Accept-Encoding", client.get(BIG, headers={"If-None-Match": tag, "Accept-Encoding": "gzip"}).data == b"")
check("BW 304 also when the client's copy was tagged weak 'W/' and in a list", client.get(BIG, headers={"If-None-Match": 'W/"nope", ' + tag}).status_code == 304)
check("BW If-None-Match: * gives 304", client.get(BIG, headers={"If-None-Match": "*"}).status_code == 304)
r200 = client.get(BIG, headers={"If-None-Match": 'W/"stale"'})
check("BW 200 with the full body on a mismatch", r200.status_code == 200 and r200.data == plain.data)
check("BW 304 works for a small body too", client.get("/summary", headers={"If-None-Match": small.headers["ETag"]}).status_code == 304)
check("BW POST never 304 and has no ETag", post("/inventory/query", {"page_size": 5}, headers={"If-None-Match": "*"}).status_code == 200
      and "ETag" not in post("/inventory/query", {"page_size": 5}).headers)
check("BW error replies get no ETag (never 304)", "ETag" not in _err.headers and client.get("/inventory?page=0", headers={"If-None-Match": "*"}).status_code == 400)
INV_CLOCK[0] = at(20, 12, 30)
_r = upload([item(f"bw:i{n:03d}", 11 + n, label=f"BW {n:03d}") for n in range(60)], chunk_size=100)
check("BW ETag changes when the data changes", _r.status_code == 200 and client.get(BIG, headers={"If-None-Match": tag}).status_code == 200)
check("BW upload replies (what the game reads) are plain without Accept-Encoding", "Content-Encoding" not in _r.headers)

# keys_only
reset_db()
inventory.utc_now_naive = lambda: at(20, 13, 0)
ALLK = [f"ko:a{n}:0" for n in range(30)] + ["ko:b:0", "ko:c:0", "fluid:ko:fl", "ko:nope:0"] #every key the test table can hold (+1 absent)
check("KO empty table: zero total, no keys, no items", post("/inventory/query", {"keys_only": True, "keys": ALLK}).get_json()
      == {"status": "Success", "updated_at": None, "total": 0, "matched_keys": []})
_rows = [item(f"ko:a{n}", 5 + n, label=f"Alpha {n}") for n in range(30)] + [item("ko:b", 0, craftable=True, label="Beta Empty"), item("ko:c", 9, label="Gamma"),
         item("ko:fl", 100, label="Fluid Alpha")]
_rows[-1]["kind"] = "fluid"
_r = upload(_rows, chunk_size=100)
assert _r.status_code == 200, _r.get_json()
ko = post("/inventory/query", {"keys_only": True, "keys": ALLK}).get_json()
check("KO shape: status, updated_at, total, matched_keys and nothing else", set(ko) == {"status", "updated_at", "total", "matched_keys"} and ko["updated_at"], list(ko))
full = post("/inventory/query", {"page_size": 1000, "keys": ALLK}).get_json()
check("KO matched_keys equal the distinct keys of the full reply and total matches", sorted(ko["matched_keys"]) == sorted({i["item_key"] for i in full["items"]})
      and ko["total"] == full["total"] == len(full["items"]), (ko["total"], full["total"]))
check("KO include_empty:false hides the empty row like the normal query", "ko:b:0" not in post("/inventory/query", {"keys_only": True, "keys": ALLK, "include_empty": False}).get_json()["matched_keys"] and "ko:b:0" in ko["matched_keys"])
check("KO include_empty:true adds the empty row", "ko:b:0" in post("/inventory/query", {"keys_only": True, "keys": ALLK, "include_empty": True}).get_json()["matched_keys"])
ko_s = post("/inventory/query", {"keys_only": True, "keys": ALLK, "search": "alpha"}).get_json()
check("KO search + kind filters apply", ko_s["total"] == 31 and len(ko_s["matched_keys"]) == 31
      and post("/inventory/query", {"keys_only": True, "keys": ALLK, "search": "alpha", "kind": "fluid"}).get_json()["matched_keys"] == ["fluid:ko:fl"], ko_s["total"])
_ign = [f"ko:a{n}:0" for n in range(20)]
ko_k = post("/inventory/query", {"keys_only": True, "keys": _ign + ["ko:nope:0"]}).get_json()
check("KO with keys counts only the matching ones (the dashboard's hidden count), unknown key ignored", sorted(ko_k["matched_keys"]) == sorted(_ign) and ko_k["total"] == 20 and "missing" not in ko_k)
check("KO exclude applies", len(post("/inventory/query", {"keys_only": True, "keys": ALLK, "exclude": _ign}).get_json()["matched_keys"]) == 13)
check("KO not paged: page_size 1 still lists every key", len(post("/inventory/query", {"keys_only": True, "keys": ALLK, "page_size": 1}).get_json()["matched_keys"]) == 33)
check("KO false / null behave like absent", "items" in post("/inventory/query", {"keys_only": False}).get_json() and "items" in post("/inventory/query", {"keys_only": None}).get_json())
check("KO without the field is unchanged (no matched_keys)", "matched_keys" not in post("/inventory/query", {}).get_json())
for _bad in ("true", 1, 0, [], {}, "yes"):
    _rb = post("/inventory/query", {"keys_only": _bad})
    check(f"KO {_bad!r} is rejected with 400", _rb.status_code == 400 and "keys_only" in _rb.get_json()["message"])
check("KO with sparkline is rejected", post("/inventory/query", {"keys_only": True, "keys": ["ko:c:0"], "sparkline": True}).status_code == 400)
check("KO invalid filter is still validated", post("/inventory/query", {"keys_only": True, "keys": ALLK, "kind": "bogus"}).status_code == 400)
inventory.utc_now_naive = _real_inv_clock
reset_db()

# /get-crafts?latest=true must have a stable body (so the ETag can match) with the REAL clock
import time as _time  # noqa: E402
reset_db()
_real_crafts_clock = crafts_mod.utc_now_naive
crafts_mod.utc_now_naive = lambda: datetime.datetime.utcnow()
_cr = post("/update-crafts", [{"cpu_name": "c", "isBusy": True, "finalOutput": {"label": "Out", "size": 10},
                               "pendingItems": [{"label": "p", "size": 5}], "activeItems": []}])
assert _cr.status_code == 200, _cr.get_json()
_g1 = client.get("/get-crafts?latest=true")
_time.sleep(0.05)
_g2 = client.get("/get-crafts?latest=true", headers={"If-None-Match": _g1.headers["ETag"]})
check("GC latest=true: same ETag on a second call (real clock), second call with If-None-Match is 304", _g1.status_code == 200 and _g2.status_code == 304
      and _g2.headers["ETag"] == _g1.headers["ETag"], (_g1.status_code, _g2.status_code))
_gj = _g1.get_json()
check("GC latest=true: from and to keys stay, as null", "from" in _gj and "to" in _gj and _gj["from"] is None and _gj["to"] is None and len(_gj["data"]) == 1)
_gw = client.get("/get-crafts?latest=true&from=2020-01-01T00:00:00%2B00:00").get_json()
check("GC explicit from still echoed (to too)", _gw["from"] is not None and _gw["to"] is not None)
check("GC without latest still echoes from/to", client.get("/get-crafts").get_json()["from"] is not None)
crafts_mod.utc_now_naive = _real_crafts_clock
reset_db()

# gzip scope: never the game's writes, only reads
reset_db()
inventory.utc_now_naive = lambda: at(20, 14, 0)
GZH = {**H, "Accept-Encoding": "gzip"}
_many = [{"cpu_name": f"c{n}", "isBusy": True, "finalOutput": {"label": "x", "size": "bad"}, "pendingItems": [], "activeItems": []} for n in range(40)]
_w = client.post("/update-crafts", json=_many, headers=GZH)
check("GZ write endpoint reply over 500 B stays plain with Accept-Encoding: gzip", len(_w.data) > 500 and "Content-Encoding" not in _w.headers and _w.get_json() is not None, (_w.status_code, len(_w.data)))
_w2 = client.post("/inventory/chunk", json={"snapshot_id": 1, "seq": 0, "items": [{"name": "a" * 3000}]}, headers=GZH)
_w3 = client.post("/inventory/begin", json={}, headers={"X-API-Key": "wrong", "Accept-Encoding": "gzip"})
check("GZ other write replies stay plain", "Content-Encoding" not in _w2.headers and "Content-Encoding" not in _w3.headers)
_q = client.post("/inventory/query", json={"page_size": 1000, "sort": "x" * 600}, headers={"Accept-Encoding": "gzip"})
check("GZ POST /inventory/query without a key is still compressed when big", _q.status_code == 400 or "Content-Encoding" in _q.headers or len(_q.data) <= 500)
_q2 = client.post("/inventory/query", json={"page_size": 1000}, headers=GZH)
check("GZ a request with X-API-Key is never gzipped, even on a read path", "Content-Encoding" not in _q2.headers)
_up = upload([item(f"gz:i{n}", 10 + n, label=f"GZ {n:03d}") for n in range(60)], chunk_size=100)
_q3 = client.post("/inventory/query", json={"page_size": 1000}, headers={"Accept-Encoding": "gzip"})
check("GZ POST /inventory/query (browser, no key) big reply is gzipped", _up.status_code == 200 and _q3.headers.get("Content-Encoding") == "gzip" and _gzip.decompress(_q3.data)[:1] == b"{")
check("KO keys_only without keys is 400", post("/inventory/query", {"keys_only": True}).status_code == 400
      and post("/inventory/query", {"keys_only": True, "keys": []}).status_code == 400)
inventory.utc_now_naive = _real_inv_clock
reset_db()

# ---------------------------------------------------------------- DB egress fixes 1-5 (2026-12-17): the new reads must equal the old ones
# The old implementations (HEAD eb9cb82) are copied here, and the new code is compared with them on the same data.
import random as _random  # noqa: E402
from sqlalchemy import event as _event, func as _func, select as _select  # noqa: E402
from sqlalchemy.orm import aliased as _aliased, selectinload as _selectinload  # noqa: E402

_H, _K, _T = models.InventoryHistory, models.InventoryLastKnown, models.InventoryTotalsHistory
_I = models.InventoryItem
_BASE = models.DEFAULT_BASE_ID
td = datetime.timedelta


def _old_known_rows(keys=None, changed_after=None):
    k = _K
    query = appmod.db.session.query(k.item_key, k.label, k.kind, k.size, k.t.label("at")).filter(k.base_id == _BASE)
    if changed_after is not None:
        query = query.filter(k.t > changed_after)
    if keys is None:
        return query.all()
    if len(keys) > inventory.MANY_KEYS:
        wanted = set(keys)
        return [row for row in query if row.item_key in wanted]
    return [row for part in inventory.in_parts(keys) for row in query.filter(k.item_key.in_(part))]


def _old_sizes_as_of(moment, known, many=None):
    sizes, changed = {}, []
    for row in known:
        if row.at <= moment:
            sizes[row.item_key] = row.size
        else:
            changed.append(row.item_key)
    h, newer = _H, _aliased(_H)
    if len(changed) > (inventory.MANY_KEYS if many is None else many):
        wanted = set(changed)
        newest = appmod.db.session.query(h.item_key.label("key"), _func.max(h.t).label("t")).filter(
            h.base_id == _BASE, h.t <= moment).group_by(h.item_key).subquery()
        for key, size in appmod.db.session.query(h.item_key, h.size).join(newest, (h.item_key == newest.c.key) & (h.t == newest.c.t))\
                .filter(h.base_id == _BASE):
            if key in wanted:
                sizes[key] = size
        return sizes
    for part in inventory.in_parts(changed):
        newest_t = _select(_func.max(newer.t)).where(newer.base_id == h.base_id, newer.item_key == h.item_key,
                                                      newer.t <= moment).correlate(h).scalar_subquery()
        for key, size in appmod.db.session.query(h.item_key, h.size).filter(h.base_id == _BASE, h.item_key.in_(part), h.t == newest_t):
            sizes[key] = size
    return sizes


def _old_snapshot_changes(snapshot_id, hours):
    point = appmod.db.session.query(_func.max(_T.t)).filter(
        _T.base_id == _BASE, _T.t <= inventory.utc_now_naive() - td(hours=hours)).scalar()
    kinds, now_amounts = {}, {}
    for key, kind, size in appmod.db.session.query(_I.item_key, _I.kind, _I.size).filter(_I.snapshot_id == snapshot_id):
        kinds[key] = kind
        now_amounts[key] = min(now_amounts.get(key, 0) + size, 2**63 - 1)
    before = _old_sizes_as_of(point, _old_known_rows()) if point is not None else {}
    return {key: inventory.change_of(before.get(key), now_amounts[key], kind) for key, kind in kinds.items()}


def _old_record_history(snapshot_id, now):
    db = appmod.db
    last_totals = _T.query.filter_by(base_id=_BASE).order_by(_T.t.desc()).first()
    if last_totals is not None and inventory.hour_of(last_totals.t) >= inventory.hour_of(now):
        return False
    current, meta, craftable_keys = {}, {}, set()
    rows = db.session.query(_I.item_key, _I.label, _I.kind, _I.size, _I.craftable).filter(_I.snapshot_id == snapshot_id)
    for key, label, kind, size, craftable in rows:
        current[key] = min(current.get(key, 0) + size, 2**63 - 1)
        meta[key] = (label, kind)
        if craftable:
            craftable_keys.add(key)
    last = {row.item_key: row for row in _K.query.filter_by(base_id=_BASE)}
    new_points = []
    for key, size in current.items():
        row = last.get(key)
        label, kind = meta[key]
        if row is None:
            if size != 0:
                new_points.append({"base_id": _BASE, "item_key": key, "t": now, "size": size})
                db.session.add(_K(base_id=_BASE, item_key=key, label=label, kind=kind, size=size, t=now))
            continue
        if size != row.size:
            new_points.append({"base_id": _BASE, "item_key": key, "t": now, "size": size})
            row.size, row.t = size, now
        row.label, row.kind = label, kind
    for key, row in last.items():
        if key not in current and row.size != 0:
            new_points.append({"base_id": _BASE, "item_key": key, "t": now, "size": 0})
            row.size, row.t = 0, now
    if new_points:
        db.session.execute(inventory.insert(_H), new_points)
    db.session.add(_T(base_id=_BASE, t=now, craftables=len(craftable_keys),
                      items_in_stock=sum(1 for k, v in current.items() if v > 0 and meta[k][1] == "item"),
                      fluids_in_stock=sum(1 for k, v in current.items() if v > 0 and meta[k][1] == "fluid")))
    db.session.flush()
    inventory.prune_history(now)
    return True


def _old_unchanged_minutes(craft):
    Crafts = models.Crafts
    rows = Crafts.query.options(_selectinload(Crafts.pending), _selectinload(Crafts.active))\
        .filter(Crafts.final_label == craft.final_label, Crafts.created_time < craft.created_time,
                Crafts.created_time >= craft.created_time - crafts_mod.BLOCKER_LOOKBACK)\
        .order_by(Crafts.created_time.desc(), Crafts.id.desc()).all()
    chain = [craft]
    for row in rows:
        last = chain[-1]
        if row.created_time >= last.created_time:
            continue
        if last.created_time - row.created_time > crafts_mod.CHAIN_GAP:
            break
        chain.append(row)

    def amounts(row, kind):
        totals = {}
        pairs = [(p.pending_label, p.pending_size) for p in row.pending] if kind == "pending" else [(a.active_label, a.active_size) for a in row.active]
        for label, size in pairs:
            totals[label] = totals.get(label, 0) + size
        return totals

    result = {}
    for kind in ("pending", "active"):
        current = amounts(craft, kind)
        for label, size in current.items():
            since = craft.created_time
            for earlier in chain[1:]:
                if amounts(earlier, kind).get(label) != size:
                    break
                since = earlier.created_time
            result[(kind, label)] = round((craft.created_time - since).total_seconds() / 60)
    return result


class _UseOld:
    """Swap the old reads into inventory.py for the length of a with block."""
    NAMES = ("changes_for_keys", "snapshot_changes", "sizes_as_of", "known_rows")

    def __enter__(self):
        self.saved = {n: getattr(inventory, n) for n in self.NAMES}
        inventory.snapshot_changes = _old_snapshot_changes
        inventory.changes_for_keys = lambda sid, hours, keys: {k: _old_snapshot_changes(sid, hours)[k] for k in keys}
        inventory.sizes_as_of = _old_sizes_as_of
        inventory.known_rows = _old_known_rows

    def __exit__(self, *exc):
        for n, f in self.saved.items():
            setattr(inventory, n, f)


def _clear_caches():
    inventory._drops_cache.update(entry=None)
    inventory._changes_cache.clear()
    inventory._sparkline_cache["entries"] = {}


def _both(fn):
    """(new, old) results of fn(), each from cold caches."""
    _clear_caches()
    new = fn()
    with _UseOld():
        _clear_caches()
        old = fn()
    _clear_caches()
    return new, old


_STMTS = []


def _record_sql(conn, cursor, statement, parameters, context, executemany):
    _STMTS.append(statement)


with appmod.app.app_context():
    _event.listen(appmod.db.engine, "before_cursor_execute", _record_sql)

_real_inv_clock2, _real_crafts_clock2 = inventory.utc_now_naive, crafts_mod.utc_now_naive
inventory.utc_now_naive = lambda: INV_CLOCK[0]


def _up(when, items):
    """upload at a clock time, in big chunks (setup only)"""
    INV_CLOCK[0] = when
    r = upload(items, chunk_size=300)
    assert r.status_code == 200 and r.get_json()["status"] == "Success", r.get_json()
    return r.get_json()


# ---- fix 4: record_history, new == old, one scenario at a time
def _dump():
    s = appmod.db.session
    return (sorted((r.item_key, r.t, r.size) for r in s.query(_H)),
            sorted((r.item_key, r.label, r.kind, r.size, r.t) for r in s.query(_K)),
            sorted((r.t, r.craftables, r.items_in_stock, r.fluids_in_stock) for r in s.query(_T)))


def _rh_compare(name, items, known, hist, now, totals=()):
    """known: (key, label, kind, size, t); hist: (key, t, size); totals: t. Runs the new and the old record_history from the
    same starting state (each rolled back) and compares what they leave in the three history tables and what they return."""
    wipe_history()
    snap = _up(at(10, 0, 5), items)["snapshot_id"]
    with appmod.app.app_context():
        s = appmod.db.session
        for _m in (_H, _K, _T):
            s.query(_m).delete()
        for key, label, kind, size, t in known:
            s.add(_K(base_id=_BASE, item_key=key, label=label, kind=kind, size=size, t=t))
        for key, t, size in hist:
            s.add(_H(base_id=_BASE, item_key=key, t=t, size=size))
        for t in totals:
            s.add(_T(base_id=_BASE, t=t, items_in_stock=1, fluids_in_stock=1, craftables=1))
        s.commit()
        before = _dump()
        out = []
        for fn in (inventory.record_history, _old_record_history):
            wrote = fn(snap, now)
            out.append((wrote, _dump()))
            s.rollback()
        after_rollback = _dump()
    check(f"EG4 record_history new == old: {name}", out[0] == out[1] and after_rollback == before, (out[0][0], out[1][0]))
    return out[0][0], out[0][1]


def _key(name, tag=None, damage=0):
    return inventory.make_item_key(name, damage, tag)


_t_old = at(1, 0, 5)
_tk = at(9, 0, 5)
_big = 2**63 - 1
_items4 = [
    item("k:same", 10, label="Same"), item("k:relabel", 10, label="New Label"), item("k:up", 20), item("k:down", 3),
    item("k:new", 7, craftable=True), item("k:newzero", 0), item("k:craftzero", 0, craftable=True), item("k:tozero", 0, label="To Zero"),
    fl("eg4lava", 40000), fl("eg4new", 3), fl("eg4same", 5),
    item("k:dup", 3, tag="T1"), item("k:dup", 4, tag="T1"),
    item("k:dupnew", 5, tag="T2"), item("k:dupnew", 5, tag="T2", craftable=True),
    item("k:dupchg", 1, tag="T3"), item("k:dupchg", 1, tag="T3"),
    item("k:duphuge", _big, tag="T4"), item("k:duphuge", _big, tag="T4"),
    item("k:dupzero", 0, tag="T5"), item("k:dupzero", 0, tag="T5"),
    item("k:duplabel", 1, label="Zeta", tag="T6"), item("k:duplabel", 1, label="Alpha", tag="T6"),
]
_k4 = [("k:same:0", "Same", "item", 10, _tk), ("k:relabel:0", "Old Label", "item", 10, _tk), ("k:up:0", "k:up", "item", 10, _tk),
       ("k:down:0", "k:down", "item", 20, _tk), ("k:tozero:0", "To Zero", "item", 5, _tk),
       ("fluid:eg4lava", "Eg4Lava", "fluid", 500, _tk), ("fluid:eg4same", "Eg4Same", "fluid", 5, _tk),
       ("k:gone:0", "Gone", "item", 9, _tk), ("k:gone0:0", "Gone Zero", "item", 0, _tk),
       ("k:old0:0", "Old Zero", "item", 0, _t_old), ("fluid:eg4gonefluid", "Gone Fluid", "fluid", 70, _tk),
       (_key("k:dup", "T1"), "dup", "item", 7, _tk), (_key("k:dupchg", "T3"), "dupchg", "item", 5, _tk),
       (_key("k:duphuge", "T4"), "duphuge", "item", 5, _tk), (_key("k:dupzero", "T5"), "dupzero", "item", 4, _tk),
       (_key("k:duplabel", "T6"), "Old", "item", 2, _tk)]
_h4 = [("k:old0:0", _t_old, 4), ("k:old0:0", _t_old + td(hours=1), 0), ("k:up:0", _tk, 10)]
_wrote, _d = _rh_compare("hand-made scenario (new, changed, vanished, zero, fluid, NBT duplicates, relabel, forgotten)",
                         _items4, _k4, _h4, at(10, 3, 0))
check("EG4 the scenario wrote history and totals (not a vacuous pass)", _wrote is True and len(_d[0]) >= 10 and len(_d[2]) == 1, (_wrote, len(_d[0])))
_pts = {r[0]: r[2] for r in _d[0] if r[1] == at(10, 3, 0)}
check("EG4 spot values: capped duplicate, vanished -> 0, new key, unchanged key writes nothing",
      _pts.get(_key("k:duphuge", "T4")) == _big and _pts.get("k:gone:0") == 0 and _pts.get("k:new:0") == 7 and "k:same:0" not in _pts
      and _pts.get(_key("k:dupchg", "T3")) == 2 and "k:gone0:0" not in _pts and "k:newzero:0" not in _pts, _pts)
_rh_compare("same scenario at the exact hour boundary", _items4, _k4, _h4, at(10, 1, 0))
_w, _ = _rh_compare("the hour already has a point: both return False and write nothing", _items4, _k4, _h4, at(10, 0, 50), totals=[at(10, 0, 5)])
check("EG4 an hour that already has its point returns False", _w is False, _w)
_rh_compare("no last-known rows yet (first ever hourly point)", _items4, [], [], at(10, 3, 0))
_rh_compare("only zero-size items", [item("z:a", 0), item("z:b", 0, craftable=True)], [], [], at(10, 3, 0))
for _seed in range(12):
    _r = _random.Random(_seed)
    _its, _kn = [], []
    for n in range(160):
        size = _r.choice([0, 0, 1, 5, 64, 1000, 10**9, _big - 5])
        is_fluid = _r.random() < 0.2
        tag = _r.choice([None, None, None, "TG%d" % _r.randint(0, 3)])
        for _ in range(2 if _r.random() < 0.1 else 1):
            _its.append(fl(f"r{_seed}f{n}", size) if is_fluid else item(f"r{_seed}:i{n}", size, craftable=_r.random() < 0.3,
                                                                       label=_r.choice(["A", "B", "C"]) + str(n), tag=tag))
        if _r.random() < 0.7:
            key = f"fluid:r{_seed}f{n}" if is_fluid else _key(f"r{_seed}:i{n}", tag)
            _kn.append((key, "L" + str(n), "fluid" if is_fluid else "item", _r.choice([0, size, size, 3, 70, 10**9]), _tk))
    for n in range(20):
        _kn.append((f"r{_seed}:gone{n}:0", "Gone", "item", _r.choice([0, 9]), _r.choice([_tk, _t_old])))
    _rh_compare(f"random scenario {_seed}", _its, _kn, [], at(10, 3, 0))

# a failure after the new SQL statements ran still rolls back the whole hourly write (the savepoint), and the commit goes live
wipe_history()
_up(at(11, 0, 5), [item("sv:a", 10), item("sv:b", 20)] + PADS)
with appmod.app.app_context():
    _before_sv = _dump()
_real_prune = inventory.prune_history


def _boom_prune(now):
    raise RuntimeError("simulated failure after the diff statements")


inventory.prune_history = _boom_prune
_j = _up(at(11, 1, 5), [item("sv:a", 11), item("sv:c", 5)] + PADS)
inventory.prune_history = _real_prune
with appmod.app.app_context():
    _after_sv = _dump()
check("EG4 failure after the diff statements: savepoint rolled back, nothing partial, commit still live",
      _j["history_written"] is False and _j.get("history_error") == "RuntimeError" and _after_sv == _before_sv
      and client.get("/inventory?page_size=200").get_json()["updated_at"].startswith("2030-01-11T01:05"), (_j, _after_sv == _before_sv))
_j = _up(at(11, 1, 20), [item("sv:a", 11), item("sv:c", 5)] + PADS)
check("EG4 ...and the next commit in that hour writes the point", _j["history_written"] is True and pts("sv:a:0")[-1] == ("2030-01-11T01:20", 11), pts("sv:a:0"))
_j = _up(at(11, 2, 5), [item("sv:a", 11), item("sv:c", 5)] + PADS[:15])
check("EG4 a doubtful read (in-stock fell over 10%) is still not used as the hour's point", _j["history_written"] is False and "history_error" not in _j, _j)
_j = _up(at(11, 2, 6), [item("sv:a", 12), item("sv:c", 5)] + PADS)
check("EG4 ...the next commit gets the chance", _j["history_written"] is True and pts("sv:a:0")[-1] == ("2030-01-11T02:06", 12), pts("sv:a:0"))

# ---- fixes 1 and 5 (and known_rows): a week of hourly points, then old == new on every read
wipe_history()
_rng = _random.Random(20261217)
_t0 = at(1, 0, 5)
_state = {f"eg:i{n}": _rng.choice([0, 5, 60, 63, 64, 65, 500, 4000, 100000]) for n in range(70)}
_fstate = {f"egf{n}": _rng.choice([0, 1000, 16000, 20000, 500000]) for n in range(12)}
_drop_keys = [f"eg:i{n}" for n in range(5)]
_PAD = [item(f"eg:pad{n}", 5) for n in range(40)]


def _rows_for(h, final=False):
    rows = []
    for k, v in _state.items():
        n = int(k.split("i")[1])
        if 50 <= n < 55 and h >= 100:
            continue #vanishes at hour 100
        if 60 <= n < 65 and h < 40:
            continue #appears at hour 40
        if 65 <= n < 68 and not final:
            continue #appears only in the final snapshot (no history yet)
        rows.append(item(k, v, label=f"Eg {n:02d}", craftable=(n % 7 == 0)))
    rows += [fl(k, v) for k, v in _fstate.items()]
    rows += [item("eg:dupA", 100 + h, tag="TAG1"), item("eg:dupA", 7, tag="TAG1"),
             item("eg:dupB", 2**62, tag="TAG2"), item("eg:dupB", 2**62, tag="TAG2"), item("eg:dupB", 1, tag="TAG2"),
             item("eg:z", 0, craftable=True), item("eg:tagged", 50 + (h // 10), tag="NBT9")]
    return rows + _PAD


for _h in range(0, 169):
    for k in list(_state):
        if _rng.random() < 0.25:
            _state[k] = max(0, int(_state[k] * _rng.uniform(0.2, 1.9)) + _rng.randint(-30, 300))
    for k in list(_fstate):
        if _rng.random() < 0.25:
            _fstate[k] = max(0, int(_fstate[k] * _rng.uniform(0.2, 1.9)) + _rng.randint(-3000, 30000))
    if _h == 167:
        for k in _drop_keys:
            _state[k] = 5000
    if _h == 168:
        for k in _drop_keys:
            _state[k] = 1000 #a real drop at the newest hourly point
    _up(_t0 + td(hours=_h), _rows_for(_h))
for k in list(_state)[:15]:
    _state[k] = _state[k] + 123 #moved since the last hourly point
_up(_t0 + td(hours=168, minutes=12), _rows_for(168, final=True))
INV_CLOCK[0] = _t0 + td(hours=168, minutes=17)
with appmod.app.app_context():
    _n_hist, _n_known = appmod.db.session.query(_H).count(), appmod.db.session.query(_K).count()
check("EG1 seeded a week of hourly history", _n_hist > 500 and _n_known > 100, (_n_hist, _n_known))

with appmod.app.app_context():
    _all_known = _old_known_rows()
    _moments = [INV_CLOCK[0], _t0 + td(hours=168), _t0 + td(hours=167, minutes=30), _t0 + td(hours=144), _t0 + td(hours=24), _t0, _t0 - td(hours=1)]
    _bad_s = []
    for _m in _moments:
        for _label, _known in (("all", _all_known), ("changed", _old_known_rows(changed_after=_t0 + td(hours=100))),
                               ("subset", _all_known[::3]), ("empty", [])):
            for _many in (None, 0, 5, 1000):
                if inventory.sizes_as_of(_m, _known, many=_many) != _old_sizes_as_of(_m, _known, many=_many):
                    _bad_s.append((_m, _label, _many))
    check("EG5 sizes_as_of new == old (7 moments x 4 known sets x 4 thresholds, grouped pass included)", not _bad_s, _bad_s[:3])
    _stm = len(_STMTS)
    _g = inventory.sizes_as_of(_t0 + td(hours=24), _all_known[:30], many=0)
    _grp = [s for s in _STMTS[_stm:] if "inventory_history" in s]
    check("EG5 the grouped pass filters to the wanted keys in SQL", _g and _grp and all("item_key IN" in s for s in _grp), _grp[:1])
    _wanted = [r.item_key for r in _all_known] + [f"nokey:{n}" for n in range(600)]
    check("EG1 known_rows(keys) over 500 keys == the old whole-table-and-filter read", len(_wanted) > 500
          and sorted(tuple(r) for r in inventory.known_rows(keys=_wanted)) == sorted(tuple(r) for r in _old_known_rows(keys=_wanted)))
    _stm = len(_STMTS)
    inventory.known_rows(keys=_wanted)
    check("EG1 ...and now asks for the keys in SQL (no unfiltered read of the table)", all("item_key IN" in s for s in _STMTS[_stm:]), _STMTS[_stm:][:1])
    check("EG1 known_rows with no keys and changed_after unchanged", sorted(tuple(r) for r in inventory.known_rows(changed_after=_t0 + td(hours=150)))
          == sorted(tuple(r) for r in _old_known_rows(changed_after=_t0 + td(hours=150))))
    _cur_id = models.InventorySnapshot.query.filter_by(is_current=True).first().id
    _cur_keys = sorted({r.item_key for r in _I.query.filter(_I.snapshot_id == _cur_id)})
    _comparable = _none = 0
    for _hrs in (1, 24, 168):
        _clear_caches()
        _full_new = inventory.snapshot_changes(_cur_id, _hrs)
        _full_old = _old_snapshot_changes(_cur_id, _hrs)
        _comparable += len([v for v in _full_old.values() if v])
        _none += len([v for v in _full_old.values() if v is None])
        check(f"EG1 snapshot_changes({_hrs} h) full pass new == old, over {len(_cur_keys)} keys", _full_new == _full_old and set(_full_new) == set(_cur_keys), _hrs)
        _clear_caches()
        _some = _cur_keys[::4] + ["fluid:egf1"]
        _sub = inventory.changes_for_keys(_cur_id, _hrs, _some)
        check(f"EG1 changes_for_keys({_hrs} h) == the old full pass for those keys", _sub == {k: _full_old[k] for k in dict.fromkeys(_some)}, _hrs)
        _clear_caches()
        inventory.snapshot_changes(_cur_id, _hrs)
        check(f"EG1 changes_for_keys({_hrs} h) with the full pass cached gives the same", inventory.changes_for_keys(_cur_id, _hrs, _some) == _sub)
    check("EG1 the data covers changes with a baseline and without one", _comparable > 60 and _none > 30, (_comparable, _none))
    _dup_live = sum(r.size for r in _I.query.filter(_I.snapshot_id == _cur_id, _I.item_key == _key("eg:dupB", "TAG2")))
    check("EG1 the seed holds a duplicate key whose rows sum over the BIGINT cap", _dup_live == 2**63 + 1, _dup_live)

_cases = [(h, ps, inc, sort, page) for h in (None, 1, 24, 168) for ps in (30, 500) for inc in (None, "true", "false")
          for sort in ("label", "size") for page in (1, 2)]
_bad_c = []
for _hrs, _ps, _inc, _sort, _page in _cases:
    qs = f"/inventory?page_size={_ps}&page={_page}&sort={_sort}" + (f"&change_hours={_hrs}" if _hrs else "") + (f"&include_empty={_inc}" if _inc else "")
    new, old = _both(lambda: client.get(qs).get_json())
    if new != old:
        _bad_c.append(qs)
check(f"EG1 GET /inventory new == old on {len(_cases)} combos (windows none/1/24/168, page sizes 30/500, include_empty, sort, pages 1-2)", not _bad_c, _bad_c[:3])
new, old = _both(lambda: client.get("/inventory?page_size=30&change_hours=24").get_json())
check("EG1 the page reply carries changes for exactly its keys", set(new["changes"]) == {i["item_key"] for i in new["items"]} and len(new["items"]) == 30
      and any(v for v in new["changes"].values()), new["changes"])
_bad_c = []
for _hrs in (1, 24, 168):
    for _order in ("asc", "desc"):
        for _ps in (30, 500):
            for _page in (1, 2):
                qs = f"/inventory?change_hours={_hrs}&sort=change&order={_order}&page_size={_ps}&page={_page}&include_empty=true"
                new, old = _both(lambda: client.get(qs).get_json())
                if new != old:
                    _bad_c.append(qs)
check("EG1 sort=change (the full pass) new == old on 24 combos", not _bad_c, _bad_c[:3])
_bad_c = []
for _hrs in (None, 1, 24, 168):
    qs = "/craftables" + (f"?change_hours={_hrs}" if _hrs else "")
    new, old = _both(lambda: client.get(qs).get_json())
    if new != old:
        _bad_c.append(qs)
check("EG1 GET /craftables new == old", not _bad_c, _bad_c)

# POST /inventory/query: Watched (30 keys + sparkline), favourites at 0 / missing / duplicate-NBT / fluids / no history, 500 keys, exclude
_watch = list(dict.fromkeys((_cur_keys[:12] + ["fluid:egf1", "fluid:egf2", _key("eg:dupA", "TAG1"), _key("eg:dupB", "TAG2"),
                             "eg:z:0", "eg:i65:0", "eg:i66:0", "eg:i52:0", "no:such:0", "eg:i1:0"] + _cur_keys[40:48])[:30]))
_bodies = []
for _hrs in (None, 1, 24, 168):
    for _ps in (30, 500):
        for _inc in (None, False, True):
            for _spark in (False, True):
                b = {"keys": _watch, "page_size": _ps, "sparkline": _spark}
                if _hrs:
                    b["change_hours"] = _hrs
                if _inc is not None:
                    b["include_empty"] = _inc
                _bodies.append(b)
_many_keys = (_cur_keys + [f"no:{n}:0" for n in range(500)])[:500]
_bodies.append({"keys": _many_keys, "sparkline": True, "change_hours": 24, "page_size": 500})
_bodies.append({"keys": _many_keys, "sparkline": True, "change_hours": 168, "page_size": 30, "page": 3})
_bodies.append({"keys": _cur_keys[:150], "exclude": _cur_keys[:20], "change_hours": 1, "page_size": 30, "sort": "size"})
_bodies.append({"keys": _cur_keys[:150], "change_hours": 24, "sort": "change", "page_size": 30})
_bad_c = []
for _b in _bodies:
    new, old = _both(lambda: client.post("/inventory/query", json=_b).get_json())
    if new != old:
        _bad_c.append(str({k: v for k, v in _b.items() if k not in ("keys", "exclude")}))
check(f"EG1 POST /inventory/query new == old on {len(_bodies)} bodies (30 and 500 keys, sparkline, windows, include_empty, page sizes)", not _bad_c, _bad_c[:3])
new, _ = _both(lambda: client.post("/inventory/query", json={"keys": _watch, "sparkline": True, "change_hours": 24, "page_size": 30}).get_json())
check("EG1 the Watched reply holds points for every key and changes for the listed ones", set(new["points"]) == set(_watch)
      and set(new["changes"]) <= set(_watch) and any(len(p) > 1 for p in new["points"].values()), list(new)[:12])

# what the reads touch: no full pass for a page, and nothing unfiltered from the history tables
_clear_caches()
_saved_sc = inventory.snapshot_changes
inventory.snapshot_changes = lambda *a: (_ for _ in ()).throw(AssertionError("full pass used for a page"))
_stm = len(_STMTS)
_rw = client.post("/inventory/query", json={"keys": _watch, "sparkline": True, "change_hours": 24, "page_size": 30})
inventory.snapshot_changes = _saved_sc
_hist_sql = [s for s in _STMTS[_stm:] if "FROM inventory_history" in s or "FROM inventory_last_known" in s]
check("EG1 a Watched poll does not run the full pass, and every inventory_history / last-known read is filtered by key",
      _rw.status_code == 200 and _hist_sql and all("item_key IN" in s for s in _hist_sql), (_rw.status_code, [s[:90] for s in _hist_sql if "item_key IN" not in s][:2]))
_stm = len(_STMTS)
_clear_caches()
client.get("/inventory?page_size=30&change_hours=24")
_hist_sql = [s for s in _STMTS[_stm:] if "FROM inventory_history" in s or "FROM inventory_last_known" in s]
check("EG1 GET /inventory?change_hours=24: history / last-known reads are filtered by key", _hist_sql and all("item_key IN" in s for s in _hist_sql))

_stm = len(_STMTS)
_again = client.get("/inventory?page_size=30&change_hours=24").get_json()
_hist_sql = [s for s in _STMTS[_stm:] if "FROM inventory_history" in s or "FROM inventory_last_known" in s or "inventory_items.item_key, inventory_items.kind" in s]
check("EG1 the same page asked again (a poll) is answered without reading history, last-known or the key amounts again",
      not _hist_sql and _again["changes"] == client.get("/inventory?page_size=30&change_hours=24").get_json()["changes"], _hist_sql[:1])
_other = client.get("/inventory?page_size=30&change_hours=24&page=2").get_json()
check("EG1 a different page is not served from another page's cache", set(_other["changes"]) == {i["item_key"] for i in _other["items"]}
      and not set(_other["changes"]) & set(_again["changes"]))

# the page cache is shared by gunicorn threads: evicting while others insert must not raise "dictionary changed size during iteration".
# A stress test, not a proof: on a buggy build it fails most runs; on a fixed one it never fails.
import threading as _threading  # noqa: E402
_clear_caches()
_stop, _thr_errors = _threading.Event(), []


def _inserter():
    n = 0
    while not _stop.is_set():
        n += 1
        inventory._changes_cache[("keys", 1, ("thr", n))] = ((0, None), {})
        if n % 50 == 0: #keeps the dict around 300 keys, so the evicting scan is long enough to be interrupted
            for old in [k for k in list(inventory._changes_cache) if isinstance(k, tuple)][:50]:
                inventory._changes_cache.pop(old, None)


_saved_switch = sys.getswitchinterval()
sys.setswitchinterval(1e-6)
_thr = [_threading.Thread(target=_inserter) for _ in range(3)]
for _t in _thr:
    _t.start()
try:
    with appmod.app.app_context():
        for _n in range(300):
            try:
                inventory.changes_for_keys(_cur_id, 24, [_cur_keys[_n % len(_cur_keys)], _cur_keys[(_n * 7 + 1) % len(_cur_keys)]])
            except RuntimeError as exc:
                _thr_errors.append(str(exc))
                break
finally:
    _stop.set()
    for _t in _thr:
        _t.join()
    sys.setswitchinterval(_saved_switch)
check("EG1 page-cache eviction while other threads insert: no RuntimeError (dict changed size during iteration)", not _thr_errors, _thr_errors[:1])
_clear_caches()

# drops: known_rows(changed_after) + sizes_as_of in both of its passes
new, old = _both(lambda: client.get("/inventory/drops").get_json())
check("EG5 /inventory/drops new == old, with real drops in it", new == old and len(new["data"]) >= 3, (len(new["data"]), len(old["data"])))
with appmod.app.app_context():
    _chg = _old_known_rows(changed_after=_T.query.order_by(_T.t.desc()).offset(1).first().t)
    for _many in (None, 0):
        check(f"EG5 sizes_as_of on the drops' changed set (many={_many}) new == old",
              inventory.sizes_as_of(_t0 + td(hours=167), _chg, many=_many) == _old_sizes_as_of(_t0 + td(hours=167), _chg, many=_many) and len(_chg) > 5)
_stm = len(_STMTS)
_clear_caches()
client.get("/inventory/drops")
_h = [s for s in _STMTS[_stm:] if "FROM inventory_history" in s]
check("EG5 a cold drops pass reads inventory_history only for keys it asked for", _h and all("item_key IN" in s for s in _h), [s[:80] for s in _h][:2])
inventory.utc_now_naive = _real_inv_clock2
wipe_history()

# ---- fixes 2 and 3: crafts
crafts_mod.utc_now_naive = lambda: CLOCK[0]
with appmod.app.app_context():
    for _m in (models.PendingItems, models.ActiveItems, models.Crafts, models.CompletedCraft, models.FeedStatus):
        appmod.db.session.query(_m).delete()
    appmod.db.session.commit()
CLOCK[0] = at(20, 0, 0)
_Cr = models.Crafts


def _old_stuck_counts(cpus, now):
    """What the old comparison (ORM lazy loads of the previous post's sub-items) gives for each CPU of this post."""
    chain_start = now - crafts_mod.CHAIN_GAP
    same_post, out = [], []
    for c in cpus:
        label = c["finalOutput"]["label"]
        prev = None
        mine = [x for x in same_post if x[0] == label]
        if mine:
            prev = mine[-1][1:] #an earlier CPU of this very post, with the same label, is the newest row
        else:
            last = _Cr.query.filter(_Cr.final_label == label).filter(_Cr.created_time >= chain_start).order_by(_Cr.id.desc()).first()
            if last:
                prev = (tuple(sorted([p.pending_label, p.pending_size] for p in last.pending)),
                        tuple(sorted([a.active_label, a.active_size] for a in last.active)), last.stuck_count)
        pt = tuple(sorted([p["label"], p["size"]] for p in c["pendingItems"]))
        act = tuple(sorted([a["label"], a["size"]] for a in c["activeItems"]))
        stuck = prev[2] + 1 if prev and prev[0] == pt and prev[1] == act else 0
        same_post.append((label, pt, act, stuck))
        out.append(stuck)
    return out


_stuck_bad, _stuck_seen = [], set()


def post_checked(cpus):
    with appmod.app.app_context():
        expected = _old_stuck_counts(cpus, CLOCK[0])
    r = post("/update-crafts", cpus)
    assert r.status_code == 200, r.get_json()
    with appmod.app.app_context():
        got = [c.stuck_count for c in _Cr.query.filter(_Cr.created_time == CLOCK[0]).order_by(_Cr.id)]
    _stuck_seen.update(got)
    if got != expected:
        _stuck_bad.append((CLOCK[0], expected, got))


for _m in range(0, 200):
    cpus = [cpu("L1 constant", 10, active=[("x", 1)], pending=[("a", 5), ("b", 6)]),
            cpu("L2 changing", 10, active=[("x", 1 + (_m // 3))], pending=[("a", 2 + _m // 7), ("a", 3), ("c", 1)]),
            cpu("L5 none", 10),
            cpu("L6 late change", 10, pending=[("p", 1 if _m < 198 else 2)], active=[("q", 4 if _m < 198 else 5)])]
    if not 50 <= _m < 53:
        cpus.append(cpu("L3 gap", 10, pending=[("g", 1)] if _m < 120 else [("g", 2)]))
    cpus.append(cpu("L4 twins", 10, pending=[("t", 1)]))
    cpus.append(cpu("L4 twins", 10, pending=[("t", 1 if _m % 4 else 2)], active=[("u", _m // 5)]))
    if _m % 9 == 0:
        cpus.append(cpu("L7 reordered", 10, pending=[("m", 1), ("n", 2)] if _m % 2 else [("n", 2), ("m", 1)]))
    if _m % 11 == 5:
        cpus.reverse() #CPU order within a post varies
    post_checked(cpus)
    tick(60 if _m % 17 else 55)
check("EG2 update-crafts stuck_count == the old lazy-load comparison on 200 posts (twins in one post, gap, reordered lists, empty lists)",
      not _stuck_bad and max(_stuck_seen) > 40, (_stuck_bad[:2], max(_stuck_seen)))

_stm = len(_STMTS)
post("/update-crafts", [cpu("L1 constant", 10, active=[("x", 1)], pending=[("a", 5), ("b", 6)])])
_sel = [s for s in _STMTS[_stm:] if s.lstrip().upper().startswith("SELECT") and ("pending_items" in s or "active_items" in s)]
check("EG2 the comparison reads only label and size of the previous sub-items",
      len(_sel) == 2 and all("pending_items.id" not in s and "active_items.id" not in s and "item_key" not in s and "created_time" not in s for s in _sel), [x[:200] for x in _sel])

# unchanged_minutes: old == new on a sample of every label, five block settings
_saved_blocks = (crafts_mod.UNCHANGED_FIRST_BLOCK, crafts_mod.UNCHANGED_MAX_BLOCK)
with appmod.app.app_context():
    _all_ids = [c.id for c in _Cr.query.order_by(_Cr.id)]
    _last_per = {}
    for c in _Cr.query.order_by(_Cr.id):
        _last_per[c.final_label] = c.id
    _sample = sorted(set(_all_ids[::6]) | set(_all_ids[-40:]) | set(_last_per.values()))
    _olds = {i: _old_unchanged_minutes(_Cr.query.get(i)) for i in _sample}
    _vals = [v for d in _olds.values() for v in d.values()]
    check(f"EG3 the {len(_sample)} sampled crafts cover walks of every length (0 up to the 3 h lookback)", len(set(_vals)) > 30 and max(_vals) >= 150 and min(_vals) == 0, (len(set(_vals)), max(_vals)))
    for _fb, _mb in ((20, 200), (10, 80), (1, 1), (2, 3), (7, 7), (1, 200)):
        crafts_mod.UNCHANGED_FIRST_BLOCK, crafts_mod.UNCHANGED_MAX_BLOCK = _fb, _mb
        _bad_u = [i for i in _sample if crafts_mod.unchanged_minutes(_Cr.query.get(i)) != _olds[i]]
        check(f"EG3 unchanged_minutes new == old on {len(_sample)} crafts, blocks {_fb}..{_mb}", not _bad_u, _bad_u[:5])
    crafts_mod.UNCHANGED_FIRST_BLOCK, crafts_mod.UNCHANGED_MAX_BLOCK = _saved_blocks
    #early stop: a craft whose sub-items changed in the previous posts needs one block; a constant one walks the whole lookback
    _late = _Cr.query.filter_by(final_label="L6 late change").order_by(_Cr.id.desc()).first()
    _const = _Cr.query.filter_by(final_label="L1 constant").order_by(_Cr.id.desc()).first()
    _none_c = _Cr.query.filter_by(final_label="L5 none").order_by(_Cr.id.desc()).first()
    for _c in (_late, _const, _none_c):
        _c.pending, _c.active #load the craft's own sub-items first (the endpoint needs them anyway)
    _counts = []
    for _c in (_late, _const, _none_c):
        _stm = len(_STMTS)
        crafts_mod.unchanged_minutes(_c)
        _counts.append(len(_STMTS) - _stm)
    check("EG3 early stop: a craft that changed 2 posts ago needs 3 statements (posts, pending, active); a constant one pages on; no sub-items = none",
          _counts[0] == 3 and _counts[1] > 9 and _counts[2] == 0, _counts)
    _detail = client.get(f"/api/crafts/{_const.id}").get_json()
    check("EG3 the craft detail reply still names the blocker", _detail["stuck"] is True and any(i["unchanged"] for i in _detail["active"]), _detail)
crafts_mod.utc_now_naive = _real_crafts_clock2
with appmod.app.app_context():
    _event.remove(appmod.db.engine, "before_cursor_execute", _record_sql)
    for _m in (models.PendingItems, models.ActiveItems, models.Crafts, models.CompletedCraft, models.FeedStatus):
        appmod.db.session.query(_m).delete()
    appmod.db.session.commit()
reset_db()

print("\nFAILURES:", failures if failures else "none")
sys.exit(1 if failures else 0)
