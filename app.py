from flask import Flask, request, jsonify, Response, stream_with_context
from flask_cors import CORS
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func, delete
import os
import hmac
from datetime import datetime, UTC, timedelta
from time import sleep

CUTOFF_TIME = 14 #days

#Shared secret that the in-game script must send in the X-API-Key header to be allowed to write.
#Set it as an environment variable on the host, never in the code.
UPDATE_API_KEY = (os.getenv("UPDATE_API_KEY") or "").strip()

app = Flask(__name__)
CORS(app)
app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL")
db = SQLAlchemy(app)

data = {}

#db structure
class Crafts(db.Model):
    __tablename__ = "crafts"

    id = db.Column(db.Integer, primary_key=True)
    final_label = db.Column(db.String(255), nullable=False)
    remaining_size = db.Column(db.Integer, nullable=False)
    stuck_count = db.Column(db.Integer, default=0)
    created_time = db.Column(db.DateTime, default=func.now(), nullable=False)
    batch_id = db.Column(db.Integer, default=None)

    pending = db.relationship("PendingItems", back_populates="crafts", cascade="all, delete-orphan")
    active = db.relationship("ActiveItems", back_populates="crafts", cascade="all, delete-orphan")


class PendingItems(db.Model):
    __tablename__ = "pending_items"

    id = db.Column(db.Integer, primary_key=True)
    pending_label = db.Column(db.String(255), nullable=False)
    pending_size = db.Column(db.Integer, nullable=False)
    created_time = db.Column(db.DateTime, default=func.now(), nullable=False)

    craft_id = db.Column(db.Integer, db.ForeignKey("crafts.id", ondelete="CASCADE"), nullable=False)

    crafts = db.relationship("Crafts", back_populates="pending")

    
class ActiveItems(db.Model):
    __tablename__ = "active_items"

    id = db.Column(db.Integer, primary_key=True)
    active_label = db.Column(db.String(255), nullable=False)
    active_size = db.Column(db.Integer, nullable=False)
    created_time = db.Column(db.DateTime, default=func.now(), nullable=False)

    craft_id = db.Column(db.Integer, db.ForeignKey("crafts.id", ondelete="CASCADE"), nullable=False)

    crafts = db.relationship("Crafts", back_populates="active")


with app.app_context():
    db.create_all()


#Some functions
def boolean_mapper(input_value, if_true_convert_to, if_false_convert_to):
    #only saving lowercase string, cause im just gonna compare insensitively anyway (i.e. TrUe == true)
    possible_true_values = ["true","1"]
    possible_false_values = ["false","0"]

    if type(input_value) == str:
        input_value = input_value.lower()

    if input_value in possible_true_values:
        return if_true_convert_to
    elif input_value in possible_false_values:
        return if_false_convert_to
    else:
        raise ValueError("Input value must be part of ['true','1'] or ['false','0'] case insensitive")




