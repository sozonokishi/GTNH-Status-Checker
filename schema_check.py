"""Has an existing database had the hand-run schema SQL (docs/db-changes.md)? db.create_all() cannot add a column."""
from sqlalchemy import inspect

from extensions import db

SCHEMA_SQL = "docs/sql/2026-12-24-craft-commands.sql"


def missing_schema():
    """What an existing database lacks. Empty for an up-to-date one, and for a fresh one (create_all builds that)."""
    schema = inspect(db.engine)
    if not schema.has_table("crafts"):
        return []
    missing = [name for name in ("commands", "game_caps") if not schema.has_table(name)]
    if not any(column["name"] == "cpu_name" for column in schema.get_columns("crafts")):
        missing.insert(0, "crafts.cpu_name (the craft feed and craft reads FAIL without it)")
    return missing
