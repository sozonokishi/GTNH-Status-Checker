"""Tests for the control login, craft request/cancel commands and cpu_name. Run: python tests/test_commands.py

Same throwaway databases as test_inventory.py (SQLite, or TEST_DATABASE_URL for a local Postgres; see docs/testing.md).
On Postgres the app's tables are DROPPED and recreated at the start.
"""
import datetime
import os
import re
import sqlite3
import subprocess
import sys

datetime.UTC = datetime.timezone.utc # app.py needs Python 3.11's datetime.UTC; patch it for the local 3.8

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from testdb import ON_POSTGRES  # noqa: E402  (sets DATABASE_URL; refuses anything that isn't a throwaway local database)

KEY = "test-control-key-" + "x" * 47
OTHER_KEY = "test-control-key-" + "y" * 47
os.environ["UPDATE_API_KEY"] = "dummy-test-key"
os.environ["CONTROL_API_KEY"] = KEY
os.environ["TRUST_PROXY"] = "1"
for _name in ("MAX_REQUEST_AMOUNT", "CONTROL_ORIGINS"):
    os.environ.pop(_name, None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import itsdangerous  # noqa: E402
import sqlalchemy  # noqa: E402
import app as app_module  # noqa: E402
import auth, commands, crafts, inventory, models  # noqa: E402
from extensions import db  # noqa: E402

app = app_module.app
if ON_POSTGRES:
    with app.app_context():
        db.drop_all()
        db.create_all()
print("Database:", "local Postgres" if ON_POSTGRES else "throwaway SQLite")

client = app.test_client()
GAME = {"X-API-Key": "dummy-test-key"}
ORIGIN = "https://gtnh-status-checker.vercel.app"
failures, passes = [], []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(extra)) if (extra and not cond) else ""))
    (passes if cond else failures).append(name)


#one controllable clock for every module that reads the time
CLOCK = [datetime.datetime(2030, 1, 1, 12, 0, 0)]
crafts.utc_now_naive = commands.utc_now_naive = inventory.utc_now_naive = lambda: CLOCK[0]
MONO = [1000.0]
auth.monotonic = lambda: MONO[0]


def tick(seconds=60):
    CLOCK[0] += datetime.timedelta(seconds=seconds)


def wipe():
    with app.app_context():
        for m in (models.Command, models.GameCaps, models.PendingItems, models.ActiveItems, models.Crafts,
                  models.CompletedCraft, models.FeedStatus, models.InventoryItem, models.InventorySnapshot):
            db.session.query(m).delete()
        db.session.commit()
    auth._failures.clear()


def rows(model=models.Command):
    with app.app_context():
        return model.query.count()


def command(cid):
    with app.app_context():
        c = db.session.get(models.Command, cid)
        return None if c is None else commands.command_json(c)


def stored(cid):
    """What is really in the row (the API may show something else)."""
    with app.app_context():
        c = db.session.get(models.Command, cid)
        return None if c is None else (c.state, c.reason, c.message)


def login(key=KEY, ip=None, **kw):
    headers = {"X-Forwarded-For": ip} if ip else {}
    return client.post("/login", json={"key": key}, headers=headers, **kw)


def inv(name, craftable=True, damage=0, label=None, tag=None, kind="item"):
    return {"name": name, "damage": damage, "label": label or name, "size": 5, "craftable": craftable, "tag": tag, "kind": kind}


def upload(items):
    sid = client.post("/inventory/begin", json={}, headers=GAME).get_json()["snapshot_id"]
    client.post("/inventory/chunk", json={"snapshot_id": sid, "seq": 0, "items": items}, headers=GAME)
    r = client.post("/inventory/commit", json={"snapshot_id": sid, "chunks": 1, "items": len(items), "force": True}, headers=GAME)
    assert r.status_code == 200, r.get_json()


def cpu(name, out_name=None, damage=0, size=10, busy=True, label=None):
    output = None if out_name is None else {"name": out_name, "label": label or out_name, "size": size}
    if output is not None and damage is not None:
        output["damage"] = damage
    return {"cpu_name": name, "isBusy": busy, "finalOutput": output, "activeItems": [], "pendingItems": []}


NEW_MAX = 2**53 - 1
OLD_MAX = 2**31 - 1
UNSET = object() #an older script: no max_request in the client block


def post(cpus=(), results=None, names=None, version=2, ignore=True, raw=None, max_request=UNSET):
    """A new-form craft post, one minute after the last one."""
    tick()
    body = {"cpus": list(cpus), "cpu_names": [c["cpu_name"] for c in cpus] if names is None else names,
            "client": {"version": version, "ignore_missing": ignore}, "command_results": results or []}
    if max_request is not UNSET:
        body["client"]["max_request"] = max_request
    r = client.post("/update-crafts", json=body if raw is None else raw, headers=GAME)
    assert r.status_code == 200, (r.status_code, r.get_json())
    return r.get_json()


def old_post(cpus=()):
    tick()
    return client.post("/update-crafts", json=list(cpus), headers=GAME)


def result(cid, state, **extra):
    return {"id": cid, "state": state, **extra}


TOKEN = login().get_json()["token"]
AUTH = {"Authorization": "Bearer " + TOKEN}
_seq = [0]


def new_id():
    _seq[0] += 1
    return f"00000000-0000-4000-8000-{_seq[0]:012d}"


def request_craft(item_key="ae2:thing:0", amount=4, cid=None, headers=AUTH, **extra):
    return client.post("/commands/request", headers=headers,
                       json={"client_request_id": cid or new_id(), "item_key": item_key, "amount": amount, **extra})


def cancel(cpu_name, item_key="ae2:thing:0", cid=None, headers=AUTH):
    return client.post("/commands/cancel", headers=headers,
                       json={"client_request_id": cid or new_id(), "cpu_name": cpu_name, "item_key": item_key})


def listing():
    #tokens are signed with the real clock, so the controlled one does not expire them
    return client.get("/commands", headers=AUTH).get_json()


ITEMS = [inv("ae2:thing", label="Thing"), inv("mc:stone", craftable=False), inv("gt:meta", damage=32, label="Widget"),
         inv("gt:tagged", damage=1, label="Tagged A", tag="QUJD"), inv("water", kind="fluid", label="Water"),
         inv("big:one")]
TAGGED = inventory.make_item_key("gt:tagged", 1, "QUJD")


def fresh(**post_kw):
    wipe()
    upload(ITEMS)
    post(**post_kw)


def queued(**kw):
    r = request_craft(**kw)
    assert r.status_code == 200, r.get_json()
    return r.get_json()["command"]["id"]


def running(cpu_name="A", item_key="ae2:thing:0"):
    cid = queued(item_key=item_key)
    post()
    post(results=[result(cid, "running", cpu_name=cpu_name)])
    return cid


# ------------------------------------------------------------ login
wipe()
r = login()
j = r.get_json()
check("LOGIN ok: token and 7-day lifetime", r.status_code == 200 and j["expires_in"] == 604800 and isinstance(j["token"], str) and set(j) == {"token", "expires_in"}, j)
check("LOGIN reply is never cacheable", r.headers.get("Cache-Control") == "no-store", r.headers.get("Cache-Control"))
check("LOGIN token does not contain the key", KEY not in j["token"])
check("TOKEN works", client.get("/commands", headers=AUTH).status_code == 200)
r = login("wrong")
check("LOGIN wrong key -> 401 without a token", r.status_code == 401 and "token" not in r.get_json())
check("LOGIN the write key is not the control key", login("dummy-test-key").status_code == 401)
for label, kw in (("no body", {}), ("broken JSON", {"data": "{", "content_type": "application/json"}),
                  ("a list", {"json": [KEY]}), ("key missing", {"json": {}}), ("key a number", {"json": {"key": 5}})):
    check(f"LOGIN {label} -> 400", client.post("/login", **kw).status_code == 400)
check("LOGIN lone surrogate / NUL key is just wrong, not a 500",
      client.post("/login", data='{"key": "\\ud800\\u0000"}', content_type="application/json").status_code == 401)
