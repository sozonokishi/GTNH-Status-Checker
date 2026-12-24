# Running the backend tests

The tests never touch the live database. They use a dummy API key and either a throwaway SQLite file (the default) or a throwaway local Postgres. Run both before a backend change is reviewed: SQLite misses Postgres-only errors such as values too long for a column or numbers too big for one.

## SQLite (default)

```
python tests/test_inventory.py
python tests/test_commands.py
```

Two files: inventory and craft feed; login, commands and `cpu_name`. Run both. They share the database guard in `tests/testdb.py`.
`setup.sh` and `gtnh-deploy` on the server run only `test_inventory.py`.

On this workstation, use the anaconda python with its `Library/bin` on PATH. Otherwise `sqlite3` fails to load (a DLL error).

## Local Postgres in Docker

Needs Docker Desktop running and the `psycopg[binary]` package. Postgres 17 is used; match the Supabase major version if it differs (`select version();` in the Supabase SQL editor).

1. Start the throwaway container. It is reachable only from this machine, its password is a dummy, and its data lives in memory (tmpfs), so it is gone when the container stops:
   ```
   docker run -d --rm --name gtnh-test-pg -p 127.0.0.1:55432:5432 -e POSTGRES_PASSWORD=localtest -e POSTGRES_DB=gtnh_test --tmpfs /var/lib/postgresql/data postgres:17
   ```
   In Git Bash, set `MSYS_NO_PATHCONV=1` first, or the `/var/...` path is rewritten into a Windows path.
2. Run the tests against it:
   ```
   TEST_DATABASE_URL=postgresql+psycopg://postgres:localtest@127.0.0.1:55432/gtnh_test?connect_timeout=5 python tests/test_inventory.py
   ```
   Then the same with `tests/test_commands.py`, one after the other (they share the database).
   - The first output line says which database is in use.
   - The script drops and recreates the app's own tables (crafts, sub-items, inventory) at the start.
   - It refuses: a host that is not localhost, 127.0.0.1 or ::1; a database not named `gtnh_test`; extra URL parameters such as `?host=`; PGHOST/PGHOSTADDR/PGSERVICE set in the environment; and, after connecting, any database with an `auth` schema (every Supabase database has one).
3. Stop the container when done (this deletes its data):
   ```
   docker stop gtnh-test-pg
   ```

Never put the real `DATABASE_URL` in `TEST_DATABASE_URL`.
