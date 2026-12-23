import hashlib
import hmac
import json

from pydantic import ValidationError

from .models import Payment
from .store import Problem, uid
from .tracking import get_order, record, view

TRANSITIONS = {
    ("PLACED", "ACCEPTED"): ("restaurant", "admin"),
    ("ACCEPTED", "READY"): ("restaurant", "admin"),
    ("READY", "PICKED_UP"): ("rider", "admin"),
    ("PICKED_UP", "DELIVERED"): ("rider", "admin"),
    ("PLACED", "CANCELLED"): ("customer", "restaurant", "admin"),
    ("ACCEPTED", "CANCELLED"): ("customer", "restaurant", "admin"),
    ("READY", "CANCELLED"): ("restaurant", "admin"),
}


def create(store, actor, body, key):
    actor.require("customer")
    if not key or not key.strip() or len(key) > 128:
        raise Problem(400, "KEY_REQUIRED", "Supply an Idempotency-Key of 1 to 128 characters")
    if body.customer_id and body.customer_id != actor.id:
        raise Problem(403, "FORBIDDEN", "customer_id must match token")
    key = key.strip()
    normalized = body.model_dump(mode="json")
    normalized["customer_id"] = actor.id
    normalized["total"] = int(body.total * 100)
    for item, source in zip(normalized["items"], body.items):
        if item["price"] is not None:
            item["price"] = int(source.price * 100)
    fingerprint = hashlib.sha256(json.dumps(normalized, sort_keys=True).encode()).hexdigest()
    with store.write() as db:
        now = store.now()
        prior = db.execute("SELECT * FROM orders WHERE customer_id=? AND idem_key=?",
                           (actor.id, key)).fetchone()
        if prior:
            if prior["fingerprint"] != fingerprint:
                raise Problem(409, "KEY_REUSED", "This key belongs to a different request")
            return view(db, prior, now, store.cfg), True
        rest = db.execute("SELECT * FROM actors WHERE role='restaurant' AND id=?",
                          (body.restaurant_id,)).fetchone()
        customer = db.execute("SELECT * FROM actors WHERE role='customer' AND id=?", (actor.id,)).fetchone()
        if not rest or not customer:
            raise Problem(404, "ACTOR_NOT_FOUND", "Unknown restaurant or customer")
        pickup = body.pickup_location
        drop = body.delivery_location
        order_id = uid()
        db.execute("""INSERT INTO orders(id,customer_id,restaurant_id,status,total_minor,items,
            pickup_lat,pickup_lng,drop_lat,drop_lng,created,updated,idem_key,fingerprint)
            VALUES (?,?,?,'PLACED',?,?,?,?,?,?,?,?,?,?)""",
            (order_id, actor.id, rest["id"], normalized["total"], json.dumps(normalized["items"]),
             pickup.lat if pickup else rest["lat"], pickup.lng if pickup else rest["lng"],
             drop.lat if drop else customer["lat"], drop.lng if drop else customer["lng"],
             now, now, key, fingerprint))
        return record(db, order_id, "status", now, store.cfg), False


def transition(store, actor, order_id, target):
    with store.write() as db:
        row = get_order(db, order_id, actor)
        now = store.now()
        roles = TRANSITIONS.get((row["status"], target))
        if not roles:
            raise Problem(409, "INVALID_TRANSITION", f"Cannot go from {row['status']} to {target}")
        actor.require(*roles)
        if target == "ACCEPTED" and not row["paid"]:
            raise Problem(409, "PAYMENT_REQUIRED", "Payment must succeed first")
        if target == "PICKED_UP" and not row["rider_id"]:
            raise Problem(409, "NOT_ASSIGNED", "An assigned rider is required")
        db.execute("UPDATE orders SET status=?,updated=? WHERE id=?", (target, now, order_id))
        if target == "READY":
            db.execute("INSERT INTO jobs(order_id,due) VALUES(?,?)", (order_id, now))
        if target == "CANCELLED":
            db.execute("DELETE FROM jobs WHERE order_id=?", (order_id,))
            db.execute("UPDATE offers SET state='CANCELLED' WHERE order_id=? AND state='OPEN'", (order_id,))
        result = record(db, order_id, "status", now, store.cfg)
    store.wake.set()
    return result


def verify(raw, header, cfg, now):
    try:
        parts = [part.strip().split("=", 1) for part in header.split(",")]
        fields = dict(parts)
        ts = fields["t"]
        if len(parts) != 2 or not ts.isascii() or not ts.isdigit() or abs(now-int(ts)) > 300:
            raise ValueError()
        expected = hmac.digest(cfg.webhook_secret.encode(), ts.encode()+b"."+raw, "sha256").hex()
        if not hmac.compare_digest(expected, fields["v1"]):
            raise ValueError()
    except (KeyError, ValueError, TypeError):
        raise Problem(401, "INVALID_SIGNATURE", "Invalid signature or timestamp") from None
    try:
        return Payment.model_validate_json(raw)
    except ValidationError:
        raise Problem(422, "INVALID_EVENT", "Expected a valid payment.succeeded event") from None


def payment(store, event):
    with store.write() as db:
        if db.execute("SELECT 1 FROM payments WHERE event_id=?", (event.id,)).fetchone():
            raise Problem(409, "EVENT_REPLAY", "Event already processed")
        row = get_order(db, event.data.order_id)
        amount = int(event.data.amount * 100)
        if amount != row["total_minor"]:
            raise Problem(409, "WRONG_AMOUNT", "Payment does not match order total")
        if row["status"] != "PLACED" or row["paid"]:
            raise Problem(409, "NOT_PAYABLE", "Order is closed or already paid")
        now = store.now()
        db.execute("INSERT INTO payments VALUES(?,?,?,?)", (event.id, row["id"], amount, now))
        db.execute("UPDATE orders SET paid=1,updated=? WHERE id=?", (now, row["id"]))
        record(db, row["id"], "payment", now, store.cfg)
        return {"received": True, "order_id": row["id"], "paid": True}