for label, header in (("none", None), ("no scheme", TOKEN), ("Basic", "Basic " + TOKEN), ("empty bearer", "Bearer "),
                      ("tampered", "Bearer " + TOKEN[:-2] + ("aa" if TOKEN[-2:] != "aa" else "bb")), ("junk", "Bearer x.y.z"),
                      ("the key itself", "Bearer " + KEY)):
    h = {} if header is None else {"Authorization": header}
    codes = [client.get("/commands", headers=h).status_code, request_craft(headers=h).status_code, cancel("A", headers=h).status_code]
    check(f"TOKEN {label} -> 401 on all three /commands endpoints", codes == [401, 401, 401], codes)
check("401s created no command", rows() == 0)

_real_ts = itsdangerous.TimestampSigner.get_timestamp
_now_ts = _real_ts(None)
for days, want in ((6.9, 200), (7.1, 401)):
    itsdangerous.TimestampSigner.get_timestamp = lambda self: int(_now_ts + days * 86400)
    check(f"TOKEN after {days} days -> {want}", client.get("/commands", headers=AUTH).status_code == want)
itsdangerous.TimestampSigner.get_timestamp = _real_ts

app.config["CONTROL_API_KEY"] = OTHER_KEY
check("TOKEN from before a key change -> 401", client.get("/commands", headers=AUTH).status_code == 401)
check("LOGIN old key after the change -> 401, new one works", login(KEY).status_code == 401 and login(OTHER_KEY).status_code == 200)
for label, value in (("unset", ""), ("31 characters", "k" * 31), ("None", None)):
    app.config["CONTROL_API_KEY"] = value
    codes = [login(value or "").status_code, client.get("/commands", headers=AUTH).status_code,
             request_craft().status_code, cancel("A").status_code]
    check(f"DISABLED key {label}: login and /commands* -> 503", codes == [503] * 4, codes)
app.config["CONTROL_API_KEY"] = "k" * 32
check("LOGIN a 32-character key is long enough", login("k" * 32).status_code == 200)
app.config["CONTROL_API_KEY"] = KEY

# lockout
auth._failures.clear()
codes = [login("bad", ip="203.0.113.5").status_code for _ in range(5)]
check("LOCK five wrong keys are each 401", codes == [401] * 5, codes)
r = login(KEY, ip="203.0.113.5")
check("LOCK then even the right key is 429 with retry_after and Retry-After",
      r.status_code == 429 and r.get_json()["retry_after"] == 60 and r.headers["Retry-After"] == "60", (r.status_code, r.get_json()))
check("LOCK another address is not affected", login(KEY, ip="203.0.113.6").status_code == 200)
check("LOCK a client-sent X-Forwarded-For chain can't dodge it (only the proxy's last entry counts)",
      login(KEY, ip="1.2.3.4, 203.0.113.5").status_code == 429)
MONO[0] += 59.5
r = login(KEY, ip="203.0.113.5")
check("LOCK still locked at 59.5 s, retry_after 1", r.status_code == 429 and r.get_json()["retry_after"] == 1, r.get_json())
MONO[0] += 1
check("LOCK free again after 60 s (429s did not extend it)", login(KEY, ip="203.0.113.5").status_code == 200)
auth._failures.clear()
for _ in range(4):
    login("bad", ip="203.0.113.7")
login(KEY, ip="203.0.113.7")
codes = [login("bad", ip="203.0.113.7").status_code for _ in range(5)]
check("LOCK a success resets the count", codes == [401] * 5, codes)
MONO[0] += 61
login("bad", ip="198.51.100.1")
check("LOCK old entries are pruned", list(auth._failures) == ["198.51.100.1"], list(auth._failures))
_cap = auth.MAX_TRACKED_ADDRESSES
auth.MAX_TRACKED_ADDRESSES = 3
for n in range(10):
    login("bad", ip=f"198.51.100.{n + 10}")
check("LOCK the table is bounded", len(auth._failures) <= 3, len(auth._failures))
auth.MAX_TRACKED_ADDRESSES = _cap
auth._failures.clear()

# without TRUST_PROXY the header is ignored (needs a fresh import, so a separate process on its own SQLite file)
_child = r'''
import datetime, sys
datetime.UTC = datetime.timezone.utc
sys.path.insert(0, sys.argv[1])
import app
c = app.app.test_client()
codes = [c.post("/login", json={"key": "bad"}, headers={"X-Forwarded-For": f"203.0.113.{n}"}).status_code for n in range(7)]
print(codes == [401] * 5 + [429] * 2)
'''
import tempfile  # noqa: E402
_env = dict(os.environ, DATABASE_URL="sqlite:///" + os.path.join(tempfile.mkdtemp(prefix="gtnh_test_"), "c.db").replace("\\", "/"))
_env.pop("TRUST_PROXY")
_out = subprocess.run([sys.executable, "-B", "-c", _child, ROOT], env=_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
check("LOCK without TRUST_PROXY a spoofed X-Forwarded-For changes nothing", _out.stdout.strip() == b"True", (_out.stdout, _out.stderr[-500:]))

# ------------------------------------------------------------ CORS
OTHER = "https://evil.example"
PREFLIGHT = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "authorization, content-type"}
for path in ("/login", "/commands", "/commands/request", "/commands/cancel"):
    for origin in (ORIGIN, "http://localhost:5173"):
        r = client.options(path, headers={"Origin": origin, **PREFLIGHT})
        allowed = r.headers.get("Access-Control-Allow-Headers", "").lower()
        check(f"CORS preflight {path} from {origin}", r.status_code == 200 and r.headers.get("Access-Control-Allow-Origin") == origin
              and "authorization" in allowed and "content-type" in allowed, dict(r.headers))
    for origin in (OTHER, ORIGIN + ".evil.example", "http://localhost:5174", "null"):
        r = client.options(path, headers={"Origin": origin, **PREFLIGHT})
        check(f"CORS preflight {path} from {origin} gets no allow header", "Access-Control-Allow-Origin" not in r.headers, dict(r.headers))
r = client.get("/commands", headers={**AUTH, "Origin": ORIGIN})
check("CORS real GET /commands from the dashboard is readable", r.headers.get("Access-Control-Allow-Origin") == ORIGIN)
check("CORS real GET /commands from elsewhere is not", "Access-Control-Allow-Origin" not in client.get("/commands", headers={**AUTH, "Origin": OTHER}).headers)
check("CORS 401 is readable by the dashboard", client.get("/commands", headers={"Origin": ORIGIN}).headers.get("Access-Control-Allow-Origin") == ORIGIN)
for path in ("/summary", "/get-crafts", "/inventory", "/crafts/completed"):
    check(f"CORS public {path} stays open to any origin", client.get(path, headers={"Origin": OTHER}).headers.get("Access-Control-Allow-Origin") in (OTHER, "*"))
r = client.options("/inventory/query", headers={"Origin": OTHER, **PREFLIGHT})
check("CORS public POST preflight unchanged", r.headers.get("Access-Control-Allow-Origin") in (OTHER, "*"), dict(r.headers))

# ------------------------------------------------------------ empty tables and support detection
wipe()
j = listing()
check("EMPTY list: no commands, game unknown", j == {"commands": [], "game": {"last_post_age_s": None, "commands_supported": False, "ignore_missing_supported": None, "max_request": 2**31 - 1}}, j)
check("EMPTY request before the game ever reported -> 409", request_craft().status_code == 409 and cancel("A").status_code == 409 and rows() == 0)
upload(ITEMS)
old_post([cpu("A", "ae2:thing")])
check("OLD script only: request and cancel -> 409, nothing stored", request_craft().status_code == 409 and cancel("A").status_code == 409 and rows() == 0)
post(version=1)
check("version 1 is not command support", listing()["game"]["commands_supported"] is False and request_craft().status_code == 409)
post()
check("new script: supported, age 0, ignore_missing reported",
      listing()["game"] == {"last_post_age_s": 0, "commands_supported": True, "ignore_missing_supported": True,
                            "max_request": 2**31 - 1})
