from sqlalchemy import func

from extensions import db

#Inventory upload limits (see docs/design-v2.md section 4)
DEFAULT_BASE_ID = 1 #only one base exists today; kept as a column so a second one never needs a migration
MAX_NAME_LEN = 255   #item name and label; the columns below must be at least this long

#db structure
class Crafts(db.Model):
    __tablename__ = "crafts"

    id = db.Column(db.Integer, primary_key=True)
    final_label = db.Column(db.String(255), nullable=False)
    #BigInteger (2026-12-07): fluid crafts exceed 2^31 mB (a Mutated Living Solder craft at ~1e9 and rising blocked every post).
    #Live tables changed by hand: see docs/db-changes.md.
    remaining_size = db.Column(db.BigInteger, nullable=False)
    stuck_count = db.Column(db.Integer, default=0)
    created_time = db.Column(db.DateTime, default=func.now(), nullable=False)
    batch_id = db.Column(db.Integer, default=None)
    #item_key (B2, 2026-12-07): same id as inventory ("name:damage", or "fluid:name" for fluids, which CPU stacks report
    #with no damage). NULL for rows from before B2, or when the script sent no usable name. Live column added by hand (B1 SQL).
    item_key = db.Column(db.String(320), default=None)

    pending = db.relationship("PendingItems", back_populates="crafts", cascade="all, delete-orphan")
    active = db.relationship("ActiveItems", back_populates="crafts", cascade="all, delete-orphan")


class PendingItems(db.Model):
    __tablename__ = "pending_items"
    #index: the 2-day trim runs on every craft post. Same name as the live index (B1 SQL, 2026-12-07)
    __table_args__ = (db.Index("idx_pending_items_created_time", "created_time"),)

    id = db.Column(db.Integer, primary_key=True)
    pending_label = db.Column(db.String(255), nullable=False)
    pending_size = db.Column(db.BigInteger, nullable=False)
    created_time = db.Column(db.DateTime, default=func.now(), nullable=False)
    item_key = db.Column(db.String(320), default=None)

    craft_id = db.Column(db.Integer, db.ForeignKey("crafts.id", ondelete="CASCADE"), nullable=False)

    crafts = db.relationship("Crafts", back_populates="pending")

    
class ActiveItems(db.Model):
    __tablename__ = "active_items"
    #index: the 2-day trim runs on every craft post. Same name as the live index (B1 SQL, 2026-12-07)
    __table_args__ = (db.Index("idx_active_items_created_time", "created_time"),)

    id = db.Column(db.Integer, primary_key=True)
    active_label = db.Column(db.String(255), nullable=False)
    active_size = db.Column(db.BigInteger, nullable=False)
    created_time = db.Column(db.DateTime, default=func.now(), nullable=False)
    item_key = db.Column(db.String(320), default=None)

    craft_id = db.Column(db.Integer, db.ForeignKey("crafts.id", ondelete="CASCADE"), nullable=False)

    crafts = db.relationship("Crafts", back_populates="active")


class FeedStatus(db.Model):
    """One row per base: what the last craft post looked like. Needed because a post with no busy CPU writes no
    craft rows, so 'when did the game last report' and 'which crafts did it report' can't come from crafts."""
    __tablename__ = "feed_status"

    base_id = db.Column(db.Integer, primary_key=True, autoincrement=False)
    last_craft_post_at = db.Column(db.DateTime)            #naive UTC, set on every accepted /update-crafts
    last_craft_batch_id = db.Column(db.Integer)            #batch the last post wrote, NULL if it had no busy CPU
    last_skipped_count = db.Column(db.Integer, nullable=False, default=0)
    last_skipped_json = db.Column(db.Text)                 #[{"entry", "reason"}] of the last post, or NULL


class CompletedCraft(db.Model):
    """A craft that was in one post and gone from the next (finished OR cancelled: the game can't tell). Kept 14 days."""
    __tablename__ = "completed_crafts"

    id = db.Column(db.Integer, primary_key=True)
    base_id = db.Column(db.Integer, nullable=False, default=DEFAULT_BASE_ID)
    output_label = db.Column(db.String(255), nullable=False)
    item_key = db.Column(db.String(320))
    last_remaining_size = db.Column(db.BigInteger, nullable=False)
    completed_at = db.Column(db.DateTime, nullable=False, index=True)  #naive UTC: time of the post where it was missing


class InventoryHistory(db.Model):
    """Hourly inventory history, CHANGES ONLY (B3, design-v2 5b): a row when a key first appears in stock, when its
    amount moved since its last row, or when it vanished (size 0). Kept 7 days, except each key's newest row from
    before that, which is the baseline the chart starts from."""
    __tablename__ = "inventory_history"
    __table_args__ = (db.Index("idx_inventory_history_key_t", "base_id", "item_key", "t"),
                      db.Index("idx_inventory_history_t", "t"))

    id = db.Column(db.BigInteger().with_variant(db.Integer, "sqlite"), primary_key=True)
    base_id = db.Column(db.Integer, nullable=False, default=DEFAULT_BASE_ID)
    item_key = db.Column(db.String(320), nullable=False)
    t = db.Column(db.DateTime, nullable=False)  #naive UTC: committed_at of the snapshot that showed this amount
    size = db.Column(db.BigInteger, nullable=False)


class InventoryLastKnown(db.Model):
    """Each key's latest history value, so the hourly diff reads ~7k rows instead of searching the history. Also holds
    the label and kind the history endpoint shows (still known after an item vanished)."""
    __tablename__ = "inventory_last_known"

    base_id = db.Column(db.Integer, primary_key=True, autoincrement=False)
    item_key = db.Column(db.String(320), primary_key=True)
    label = db.Column(db.String(MAX_NAME_LEN), nullable=False)
    kind = db.Column(db.String(8), nullable=False)
    size = db.Column(db.BigInteger, nullable=False)
    t = db.Column(db.DateTime, nullable=False)  #time of the history row that set this size


class InventoryTotalsHistory(db.Model):
    """One row per hour: how many distinct items / fluids were in stock and how many entries were craftable."""
    __tablename__ = "inventory_totals_history"

    id = db.Column(db.Integer, primary_key=True)
    base_id = db.Column(db.Integer, nullable=False, default=DEFAULT_BASE_ID)
    t = db.Column(db.DateTime, nullable=False, index=True)  #naive UTC
    items_in_stock = db.Column(db.Integer, nullable=False)
    fluids_in_stock = db.Column(db.Integer, nullable=False)
    craftables = db.Column(db.Integer, nullable=False)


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
    #label without Minecraft formatting codes (section sign + one character), for search and A-Z sort. Filled on upload
    #since B4; the live column came with the B1 SQL (nullable TEXT). Reads fall back to label while it is null.
    plain_label = db.Column(db.Text)
