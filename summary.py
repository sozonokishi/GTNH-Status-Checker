from flask import Blueprint, current_app, jsonify
from sqlalchemy import func

from common import error_reply
from extensions import db
from models import FeedStatus, InventorySnapshot, InventoryItem, DEFAULT_BASE_ID
import crafts
import inventory
from schema_check import missing_schema

summary_bp = Blueprint("summary", __name__)


def iso_or_none(value):
    return crafts.iso_utc(value) if value is not None else None


@summary_bp.route("/summary", methods=["GET"])
def get_summary():
    """Everything the top of the dashboard needs in one cheap call (B4; shape from the mockup's types.ts).
    Also the deploy health check, so it answers 503 while the database schema is out of date."""
    #set at startup; looked at again only while set, so running the SQL clears it without a restart
    if current_app.config.get("SCHEMA_OUT_OF_DATE"):
        if missing_schema():
            return error_reply("Database schema is out of date.", 503)
        current_app.config["SCHEMA_OUT_OF_DATE"] = False
    feed = db.session.get(FeedStatus, DEFAULT_BASE_ID)
    current = InventorySnapshot.query.filter_by(base_id=DEFAULT_BASE_ID, is_current=True).first()

    #same definitions as the hourly totals history: distinct keys, in stock = amount above 0
    totals = {"items_in_stock": 0, "fluids_in_stock": 0, "craftables": 0}
    if current is not None:
        in_stock = dict(db.session.query(InventoryItem.kind, func.count(func.distinct(InventoryItem.item_key))).filter(
            InventoryItem.snapshot_id == current.id, InventoryItem.size > 0).group_by(InventoryItem.kind).all())
        totals = {
            "items_in_stock": in_stock.get("item", 0),
            "fluids_in_stock": in_stock.get("fluid", 0),
            "craftables": db.session.query(func.count(func.distinct(InventoryItem.item_key))).filter(
                InventoryItem.snapshot_id == current.id, InventoryItem.craftable.is_(True)).scalar(),
        }

    _, _, drops = inventory.compute_drops()
    latest_point = inventory.latest_totals()
    return jsonify({
        "status": "Success",
        "crafts_updated_at": iso_or_none(feed.last_craft_post_at if feed is not None else None),
        "inventory_updated_at": iso_or_none(current.committed_at if current is not None else None),
        #the newest hourly history point: drops are judged on it, so an old value means the drop count is old too
        "history_updated_at": iso_or_none(latest_point.t if latest_point is not None else None),
        "stuck_threshold": crafts.STUCK_THRESHOLD,
        "totals": totals,
        "counts": {**crafts.craft_counts(feed), "drops": len(drops)},
    })