tick(59)
check("age is whole minutes: 59 s reads 0", listing()["game"]["last_post_age_s"] == 0)
tick(66)
check("age 125 s reads 120", listing()["game"]["last_post_age_s"] == 120)
old_post()
check("rolled back to the old script: support goes off at once", listing()["game"]["commands_supported"] is False
      and listing()["game"]["ignore_missing_supported"] is None)
post(ignore=False)
check("ignore_missing unsupported is reported as false", listing()["game"]["ignore_missing_supported"] is False)

# ------------------------------------------------------------ request validation
fresh()
r = request_craft(label="LIES", name="evil:item", damage=99, tag="ZZZ")
j = r.get_json()
check("REQUEST ok: queued", r.status_code == 200 and j["status"] == "Success" and j["command"]["state"] == "queued", j)
check("REQUEST command JSON shape", set(j["command"]) == {"id", "kind", "client_request_id", "state", "message", "cpu_name", "item_key", "label",
      "amount", "ignore_missing", "created_at", "sent_at", "updated_at", "finished_at"} and j["command"]["label"] == "Thing", j)
d = post()["commands"]
check("REQUEST payload comes from the server's inventory, not the client",
      d[0]["payload"] == {"item_key": "ae2:thing:0", "name": "ae2:thing", "damage": 0, "kind": "item", "label": "Thing",
                          "amount": 4, "ignore_missing": False}, d)
fresh()
before = rows()
for label, key in (("not craftable", "mc:stone:0"), ("unknown", "no:such:0"), ("wrong damage", "gt:meta:0"),
                   ("untagged key of a tagged item", "gt:tagged:1"), ("number", 5), ("empty", ""), ("too long", "x" * 321),
                   ("NUL", "a\x00b"), ("null", None), ("list", ["ae2:thing:0"])):
    r = request_craft(item_key=key)
    check(f"REQUEST item_key {label} -> 400", r.status_code == 400 and r.get_json()["status"] == "Error", (r.status_code, r.get_json()))
for label, amount in (("0", 0), ("negative", -1), ("2^31", 2**31), ("2^70", 2**70), ("1.5", 1.5), ("string", "4"),
                      ("true", True), ("false", False), ("null", None), ("list", [4])):
    r = request_craft(amount=amount)
    check(f"REQUEST amount {label} -> 400", r.status_code == 400, (r.status_code, r.get_json()))
for label, value in (("string", "true"), ("number", 1), ("null", None)):
    check(f"REQUEST ignore_missing {label} -> 400", request_craft(ignore_missing=value).status_code == 400)
for label, cid in (("missing", ""), ("short", "abc"), ("long", "a" * 65), ("bad characters", "abcdefgh!!"), ("number", 123456789)):
    r = client.post("/commands/request", headers=AUTH, json={"client_request_id": cid, "item_key": "ae2:thing:0", "amount": 1})
    check(f"REQUEST client_request_id {label} -> 400", r.status_code == 400)
for label, kw in (("broken JSON", {"data": "{"}), ("list", {"json": [1]}), ("empty", {})):
    codes = [client.post(p, headers=AUTH, **kw).status_code for p in ("/commands/request", "/commands/cancel")]
    check(f"REQUEST/CANCEL body {label} -> 400", codes == [400, 400], codes)
check("REQUEST refusals stored nothing", rows() == before == 0)
check("REQUEST 2^31-1 and 5.0 are accepted", request_craft(amount=2**31 - 1).status_code == 200 and request_craft(amount=5.0).status_code == 200)
check("REQUEST tagged item by its full key, fluid by its key", request_craft(item_key=TAGGED).status_code == 200
      and request_craft(item_key="fluid:water").status_code == 200)

app.config["MAX_REQUEST_AMOUNT"] = "100"
check("CAP at the cap ok, above it 400 with the limit in the message", request_craft(amount=100).status_code == 200
      and "100" in request_craft(amount=101).get_json()["message"] and request_craft(amount=101).status_code == 400)
for bad in ("abc", "0", "-5", "1e3"):
    app.config["MAX_REQUEST_AMOUNT"] = bad
    check(f"CAP set to {bad!r}: requests refused (503), not uncapped", request_craft(amount=1).status_code == 503)
app.config["MAX_REQUEST_AMOUNT"] = "  "
check("CAP blank means no cap", request_craft(amount=1000000).status_code == 200)
app.config["MAX_REQUEST_AMOUNT"] = None


# ------------------------------------------------------------ large amounts (client.max_request)
def refused(amount):
    r = request_craft(amount=amount)
    return (r.status_code, r.get_json().get("message"))


def game_max():
    return listing()["game"]["max_request"]


UPDATE_MSG = "The in-game script accepts up to 2,147,483,647. Update it in-game to request more."
fresh()
check("MAX old script: 2^31 and 2^53 refused with the update message",
      refused(2**31) == (400, UPDATE_MSG) and refused(2**53) == (400, UPDATE_MSG), refused(2**31))
check("MAX old script: GET says 2^31-1", game_max() == OLD_MAX, game_max())

post(max_request=NEW_MAX)
check("MAX reported: GET says 2^53-1", game_max() == NEW_MAX and type(game_max()) is int, game_max())
r = request_craft(amount=NEW_MAX)
big = r.get_json()["command"]
check("MAX reported: 2^53-1 accepted and stored exactly", r.status_code == 200 and big["amount"] == NEW_MAX
      and command(big["id"])["amount"] == NEW_MAX, r.get_json())
check("MAX reported: 2^53 refused", refused(2**53) == (400, "'amount' is above the limit of 9,007,199,254,740,991."), refused(2**53))
check("MAX reported: 2^70 and float 2^53 refused", refused(2**70)[0] == 400 and refused(float(2**53))[0] == 400)
check("MAX reported: booleans, fractions, strings still refused",
      [refused(a)[0] for a in (True, 1e14 + 0.5, str(10**14))] == [400, 400, 400])
d = post(max_request=NEW_MAX)["commands"]
check("MAX the game is sent the exact integer", d[0]["payload"]["amount"] == NEW_MAX and type(d[0]["payload"]["amount"]) is int, d)
check("MAX GET returns the exact integer", listing()["commands"][0]["amount"] == NEW_MAX)

#no names at all, and names that could be mistaken for the stored element
for label, names in (("null", None), ("lookalike strings", ['{"max_request": 5}', '[{"max_request": 5}'])):
    post(names=names, max_request=10**15, raw={"cpus": [], "cpu_names": names, "command_results": [],
                                                "client": {"version": 2, "ignore_missing": True, "max_request": 10**15}})
    check(f"MAX cpu_names {label}: the reported value is used", game_max() == 10**15, game_max())
post(names=['{"max_request": 5}'])
check("MAX a CPU name can't set the limit", game_max() == OLD_MAX, game_max())

for label, bad in (("float", 9.007199254741e15), ("whole float", 1e14), ("string", "9007199254740991"), ("bool", True),
                   ("zero", 0), ("negative", -5), ("null", None), ("list", [NEW_MAX]), ("object", {"a": 1})):
    post(max_request=NEW_MAX)
    post(max_request=bad)
    check(f"MAX reported {label}: treated as absent", game_max() == OLD_MAX and refused(2**31) == (400, UPDATE_MSG), game_max())

post(max_request=10**30)
check("MAX an absurdly large report is held to 2^53-1", game_max() == NEW_MAX and refused(2**53)[0] == 400, game_max())
post(max_request=100)
check("MAX a small report is honoured", game_max() == 100 and request_craft(amount=100).status_code == 200
      and refused(101) == (400, "The in-game script accepts up to 100. Update it in-game to request more."), refused(101))

app.config["MAX_REQUEST_AMOUNT"] = "5000000000"
post(max_request=NEW_MAX)
check("MAX env below the script: env is the limit and the message", game_max() == 5000000000
      and request_craft(amount=5000000000).status_code == 200
      and refused(5000000001) == (400, "'amount' is above the limit of 5,000,000,000."), refused(5000000001))
