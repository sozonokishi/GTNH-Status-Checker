"""Picks the database the tests use, BEFORE app is imported: a throwaway SQLite file, or (TEST_DATABASE_URL) a throwaway
local Postgres that passes the guards listed in test_inventory.py. Shared by every test file."""
import os
import sys
import tempfile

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
