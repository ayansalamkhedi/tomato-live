import asyncio
import json
import math

from .store import Problem
from .routes import TRAVEL_SECONDS_PER_KM, active, distance, plan

HISTORY = 120


def get_order(db, order_id, actor=None):
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        raise Problem(404, "ORDER_NOT_FOUND", "Unknown order")
    if actor and actor.role != "admin" and row[actor.role + "_id"] != actor.id:
        raise Problem(403, "FORBIDDEN", "You cannot access this order")
    return row


def eta_seconds(row, now, rider):
    status = row["status"]
    if status == "DELIVERED":
        return 0
    if status == "CANCELLED" or not row["paid"] or (row["rider_id"] and not rider):
        return None
    pickup = row["pickup_lat"], row["pickup_lng"]
    drop = row["drop_lat"], row["drop_lng"]
    # 20 km/h, 1.25x straight-line distance, minimum 30 s for handover.
    if status == "PICKED_UP":
        km = distance(rider, drop)
        wait = 0
    else:
        km = distance(pickup, drop)
        if rider:
            km += distance(rider, pickup)
        prep = {"PLACED": 720, "ACCEPTED": 600, "READY": 0}[status]
        wait = max(0, prep - (now-row["updated"])) + (60 if rider else 180)
    return math.ceil(wait + km * TRAVEL_SECONDS_PER_KM + 30)


def view(db, row, now, cfg):
    online = pos = None
    if row["rider_id"] and row["status"] in ("READY", "PICKED_UP"):
        location = db.execute("SELECT * FROM positions WHERE rider_id=?", (row["rider_id"],)).fetchone()
        online = bool(location and location["seen"] > now-cfg.offline_after)
        if online:
            pos = location["lat"], location["lng"]
    eta = eta_seconds(row, now, pos)
    if pos:
        batch = active(db, row["rider_id"])
        if len(batch) == 2:
            itinerary = plan(pos, batch)
            eta = next(step["eta_seconds"] for step in itinerary["stops"]
                       if step["action"] == "dropoff" and step["order_id"] == row["id"])
    return dict(id=row["id"], order_id=row["id"], customer_id=row["customer_id"],
                restaurant_id=row["restaurant_id"], rider_id=row["rider_id"],
                status=row["status"], total=row["total_minor"]/100, paid=bool(row["paid"]),
                payment_status="PAID" if row["paid"] else "PENDING",
                pickup_location=dict(lat=row["pickup_lat"], lng=row["pickup_lng"]),
                delivery_location=dict(lat=row["drop_lat"], lng=row["drop_lng"]),
                rider_location=dict(lat=pos[0], lng=pos[1]) if pos else None,
                rider_online=online, eta_seconds=eta, eta=eta,
                eta_minutes=math.ceil(eta/60) if eta is not None else None,
                created_at=row["created"], updated_at=row["updated"])


def record(db, order_id, kind, now, store):
    """State change and SSE event are in the same transaction."""
    snapshot = view(db, get_order(db, order_id), now, store.cfg)
    store.changed(order_id)
    payload = json.dumps(dict(snapshot, type=kind, timestamp=now), separators=(",", ":"))
    db.execute("INSERT INTO events(order_id,kind,occurred,payload) VALUES(?,?,?,?)",
               (order_id, kind, now, payload))
    db.execute("""DELETE FROM events WHERE order_id=? AND seq <= (
        SELECT seq FROM events WHERE order_id=? ORDER BY seq DESC LIMIT 1 OFFSET ?)""",
               (order_id, order_id, HISTORY))
    # The other customer's ETA can change without a ping. Never send their partner's details.
    if snapshot["rider_id"] and kind in ("assigned", "status"):
        for partner in active(db, snapshot["rider_id"]):
            if partner["id"] != order_id:
                record(db, partner["id"], "eta", now, store)
    return snapshot


def frame(seq, kind, payload):
    return f"id: {seq}\nevent: {kind}\ndata: {payload}\n\n"


def start_feed(store, order_id, actor, cursor):
    actor.require("customer", "admin")
    with store.read() as db:
        row = get_order(db, order_id, actor)
        low, high = db.execute("SELECT min(seq), max(seq) FROM events WHERE order_id=?",
                               (order_id,)).fetchone()
        state = view(db, row, store.now(), store.cfg)
        if cursor is not None and low <= cursor < high:
            return cursor, None, None
        initial = frame(high, "snapshot", json.dumps(dict(state, type="snapshot", timestamp=store.now())))
        return high, initial, state


def read_feed(store, order_id, cursor, previous):
    with store.read() as db:
        low, high = db.execute("SELECT min(seq), max(seq) FROM events WHERE order_id=?",
                               (order_id,)).fetchone()
        if cursor < low:
            state = view(db, get_order(db, order_id), store.now(), store.cfg)
            return [(high, "snapshot", json.dumps(dict(state, type="snapshot", timestamp=store.now())))]
        rows = db.execute("""SELECT seq,kind,payload FROM events WHERE order_id=? AND seq>?
                           ORDER BY seq LIMIT 64""", (order_id, cursor)).fetchall()
        if rows or not previous or previous["rider_online"] is not True:
            return rows
        # No new ping can itself signal an offline rider.
        state = view(db, get_order(db, order_id), store.now(), store.cfg)
        if state["rider_online"] is False:
            return [(high, "offline", json.dumps(dict(state, type="offline", timestamp=store.now())))]
        return []


async def stream(store, order_id, start):
    cursor, initial, state = start
    yield "retry: 1500\n\n"
    if initial:
        yield initial
    with store.signals.subscribe(order_id) as changed:
        loop = asyncio.get_running_loop()
        last_frame = loop.time()
        while not state or state["status"] not in ("DELIVERED", "CANCELLED"):
            # Clear BEFORE reading so commits racing this read cannot lose their wake-up.
            changed.clear()
            rows = await asyncio.to_thread(read_feed, store, order_id, cursor, state)
            if rows:
                for cursor, kind, payload in rows:
                    state = json.loads(payload)
                    yield frame(cursor, kind, payload)
                last_frame = loop.time()
                continue
            try:
                # Reconcile expiry, a missed signal, or a write from another process.
                await asyncio.wait_for(changed.wait(), timeout=2)
            except TimeoutError:
                if loop.time()-last_frame >= 10:
                    yield ": keep-alive\n\n"
                    last_frame = loop.time()