post()
check("MAX old script below the env: script is the limit", game_max() == OLD_MAX and refused(2**31) == (400, UPDATE_MSG))
app.config["MAX_REQUEST_AMOUNT"] = "100"
check("MAX env below the old script: env is the limit", game_max() == 100
      and refused(101) == (400, "'amount' is above the limit of 100."), refused(101))
app.config["MAX_REQUEST_AMOUNT"] = str(2**70)
post(max_request=NEW_MAX)
check("MAX env above 2^53-1 changes nothing", game_max() == NEW_MAX and refused(2**53)[0] == 400, game_max())
app.config["MAX_REQUEST_AMOUNT"] = "abc"
check("MAX unreadable env: POST 503, GET still answers an int", refused(1)[0] == 503 and game_max() == NEW_MAX, game_max())
app.config["MAX_REQUEST_AMOUNT"] = None


def poll_max(etag):
    return client.get("/commands", headers={**AUTH, "If-None-Match": etag})


post(max_request=NEW_MAX)
tag = client.get("/commands", headers=AUTH).headers["ETag"]
post(max_request=NEW_MAX)
check("MAX ETag: same max_request stays 304", poll_max(tag).status_code == 304)
post(max_request=10**15)
r = poll_max(tag)
check("MAX ETag: a new max_request gives 200 and a new tag", r.status_code == 200 and r.headers["ETag"] != tag
      and r.get_json()["game"]["max_request"] == 10**15, r.status_code)
tag = r.headers["ETag"]
app.config["MAX_REQUEST_AMOUNT"] = "100"
check("MAX ETag: a new env cap gives 200", poll_max(tag).status_code == 200)
app.config["MAX_REQUEST_AMOUNT"] = None
old_post()
check("MAX bare-list script after a new one: back to 2^31-1", game_max() == OLD_MAX, game_max())

#cancel still counts CPU names in the list that carries max_request
fresh()
post([cpu("A", "ae2:thing"), cpu("A", None, busy=False)], max_request=NEW_MAX)
r = cancel("A")
check("MAX cancel: a duplicated CPU name is still refused", r.status_code == 409, r.get_json())
post([cpu("A", "ae2:thing")], max_request=NEW_MAX)
check("MAX cancel: a unique CPU name still works", cancel("A").status_code == 200)

fresh()
check("IGNORE_MISSING accepted when the game supports it", request_craft(ignore_missing=True).get_json()["command"]["ignore_missing"] is True)
post(ignore=False)
check("IGNORE_MISSING refused when it doesn't", request_craft(ignore_missing=True).status_code == 400
      and request_craft(ignore_missing=False).status_code == 200)

# ------------------------------------------------------------ idempotency
fresh()
cid = new_id()
a = request_craft(cid=cid).get_json()["command"]
r = request_craft(cid=cid, amount=999)
check("IDEM same client_request_id returns the first command unchanged", r.status_code == 200 and r.get_json()["command"] == a and rows() == 1, r.get_json())
post()
b = request_craft(cid=cid).get_json()["command"]
check("IDEM retry after delivery shows the current state, no second command", b["id"] == a["id"] and b["state"] == "queued"
      and b["sent_at"] is not None and rows() == 1, b)
old_post()
check("IDEM retry still works after support went away", request_craft(cid=cid).status_code == 200)
post(cpus=[cpu("A", "ae2:thing")])
check("IDEM the same id for a cancel -> 409", cancel("A", cid=cid).status_code == 409 and rows() == 1)
_real_find = commands.find_by_client_id
_calls = [0]
def _miss_once(value):
    _calls[0] += 1
    return None if _calls[0] == 1 else _real_find(value)
commands.find_by_client_id = _miss_once #what a simultaneous double click looks like: both saw "not there"
r = request_craft(cid=cid)
commands.find_by_client_id = _real_find
check("IDEM a racing duplicate hits the unique constraint and gets the first command", r.status_code == 200
      and r.get_json()["command"]["id"] == a["id"] and rows() == 1, (r.status_code, r.get_json()))

# ------------------------------------------------------------ old body: unchanged, never gets commands
fresh()
cid = queued()
r = old_post([cpu("A", "ae2:thing")])
check("OLD body reply is exactly today's bytes", r.data == b'{"message":"Received data.","status":"Success"}\n', r.data)
check("OLD body delivers nothing", command(cid)["state"] == "queued")
check("OLD empty {} body still accepted", client.post("/update-crafts", json={}, headers=GAME).get_json() == {"status": "Success", "message": "Received data."})
for label, body in (("an object without cpus", {"foo": 1}), ("cpus not a list", {"cpus": 5}), ("cpus null", {"cpus": None}), ("a number", 7)):
    r = client.post("/update-crafts", json=body, headers=GAME)
    check(f"POST {label} -> 400 as before", r.status_code == 400 and r.get_json()["message"] == "Body must be a JSON list of CPU objects.", r.get_json())
check("POST broken JSON -> 400", client.post("/update-crafts", data="{", headers={**GAME, "Content-Type": "application/json"}).status_code == 400)
check("POST new body without the write key -> 401", client.post("/update-crafts", json={"cpus": []}).status_code == 401)
check("refused posts delivered nothing", command(cid)["state"] == "queued")

# ------------------------------------------------------------ delivery, results, acks
fresh()
first, second = queued(), queued(item_key="gt:meta:32", amount=2)
j = post()
check("DELIVER both, oldest first, reply shape", set(j) == {"status", "message", "commands", "acked"} and j["acked"] == []
      and [c["id"] for c in j["commands"]] == [first, second] and set(j["commands"][0]) == {"id", "kind", "payload", "created_at"}, j)
c = command(first)
check("DELIVER stores starting and records sent_at, but shows queued until the game speaks",
      stored(first)[0] == "starting" and c["state"] == "queued" and c["sent_at"] is not None, c)
check("DELIVER resends while there is no result", [c["id"] for c in post()["commands"]] == [first, second])
j = post(results=[result(first, "starting")])
check("starting result: acked, still delivered (not final)", j["acked"] == [first] and first in [c["id"] for c in j["commands"]])
check("starting result: now shown as starting; the one not reported on still queued",
      command(first)["state"] == "starting" and command(second)["state"] == "queued")
j = post(cpus=[cpu("A", "ae2:thing")], results=[result(first, "running", cpu_name="A"), result(second, "rejected", message="missing ingredients or no free CPU")])
check("running + rejected applied and acked, neither resent", j["acked"] == [first, second] and j["commands"] == [], j)
check("running has its cpu_name", command(first)["state"] == "running" and command(first)["cpu_name"] == "A" and command(first)["finished_at"] is None)
c = command(second)
check("rejected keeps the game's message and is finished", c["state"] == "rejected" and c["message"] == "missing ingredients or no free CPU" and c["finished_at"])
snapshot = [command(first), command(second)]
j = post(cpus=[cpu("A", "ae2:thing")], results=[result(first, "running", cpu_name="A"), result(second, "rejected", message="again")])
check("DUPLICATE results are acked and change nothing", j["acked"] == [first, second] and [command(first), command(second)] == snapshot)
j = post(cpus=[cpu("A", "ae2:thing")], results=[result(second, "running", cpu_name="Z"), result(first, "starting"), result(999999, "running")])
check("LATE / backwards / unknown results are acked and ignored", j["acked"] == [second, first, 999999] and [command(first), command(second)] == snapshot, (j, command(first)))
for label, value in (("not a list", "x"), ("a number", 5), ("{}", {}), ("null", None)):
    j = post(cpus=[cpu("A", "ae2:thing")], raw={"cpus": [cpu("A", "ae2:thing")], "client": {"version": 2}, "command_results": value})
    check(f"command_results {label}: post still accepted, nothing acked", j["status"] == "Success" and j["acked"] == [], j)
