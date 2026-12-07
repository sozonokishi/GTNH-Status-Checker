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

    pending = db.relationship("PendingItems", back_populates="crafts", cascade="all, delete-orphan")
    active = db.relationship("ActiveItems", back_populates="crafts", cascade="all, delete-orphan")


class PendingItems(db.Model):
    __tablename__ = "pending_items"

    id = db.Column(db.Integer, primary_key=True)
    pending_label = db.Column(db.String(255), nullable=False)
    pending_size = db.Column(db.BigInteger, nullable=False)
    created_time = db.Column(db.DateTime, default=func.now(), nullable=False)

    craft_id = db.Column(db.Integer, db.ForeignKey("crafts.id", ondelete="CASCADE"), nullable=False)

    crafts = db.relationship("Crafts", back_populates="pending")

    
class ActiveItems(db.Model):
    __tablename__ = "active_items"

    id = db.Column(db.Integer, primary_key=True)
    active_label = db.Column(db.String(255), nullable=False)
    active_size = db.Column(db.BigInteger, nullable=False)
    created_time = db.Column(db.DateTime, default=func.now(), nullable=False)

    craft_id = db.Column(db.Integer, db.ForeignKey("crafts.id", ondelete="CASCADE"), nullable=False)

    crafts = db.relationship("Crafts", back_populates="active")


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