#APIs
@app.route("/update-crafts", methods=["POST"])
def update_crafts():
    #Refuse everything if the server has no key configured, so a missing env var can never leave the endpoint open.
    if not UPDATE_API_KEY:
        return jsonify({"status":"Error", "message":"Server has no UPDATE_API_KEY configured."}), 503

    provided_key = request.headers.get("X-API-Key", "").strip()
    #compare_digest takes the same time whether the key is nearly right or completely wrong
    if not hmac.compare_digest(provided_key.encode("utf-8"), UPDATE_API_KEY.encode("utf-8")):
        return jsonify({"status":"Error", "message":"Missing or invalid API key."}), 401

    data = request.json

    cpus = [cpu for cpu in data if cpu.get("isBusy")==True]
    time_baseline_on_call = datetime.now(UTC).replace(tzinfo=None)
    one_minute_ago = time_baseline_on_call - timedelta(minutes=1, seconds=10) #buffer 10 seconds

    row = Crafts.query.order_by(Crafts.id.desc()).first()
    latest_batch_id = row.batch_id if row is not None else None

    #applies when the table is empty (first run, or everything was purged) or the batch id is still null.
    if latest_batch_id == None:
        latest_batch_id = 0

    batch_id = latest_batch_id + 1


    #gather data from final outputs
    for cpu in cpus:
        #if there is even crafts to being with
        if cpu.get("finalOutput") is not None:
            #Check if it's a craft from the past, also calling the items to the added into the "Crafts" table
            final_label = cpu.get("finalOutput")["label"]
            remaining_size = cpu.get("finalOutput")["size"]
            stuck_count = 0

            #don't get confused with the craft_row, the one above creates a new row, this one below, queries the existing Crafts db
            last_same_craft_row = Crafts.query\
                .filter(Crafts.final_label == final_label)\
                .filter(Crafts.created_time >= one_minute_ago)\
                .order_by(Crafts.id.desc()).first()

            #if this label exist within the last 1 minute, it would mean that it is most probably a continuation
            if last_same_craft_row:
                #check if pending items and active items are exactly the same
                last_pending_info = last_same_craft_row.pending
                last_active_info = last_same_craft_row.active

                last_pending_tuple = tuple(sorted([p.pending_label, p.pending_size] for p in last_pending_info))
                last_active_tuple = tuple(sorted([a.active_label, a.active_size] for a in last_active_info))

                pending_tuple = tuple(sorted([p["label"], p["size"]] for p in cpu.get("pendingItems")))
                active_tuple = tuple(sorted([a["label"], a["size"]] for a in cpu.get("activeItems")))

                if last_pending_tuple == pending_tuple and active_tuple == last_active_tuple:
                    stuck_count = last_same_craft_row.stuck_count + 1


            #now we can determine the chain_count, let's add the row's value
            craft_row = Crafts(final_label=final_label, remaining_size=remaining_size, stuck_count= stuck_count, batch_id = batch_id)

            db.session.add(craft_row)

            #for Pending table
            for pending_item in cpu.get("pendingItems"):
                pending_label = pending_item["label"]
                pending_size = pending_item["size"]
                pending_item_row = PendingItems(pending_label=pending_label, pending_size=pending_size, crafts=craft_row)

                db.session.add(pending_item_row)

            #for Active table
            for active_item in cpu.get("activeItems"):
                active_label = active_item["label"]
                active_size = active_item["size"]
                active_item_row = ActiveItems(active_label=active_label, active_size=active_size, crafts=craft_row)

                db.session.add(active_item_row)


    #Delete data past cutoff time
    cutoff_datetime = datetime.now() - timedelta(days=CUTOFF_TIME)
    delete_statement = delete(Crafts).where(Crafts.created_time < cutoff_datetime)
    db.session.execute(delete_statement)

    db.session.commit()

    return jsonify({"status":"Success", "message":"Received data."})


@app.route("/get-crafts", methods=["GET"])
def get_crafts():
    #setting up possible filters
    now_utc = datetime.now(UTC)
    filter_statements = []

    #filter created to time
    created_to = request.args.get("to")
    try:
        created_to = datetime.fromisoformat(created_to)
    except:
        created_to = now_utc
    filter_statements.append(Crafts.created_time <= created_to)

    #filter created from time
    created_from = request.args.get("from") 
    try:
        created_from = datetime.fromisoformat(created_from)
    except:
        created_from = created_to - timedelta(hours=1) #going to just have whatever created_to - 1 if there is no value
    filter_statements.append(Crafts.created_time >= created_from)

    #filter to only take latest batch
    latest_arg = request.args.get("latest")
    if latest_arg is not None:
        try:
            isLatest = boolean_mapper(latest_arg, True, False)
        except ValueError:
            return jsonify({"status":"Error", "message":"Parameter 'latest' must be one of ['true','1'] or ['false','0'] (case insensitive)."}), 400

        if isLatest:
            #get the latest batch id
            row = Crafts.query.order_by(Crafts.id.desc()).first()
            #empty table: nothing to filter on, and the query below will simply return no rows
            if row is not None:
                filter_statements.append(Crafts.batch_id == row.batch_id)
                #also make sure the craft is within 1 minute of the call (with around 10 seconds buffer)
                filter_statements.append(Crafts.created_time >= now_utc - timedelta(minutes=1, seconds=10))


    #filter and query for all
    crafts_query = Crafts.query.filter(*filter_statements).order_by(Crafts.created_time.desc()).all()

    #creating the items to be returned.
    data = []
    for craft in crafts_query:
        data.append(
            {
                "craft_id": craft.id,
                "output_label": craft.final_label,
                "remaining_size": craft.remaining_size,
                "batch_id": craft.batch_id,
                "stuck_count": craft.stuck_count
            }
        )


    return jsonify({
        "from": created_from.isoformat(),
        "to": created_to.isoformat(),
        "data": data
    })


@app.route("/api/crafts/<int:crafts_id>", methods=["GET"])
def get_crafts_detail(crafts_id):
    craft = Crafts.query.get(crafts_id) #get the row based on the primary key value
    data = {}

    data["active"] = [{"label":active_item.active_label, "size": active_item.active_size} for active_item in craft.active]
    data["pending"] = [{"label":pending_item.pending_label, "size": pending_item.pending_size} for pending_item in craft.pending]

    return jsonify(data)


if __name__ == "__main__":
    app.run(debug=True)