third = queued()
post(cpus=[cpu("A", "ae2:thing")])
j = post(cpus=[cpu("A", "ae2:thing")], results=[5, None, {}, {"id": "3", "state": "running"}, {"id": -1}, {"id": True, "state": "running"}, {"id": 2**40}, {"id": third, "state": "expired"}, {"id": third, "state": ["x"]}, {"id": third}])
check("garbage results: ignored; a readable id is still acked", j["acked"] == [third] and stored(third)[0] == "starting", (j, command(third)))
post(results=[result(third, "rejected", message="bad\x00 " + "m" * 2000 + "\ud800", cpu_name={"a": 1})], cpus=[cpu("A", "ae2:thing")])
c = command(third)
check("hostile message/cpu_name: applied without a 500, message cleaned", c["state"] == "rejected" and c["cpu_name"] is None
      and (c["message"] is None or (len(c["message"]) <= 500 and "\x00" not in c["message"])), (c["state"], c["message"] and len(c["message"])))
fourth = queued()
j = post(results=[result(fourth, "running")])
check("a result for a command never sent (queued) is ignored, and the command is then delivered",
      j["acked"] == [fourth] and stored(fourth)[0] == "starting" and fourth in [c["id"] for c in j["commands"]])
j = post(results=[result(fourth, "starting"), result(fourth, "running")])
check("several results for one command in one post apply in order; id acked once", j["acked"] == [fourth] and command(fourth)["state"] == "running")

fresh()
cid = queued()
post()
post(results=[result(cid, "ended", message="done")])
check("ENDED straight from starting (script says so)", command(cid)["state"] == "ended")
cid = running()
post(cpus=[cpu("A", "ae2:thing")], results=[result(cid, "ended")])
check("ENDED script result while running, even if the CPU list still shows it", command(cid)["state"] == "ended" and command(cid)["finished_at"])
cid = running()
post(cpus=[cpu("A", "ae2:thing")], results=[result(cid, "running", cpu_name="A", message="crafting")])
cid2 = queued()
post(cpus=[cpu("A", "ae2:thing")])
post(cpus=[cpu("A", "ae2:thing")], results=[result(cid2, "starting", message="calculating")])
post(cpus=[cpu("A", "ae2:thing")], results=[result(cid2, "running", message="")])
check("an empty message clears the earlier one; an omitted cpu_name is fine",
      command(cid2)["state"] == "running" and command(cid2)["message"] is None and command(cid2)["cpu_name"] is None, command(cid2))

app.config["CONTROL_API_KEY"] = ""
with app.app_context():
    db.session.add(models.Command(base_id=1, kind="request", client_request_id=new_id(), payload="{}", state="queued",
                                  created_at=CLOCK[0], updated_at=CLOCK[0]))
    db.session.commit()
j = post()
check("control switched off: nothing is delivered", j["commands"] == [], j)
app.config["CONTROL_API_KEY"] = KEY

fresh()
cid = queued()
j = post(version=1)
check("new body from a version-1 client delivers nothing", j["commands"] == [] and command(cid)["state"] == "queued")

# ------------------------------------------------------------ created_at in the delivery (the script's done-file key)
def delivered_bytes(cid):
    """The raw created_at text of one command in a delivery reply."""
    tick()
    r = client.post("/update-crafts", json={"cpus": [], "client": {"version": 2}}, headers=GAME)
    found = [c for c in r.get_json()["commands"] if c["id"] == cid]
    assert len(found) == 1 and r.data.count(b'"created_at":') == 1, r.data
    return re.search(rb'"created_at": ?"([^"]*)"', r.data).group(1)


for label, microsecond in (("with microseconds", 123456), ("leading-zero microseconds", 7), ("whole second", 0)):
    fresh()
    CLOCK[0] = CLOCK[0].replace(microsecond=microsecond)
    cid = queued()
    made = CLOCK[0]
    seen = [delivered_bytes(cid), delivered_bytes(cid)] #first delivery, then a redelivery
    post(results=[result(cid, "starting")])
    tick(5 * 60)
    seen.append(delivered_bytes(cid))
    want = made.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00").encode()
    check(f"CREATED_AT {label}: stored value, identical bytes on every redelivery", seen == [want] * 3, (seen, want))
    check(f"CREATED_AT {label}: the dashboard's created_at is the same instant",
          datetime.datetime.fromisoformat(command(cid)["created_at"]) == datetime.datetime.fromisoformat(want.decode()))
CLOCK[0] = CLOCK[0].replace(microsecond=0)
fresh()
post(cpus=[cpu("A", "ae2:thing")])
queued()
cancel("A")
j = post(cpus=[cpu("A", "ae2:thing")])
check("CREATED_AT on every delivered command, requests and cancels alike", sorted(c["kind"] for c in j["commands"]) == ["cancel", "request"]
      and all(c.get("created_at") for c in j["commands"]), j)

# ------------------------------------------------------------ a stale result under a reused id
for state in ("starting", "running", "ended", "rejected"):
    fresh()
    cid = queued()
    j = post(results=[result(cid, state, message="from before the reset", cpu_name="Z")])
    check(f"STALE '{state}' for a never-sent command: acked, ignored, then delivered",
          j["acked"] == [cid] and stored(cid) == ("starting", None, None) and command(cid)["cpu_name"] is None
          and [c["id"] for c in j["commands"]] == [cid], (j, stored(cid)))
    fresh()
    cid = queued()
    tick(11 * 60)
    j = post(results=[result(cid, state, message="from before the reset")])
    check(f"STALE '{state}' for an expired never-sent command: acked, ignored", j["acked"] == [cid]
          and stored(cid)[:2] == ("expired", None) and command(cid)["sent_at"] is None and j["commands"] == [], (j, stored(cid)))
fresh()
with app.app_context(): #not reachable through the API: the rule is on sent_at itself, whatever the state says
    row = models.Command(base_id=1, kind="request", client_request_id=new_id(), payload='{"name":"a","damage":0,"kind":"item"}',
                         state="running", created_at=CLOCK[0], updated_at=CLOCK[0], cpu_name="A")
    db.session.add(row)
    db.session.commit()
    cid = row.id
j = post(cpus=[cpu("A", "a")], results=[result(cid, "rejected", message="stale")])
check("STALE the rule is on sent_at, not the state", j["acked"] == [cid] and stored(cid) == ("running", None, None), stored(cid))

# ------------------------------------------------------------ the game's 'rejected' vs an end the server inferred
fresh()
cid = running()
post(cpus=[])
check("INFERRED end from the CPU list is marked", command(cid)["state"] == "ended" and stored(cid)[1] == "inferred", stored(cid))
post(results=[result(cid, "ended", message="late")])
check("INFERRED a script 'ended' does not rewrite it", stored(cid) == ("ended", "inferred", "finished or cancelled in-game"), stored(cid))
for state in ("running", "starting"):
    post(results=[result(cid, state)])
    check(f"INFERRED a late '{state}' does not revive it", stored(cid)[:2] == ("ended", "inferred"), stored(cid))
j = post(results=[result(cid, "rejected", message="missing ingredients")])
c = command(cid)
check("INFERRED the game's later 'rejected' replaces it", j["acked"] == [cid] and c["state"] == "rejected"
      and c["message"] == "missing ingredients" and c["finished_at"] and stored(cid)[1] is None and j["commands"] == [], (j, c))
post(results=[result(cid, "rejected", message="again")])
check("INFERRED and that rejection is final", command(cid) == c)
fresh()
cid = running()
post(results=[result(cid, "ended", message="craft finished")])
post(results=[result(cid, "rejected", message="no")])
check("SCRIPT-reported end is not replaced by 'rejected'", stored(cid) == ("ended", None, "craft finished"), stored(cid))
fresh()
cid = running()
post(cpus=[], results=[result(cid, "ended", message="craft finished")])
post(results=[result(cid, "rejected", message="no")])
check("SCRIPT 'ended' in the same post as the idle CPU counts as script-reported", stored(cid) == ("ended", None, "craft finished"), stored(cid))
fresh()
cid = running(cpu_name=None)
tick(24 * 3600 + 60)
post(cpus=[cpu("A", "ae2:thing")])
post(results=[result(cid, "rejected", message="no")])
check("24 h 'no longer tracked' is not a CPU-list end: not replaced", stored(cid) == ("ended", None, "no longer tracked"), stored(cid))

# ------------------------------------------------------------ timeouts
fresh()
cid = queued()
tick(9 * 60 + 59)
check("EXPIRE not before 10 min", listing()["commands"][0]["state"] == "queued")
tick(1)
c = listing()["commands"][0]
check("EXPIRE at 10 min with the game offline (seen on a read)", c["state"] == "expired" and c["finished_at"] and c["message"], c)
check("EXPIRE an expired command never runs later", post()["commands"] == [] and command(cid)["state"] == "expired")
fresh()
cid = queued()
tick(10 * 60)
check("EXPIRE also when the first thing to happen is a post", post()["commands"] == [] and command(cid)["state"] == "expired")

fresh()
cid = queued()
post()
tick(14 * 60 + 59)
check("STARTING not rejected before 15 min", listing()["commands"][0]["state"] == "queued" and stored(cid)[0] == "starting")
tick(1)
c = listing()["commands"][0]
check("STARTING rejected after 15 min without a result", c["state"] == "rejected" and c["message"] == commands.NO_ANSWER_MESSAGE
      and c["finished_at"] and "check in-game" in c["message"], c)
check("TIMEOUT a GET stores nothing", stored(cid) == ("starting", None, None), stored(cid))
post()
check("TIMEOUT the next post stores exactly what the GET showed", listing()["commands"][0] == c
      and stored(cid) == ("rejected", "timeout", commands.NO_ANSWER_MESSAGE), (stored(cid), listing()["commands"][0], c))
j = post(results=[result(cid, "starting")])
check("TIMEOUT a late 'starting' does not revive it, and it is not resent", j["acked"] == [cid] and j["commands"] == []
      and command(cid)["state"] == "rejected")
j = post(cpus=[cpu("A", "ae2:thing")], results=[result(cid, "running", cpu_name="A", message="crafting")])
c = command(cid)
check("S1 a late 'running' replaces the timeout", j["acked"] == [cid] and c["state"] == "running" and c["message"] == "crafting"
      and c["cpu_name"] == "A" and c["finished_at"] is None and stored(cid)[1] is None, c)
post(cpus=[cpu("A", "ae2:thing")])
check("S1 the revived command is tracked like any other", command(cid)["state"] == "running")
post(cpus=[])
check("S1 and ends when its CPU is idle", command(cid)["state"] == "ended")
for state, message in (("ended", "craft finished"), ("rejected", "missing ingredients")):
    fresh()
    cid = queued()
    post()
    tick(16 * 60)
    post()
    post(results=[result(cid, state, message=message)])
    c = command(cid)
    check(f"S1 a late '{state}' replaces the timeout", c["state"] == state and c["message"] == message and c["finished_at"]
          and stored(cid)[1] is None, c)
    post(results=[result(cid, "running")])
    check(f"S1 the real '{state}' is final", command(cid)["state"] == state)
fresh(cpus=[cpu("A", "ae2:thing")])
k = cancel("A").get_json()["command"]["id"]
post(cpus=[cpu("A", "ae2:thing")])
tick(16 * 60)
post(cpus=[cpu("A", "ae2:thing")], results=[result(k, "running")])
check("S1 a timed-out cancel has no 'running'", command(k)["state"] == "rejected")
post(cpus=[cpu("A", "ae2:thing")], results=[result(k, "ended", message="cancelled")])
check("S1 a late cancel result replaces the timeout", command(k)["state"] == "ended" and command(k)["message"] == "cancelled")
fresh()
cid = queued()
tick(10 * 60)
post()
post(results=[result(cid, "running")])
check("an expired (never sent) command is not revived by any result", command(cid)["state"] == "expired")
fresh()
cid = queued()
post()
for _ in range(3):
    tick(10 * 60)
    post(results=[result(cid, "starting")])
check("STARTING reports keep it alive past 15 min", command(cid)["state"] == "starting")
tick(20 * 60)
post(results=[result(cid, "running", cpu_name="A")])
check("a result arriving in the post beats the timeout", command(cid)["state"] == "running")
fresh()
cid = queued()
post() #sent now
for _ in range(5):
    tick(10 * 60 - 60)
    post(results=[result(cid, "starting")])
tick(10 * 60 - 1)
check("CAP60 still starting just before 60 min after it was sent", listing()["commands"][0]["state"] == "starting", command(cid))
tick(1)
c = listing()["commands"][0]
check("CAP60 rejected 60 min after it was sent although the game reports", c["state"] == "rejected"
      and c["message"] == commands.HUNG_MESSAGE, c)
j = post(results=[result(cid, "starting")])
check("CAP60 the post's own 'starting' does not save it, and it is not resent", command(cid)["state"] == "rejected"
      and stored(cid)[1] == "timeout" and j["commands"] == [] and j["acked"] == [cid], (stored(cid), j))
post(results=[result(cid, "running", cpu_name="A")])
check("CAP60 a real result still replaces it", command(cid)["state"] == "running")

# ------------------------------------------------------------ the game is authoritative; unknown starts
fresh()
cid = queued()
post()
post(results=[result(cid, "running", message="crafting")])
post(results=[result(cid, "rejected", message="request failed (missing resources?)")])
c = command(cid)
check("S2 'rejected' is accepted after 'running'", c["state"] == "rejected" and c["message"] == "request failed (missing resources?)"
      and c["finished_at"], c)
post(results=[result(cid, "running"), result(cid, "ended")])
check("S2 and is then final", command(cid)["state"] == "rejected")
fresh()
cid = queued()
post()
post(results=[result(cid, "running", message=commands.UNKNOWN_START)])
check("S3 unknown start is running until the CPU list says otherwise", command(cid)["state"] == "running")
post()
c = command(cid)
check("S3 and ends as 'result unknown', not 'finished or cancelled'", c["state"] == "ended" and c["message"] == commands.UNKNOWN_END_MESSAGE, c)
fresh()
cid = queued()
post()
post(results=[result(cid, "running", message=commands.UNKNOWN_START)])
post(results=[result(cid, "ended", message="craft finished")])
check("S3 a real 'ended' from the game keeps its own message", command(cid)["message"] == "craft finished")

# ------------------------------------------------------------ running -> ended from the posted CPUs
fresh()
cid = queued()
post()
post(cpus=[cpu("B", "mc:other")], results=[result(cid, "running", cpu_name="A")])
check("not ended by the very post that reports 'running' (its CPU list may be older)", command(cid)["state"] == "running")
post(cpus=[cpu("A", "ae2:thing", size=1)])
check("stays running while that CPU crafts the item", command(cid)["state"] == "running")
post(cpus=[cpu("A", "ae2:thing", busy=False), cpu("B", "ae2:thing")])
c = command(cid)
check("ended when that CPU is idle, even if another crafts the same item", c["state"] == "ended" and c["message"] == "finished or cancelled in-game" and c["finished_at"], c)
cid = running()
post(cpus=[cpu("A", "gt:meta", damage=32)])
check("ended when that CPU now crafts something else", command(cid)["state"] == "ended")
cid = running()
post(cpus=[{"cpu_name": "A", "isBusy": True, "activeItems": [], "pendingItems": []}])
check("a busy CPU whose output is unreadable is not 'ended'", command(cid)["state"] == "running")
post(cpus=[{**cpu("A", "ae2:thing"), "pendingItems": "junk"}])
check("a skipped (unreadable) craft on that CPU is not 'ended'", command(cid)["state"] == "running")
old_post([cpu("A", "ae2:thing")])
check("old body keeps a running craft running", command(cid)["state"] == "running")
old_post([])
check("old body with that CPU idle ends it too", command(cid)["state"] == "ended")
post() #back to the new body: commands are refused after an old one
cid = running(item_key=TAGGED)
post(cpus=[cpu("A", "gt:tagged", damage=1)])
check("tagged item: compared without the tag suffix", command(cid)["state"] == "running", command(cid))
#seen in-game 2026-12-24: AE2 rounds up to recipe batches (100000 asked, 100352 crafting), and a CPU's storage can be long max
cid = running()
post(cpus=[{**cpu("A", "ae2:thing", size=100352), "storage": 9223372036854775807, "coprocessors": 4096}])
check("output size unlike the requested amount and a long-max CPU field change nothing", command(cid)["state"] == "running" and command(cid)["amount"] == 4)
cid = running(item_key="fluid:water")
post(cpus=[cpu("A", "water", damage=None)])
check("fluid: CPU stacks without damage match", command(cid)["state"] == "running")
post(cpus=[])
check("fluid: ended when idle", command(cid)["state"] == "ended")

cid = running(cpu_name="")
check("running without a CPU name (result omits or empties it)", command(cid)["state"] == "running" and command(cid)["cpu_name"] is None)
post(cpus=[cpu("", "ae2:thing")])
check("no CPU name: stays while some CPU crafts the item", command(cid)["state"] == "running")
post(cpus=[cpu("Q", "gt:meta", damage=32)])
check("no CPU name: ended once no CPU crafts it", command(cid)["state"] == "ended")
cid = running(cpu_name=None)
with app.app_context():
    before_update = db.session.get(models.Command, cid).updated_at
tick(24 * 3600 - 120)
post(cpus=[cpu("", "ae2:thing")])
check("no CPU name: still tracked just before 24 h", command(cid)["state"] == "running")
post(cpus=[cpu("", "ae2:thing")])
c = command(cid)
check("no CPU name: 'no longer tracked' after 24 h", c["state"] == "ended" and c["message"] == "no longer tracked", (c, before_update))
cid = running()
tick(3 * 86400)
post(cpus=[cpu("A", "ae2:thing")])
check("a named CPU has no 24 h limit", command(cid)["state"] == "running")
check("an unfinished command older than 24 h is still listed", cid in [c["id"] for c in listing()["commands"]])

# ------------------------------------------------------------ cancel
CPUS = [cpu("A", "ae2:thing", label="Thing"), cpu("Dup", "ae2:thing"), cpu("Dup", "gt:meta", damage=32), cpu("", "ae2:thing"), cpu("Half", "ae2:thing")]
NAMES = ["A", "Dup", "Dup", "", "Half", "Half", "Idle", ""]
fresh(cpus=CPUS, names=NAMES)
for label, name, key, want in (("unknown name", "Nope", "ae2:thing:0", 409), ("idle CPU", "Idle", "ae2:thing:0", 409),
                               ("two busy CPUs share the name", "Dup", "ae2:thing:0", 409), ("an idle CPU shares the name", "Half", "ae2:thing:0", 409),
                               ("empty name", "", "ae2:thing:0", 400), ("null name", None, "ae2:thing:0", 400), ("number name", 5, "ae2:thing:0", 400),
                               ("NUL name", "a\x00", "ae2:thing:0", 400), ("long name", "n" * 256, "ae2:thing:0", 400),
                               ("other item", "A", "gt:meta:32", 409), ("no item_key", "A", None, 400)):
    r = cancel(name, item_key=key)
    check(f"CANCEL {label} -> {want}", r.status_code == want and r.get_json()["status"] == "Error", (r.status_code, r.get_json()))
check("CANCEL refusals stored nothing", rows() == 0)
cid_ = new_id()
r = cancel("A", cid=cid_)
j = r.get_json()["command"]
check("CANCEL ok: queued, amount null", r.status_code == 200 and j["state"] == "queued" and j["kind"] == "cancel" and j["cpu_name"] == "A" and j["amount"] is None, j)
check("CANCEL retry returns the same one", cancel("A", cid=cid_).get_json()["command"]["id"] == j["id"] and rows() == 1)
check("CANCEL a second cancel for that CPU while one is pending -> 409", cancel("A").status_code == 409 and rows() == 1)
d = post(cpus=CPUS, names=NAMES)["commands"]
check("CANCEL payload", d == [{"id": j["id"], "kind": "cancel", "payload": {"cpu_name": "A", "item_key": "ae2:thing:0", "label": "Thing"},
                                "created_at": d[0].get("created_at")}] and d[0].get("created_at"), d)
post(cpus=CPUS, names=NAMES, results=[result(j["id"], "running", cpu_name="Other")])
check("CANCEL has no 'running' state", stored(j["id"])[0] == "starting" and command(j["id"])["cpu_name"] == "A")
a_req = running()
post(results=[result(j["id"], "ended", cpu_name="Other")])
check("CANCEL ended keeps its target CPU", command(j["id"])["state"] == "ended" and command(j["id"])["cpu_name"] == "A")
check("CANCEL the cancelled request ends through the CPU list", command(a_req)["state"] == "ended")
post(cpus=[cpu("A", "ae2:thing")])
k = cancel("A").get_json()["command"]["id"]
post(cpus=[cpu("A", "ae2:thing")])
post(cpus=[cpu("A", "ae2:thing")], results=[result(k, "rejected", message="CPU is idle")])
check("CANCEL rejected by the game", command(k)["state"] == "rejected" and command(k)["message"] == "CPU is idle")

# ------------------------------------------------------------ cpu_name in the craft reads
fresh(cpus=[cpu("A", "ae2:thing"), cpu("", "gt:meta", damage=32), {**cpu("x" * 256, "water", damage=None)}, {**cpu(7, "big:one")}])
data = client.get("/get-crafts?latest=true").get_json()["data"]
by_key = {row["item_key"]: row for row in data}
check("cpu_name in /get-crafts; unusable names are null", by_key["ae2:thing:0"]["cpu_name"] == "A"
      and [by_key[k]["cpu_name"] for k in ("gt:meta:32", "fluid:water", "big:one:0")] == [None] * 3, data)
check("cpu_name in the craft detail", client.get(f"/api/crafts/{by_key['ae2:thing:0']['craft_id']}").get_json()["cpu_name"] == "A")

# ------------------------------------------------------------ list, retention, caching
fresh()
cid = queued()
post()
post(results=[result(cid, "rejected")])
tick(24 * 3600 - 60)
check("LIST keeps a finished command for 24 h", [c["id"] for c in listing()["commands"]] == [cid])
tick(120)
check("LIST drops it after 24 h but keeps the row", listing()["commands"] == [] and rows() == 1)
tick(6 * 86400 - 120)
listing()
check("RETAIN not deleted before 7 days", rows() == 1)
tick(120)
listing()
check("RETAIN a read deletes nothing", rows() == 1)
post()
check("RETAIN deleted after 7 days (on a post)", rows() == 0)
fresh()
cid = queued()
tick(10 * 60)
listing()
tick(7 * 86400 + 60)
post()
check("RETAIN counted from the deadline it expired at", rows() == 0)
fresh()
cid = queued()
tick(10 * 60 + 24 * 3600 - 60)
check("LIST an unstored expiry is listed for 24 h after its deadline", [c["state"] for c in listing()["commands"]] == ["expired"])
tick(120)
check("LIST then drops it, with the game offline", listing()["commands"] == [] and stored(cid)[0] == "queued", (listing(), stored(cid)))
fresh()
ids = []
for _ in range(55):
    tick(1)
    ids.append(queued())
got = [c["id"] for c in listing()["commands"]]
check("LIST at most 50, newest first", got == ids[::-1][:50], (len(got), got[:3]))

fresh()
queued()
r = client.get("/commands", headers={**AUTH, "Accept-Encoding": "gzip"})
check("CACHE GET is private, revalidated, varies on Authorization",
      r.headers["Cache-Control"] == "private, no-cache" and "Authorization" in r.headers["Vary"] and r.headers["ETag"].startswith('W/"'), dict(r.headers))
tag = r.headers["ETag"]
r = client.get("/commands", headers={**AUTH, "If-None-Match": tag})
check("CACHE 304 when nothing changed", r.status_code == 304 and r.data == b"" and r.headers["Cache-Control"] == "private, no-cache")
check("CACHE If-None-Match without a token is still 401", client.get("/commands", headers={"If-None-Match": tag}).status_code == 401)
with app.app_context():
    db.session.query(models.Command).delete()
    db.session.commit()
post()
tag = client.get("/commands", headers=AUTH).headers["ETag"]
post()
check("CACHE an idle list stays 304 across the game's minute posts", client.get("/commands", headers={**AUTH, "If-None-Match": tag}).status_code == 304)
for _ in range(10):
    queued()
r = client.get("/commands", headers={**AUTH, "Accept-Encoding": "gzip"})
check("CACHE GET /commands is gzipped when big", r.headers.get("Content-Encoding") == "gzip")
check("CACHE POST and login replies are no-store", request_craft().headers["Cache-Control"] == "no-store" and login().headers["Cache-Control"] == "no-store")
check("CACHE public GETs keep plain 'no-cache'", client.get("/summary").headers["Cache-Control"] == "no-cache")

# ------------------------------------------------------------ a poll: read-only, and one SELECT when nothing changed
SQL = []
with app.app_context():
    sqlalchemy.event.listen(db.engine, "before_cursor_execute", lambda conn, cur, statement, *a: SQL.append(statement.split()[0].upper()))


def poll(tag=None):
    del SQL[:]
    r = client.get("/commands", headers={**AUTH, **({"If-None-Match": tag} if tag else {})})
    return r, list(SQL)


def changed(tag, label):
    r, _ = poll(tag)
    check(f"ETAG changes when {label}", r.status_code == 200 and r.headers["ETag"] != tag, (r.status_code, r.headers.get("ETag")))
    return r.headers["ETag"]


fresh()
r, sql = poll()
check("POLL empty list: 200, SELECTs only", r.status_code == 200 and set(sql) == {"SELECT"}, sql)
tag = r.headers["ETag"]
r, sql = poll(tag)
check("POLL empty list: 304 costs one SELECT", r.status_code == 304 and sql == ["SELECT"] and r.data == b""
      and r.headers["ETag"] == tag and "Authorization" in r.headers["Vary"] and "Content-Type" not in r.headers, (sql, dict(r.headers)))
cid = queued()
tag = changed(tag, "a command is added")
r, sql = poll(tag)
check("POLL with a command: 304 costs one SELECT", r.status_code == 304 and sql == ["SELECT"], sql)
post()
r, _ = poll(tag)
check("POLL delivery alone changes the body only by sent_at", r.status_code == 200 and r.get_json()["commands"][0]["state"] == "queued")
tag = r.headers["ETag"]
post(results=[result(cid, "starting", message="calculating")])
tag = changed(tag, "the game reports on it")
tick(15 * 60)
r, sql = poll(tag)
check("ETAG changes by time alone when it times out, without a write", r.status_code == 200 and set(sql) == {"SELECT"}
      and r.get_json()["commands"][0]["state"] == "rejected" and stored(cid)[0] == "starting", (sql, r.get_json()))
tag = r.headers["ETag"]
check("POLL a timed-out list is stable: 304", poll(tag)[0].status_code == 304)
post(results=[result(cid, "running", cpu_name="A")])
tag = changed(tag, "a late result replaces the timeout")
post(cpus=[])
tag = changed(tag, "the CPU list ends it")
tick(24 * 3600 + 60)
tag = changed(tag, "it drops off after 24 h (and the age moved)")
old_post()
changed(tag, "command support goes away")
for path in ("/login", "/commands", "/commands/request", "/commands/cancel"):
    r = client.options(path, headers={"Origin": ORIGIN, **PREFLIGHT})
    check(f"CORS preflight {path} may be cached 600 s", r.headers.get("Access-Control-Max-Age") == "600", dict(r.headers))

# ------------------------------------------------------------ startup schema check (own process, own SQLite file)
_start = r'''
import datetime, sys
datetime.UTC = datetime.timezone.utc
sys.path.insert(0, sys.argv[1])
import app
client = app.app.test_client()
r = client.get("/summary")
print("SUMMARY", r.status_code, (r.get_json(silent=True) or {}).get("message"))
if len(sys.argv) > 2: #the owner runs the SQL while the app is up
    import sqlite3
    db = sqlite3.connect(sys.argv[2])
    db.executescript("ALTER TABLE crafts ADD COLUMN cpu_name VARCHAR(255);")
    db.close()
    with app.app.app_context():
        app.db.create_all() #stands in for the SQL's two tables
    print("SUMMARY", client.get("/summary").status_code)
'''
OUT_OF_DATE = "SUMMARY 503 Database schema is out of date."
summaries = []


def tables(path):
    con = sqlite3.connect(path)
    names = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    con.close()
    return names


def run_sql(path, script):
    con = sqlite3.connect(path)
    con.executescript(script)
    con.close()


def startup_log(path, *args):
    env = dict(os.environ, DATABASE_URL="sqlite:///" + path.replace("\\", "/"))
    out = subprocess.run([sys.executable, "-B", "-c", _start, ROOT, *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    summaries[:] = [line for line in out.stdout.decode(errors="replace").splitlines() if line.startswith("SUMMARY")]
    return out.returncode, [line for line in out.stderr.decode(errors="replace").splitlines() if "SCHEMA" in line]


_path = os.path.join(tempfile.mkdtemp(prefix="gtnh_test_"), "s.db")
code, lines = startup_log(_path)
check("SCHEMA a fresh database starts quietly", code == 0 and lines == [] and summaries == ["SUMMARY 200 None"], (lines, summaries))
code, lines = startup_log(_path)
check("SCHEMA an up-to-date one too", code == 0 and lines == [], lines)
_db = sqlite3.connect(_path)
_db.executescript("DROP TABLE commands; DROP TABLE game_caps; DROP TABLE pending_items; DROP TABLE active_items; DROP TABLE crafts;"
                  "CREATE TABLE crafts (id INTEGER PRIMARY KEY, final_label TEXT, remaining_size BIGINT, stuck_count INTEGER,"
                  " created_time DATETIME, batch_id INTEGER, item_key VARCHAR(320));") #as before this change: no cpu_name
_db.commit()
_db.close()
code, lines = startup_log(_path)
check("SCHEMA an old database: one ERROR line naming the column, tables and SQL file, and the app still starts",
      code == 0 and len(lines) == 1 and "ERROR" in lines[0]
      and all(w in lines[0] for w in ("crafts.cpu_name", "commands", "game_caps", "docs/sql/2026-12-24-craft-commands.sql")), lines)
check("SCHEMA /summary (the deploy health check) is 503 on it", summaries == [OUT_OF_DATE], summaries)
check("SCHEMA no tables are created on an out-of-date database", not {"commands", "game_caps"} & tables(_path), tables(_path))
code, lines = startup_log(_path, _path)
check("SCHEMA after the SQL, /summary recovers without a restart", code == 0 and summaries == [OUT_OF_DATE, "SUMMARY 200"], summaries)
for label, table in (("only the commands table", "commands"), ("only game_caps", "game_caps")):
    run_sql(_path, f"DROP TABLE {table};")
    for attempt in ("first", "second"): #the second start: the other worker, or a restart
        code, lines = startup_log(_path)
        check(f"SCHEMA {label} missing: 503 on the {attempt} start", summaries == [OUT_OF_DATE] and len(lines) == 1, (summaries, lines))
    os.remove(_path)
    startup_log(_path) #fresh again
check("SCHEMA the named file exists", os.path.exists(os.path.join(ROOT, app_module.SCHEMA_SQL)))

# ------------------------------------------------------------ a fault in command handling never costs the craft feed
fresh()
cid = queued()
_real_handle = commands.handle_post
def _boom(envelope, cpus, now):
    _real_handle(envelope, cpus, now)
    raise RuntimeError("simulated fault")
commands.handle_post = _boom
crafts_before = rows(models.Crafts)
tick()
r = client.post("/update-crafts", json={"cpus": [cpu("A", "ae2:thing")], "client": {"version": 2}}, headers=GAME)
commands.handle_post = _real_handle
check("FAULT the craft post is stored and answered; command changes rolled back", r.status_code == 200
      and r.get_json() == {"status": "Success", "message": "Received data."} and rows(models.Crafts) == crafts_before + 1
      and command(cid)["state"] == "queued", (r.status_code, r.get_json(), command(cid)))

wipe()
print(f"\n{len(passes)} passed, {len(failures)} failed")
print("FAILURES:", failures if failures else "none")
sys.exit(1 if failures else 0)
