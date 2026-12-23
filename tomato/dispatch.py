"""Durable work queue, spatial matching and offer acceptance."""
import logging
import math
import threading
import time

from .store import Problem, uid
from .routes import EARTH_KM, distance
from .tracking import record

log = logging.getLogger(__name__)
ACTIVE = "status IN ('READY','PICKED_UP')"


def ping(store, actor, rider_id, point):
    actor.owns_rider(rider_id)
    with store.write() as db:
        now = store.now()
        db.execute("""INSERT INTO positions(rider_id,lat,lng,seen) VALUES(?,?,?,?)
                      ON CONFLICT(rider_id) DO UPDATE SET
                      lat=excluded.lat,lng=excluded.lng,seen=excluded.seen""",
                   (rider_id, point.lat, point.lng, now))
        for order in db.execute(f"SELECT id FROM orders WHERE rider_id=? AND {ACTIVE}", (rider_id,)):
            record(db, order["id"], "location", now, store.cfg)
    return {"rider_id": rider_id, "online": True, "last_seen": now}


def bounds(lat, lng, km):
    """Spherical bounding rectangle(s), including poles and the antimeridian."""
    angle = km / EARTH_KM
    delta = math.degrees(angle)
    north, south = lat + delta, lat - delta
    if north >= 90 or south <= -90:
        yield north, south, 180, -180
        return
    width = math.degrees(math.asin(min(1, math.sin(angle)/math.cos(math.radians(lat)))))
    east, west = lng + width, lng - width
    yield north, south, min(180, east), max(-180, west)
    if west < -180:
        yield north, south, 180, west + 360
    if east > 180:
        yield north, south, east - 360, -180


CANDIDATES = f"""
SELECT p.rider_id, p.lat, p.lng, p.seen
FROM geo AS g CROSS JOIN positions AS p ON p.k=g.k
JOIN actors AS a ON a.id=p.rider_id
WHERE g.min_lat<=? AND g.max_lat>=? AND g.min_lng<=? AND g.max_lng>=?
AND p.seen>?
AND a.capacity > (
    SELECT count(*) FROM orders WHERE rider_id=p.rider_id AND {ACTIVE}
) + (
    SELECT count(*) FROM offers WHERE rider_id=p.rider_id AND state='OPEN' AND expires>?
)
"""


def nearest(db, row, cfg, now, radius):
    origin = (row["pickup_lat"], row["pickup_lng"])
    previous = dict(db.execute("""SELECT rider_id,max(expires) FROM offers
                                  WHERE order_id=? GROUP BY rider_id""", (row["id"],)))
    best = None
    for rectangle in bounds(*origin, radius):
        for r in db.execute(CANDIDATES, (*rectangle, now-cfg.offline_after, now)):
            km = distance(origin, (r["lat"], r["lng"]))
            if km > radius:
                continue
            rider = r["rider_id"]
            # Untried riders first, then rotate oldest expired offers if everyone timed out.
            if rider in previous and previous[rider] + min(5, cfg.offer_ttl) > now:
                continue
            rank = previous.get(rider, 0), km, rider, r["seen"]
            if best is None or rank < best:
                best = rank
    return best


def process(db, row, cfg, now, radius):
    oid = row["id"]
    if row["status"] != "READY" or row["rider_id"]:
        db.execute("DELETE FROM jobs WHERE order_id=?", (oid,))
        return
    current = db.execute("""SELECT o.id, o.expires, p.seen FROM offers o
        JOIN positions p ON p.rider_id=o.rider_id WHERE o.order_id=? AND o.state='OPEN'""",
        (oid,)).fetchone()
    if current:
        deadline = min(current["expires"], current["seen"] + cfg.offline_after)
        if deadline > now:
            db.execute("UPDATE jobs SET due=? WHERE order_id=?", (deadline, oid))
            return
        db.execute("UPDATE offers SET state='EXPIRED' WHERE id=?", (current["id"],))
    candidate = nearest(db, row, cfg, now, radius)
    if not candidate:
        # No busy loop in an empty city. Expired offers remain available for audit.
        retry = min(2.0, 0.25 * (2 ** min(3, row["attempts"])))
        db.execute("UPDATE jobs SET due=?,attempts=attempts+1 WHERE order_id=?", (now+retry, oid))
        return
    _, km, rider, seen = candidate
    expires = now + cfg.offer_ttl
    db.execute("""INSERT INTO offers(id,order_id,rider_id,created,expires,state,distance_km,radius_km)
                  VALUES(?,?,?,?,?,'OPEN',?,?)""", (uid(), oid, rider, now, expires, km, radius))
    db.execute("UPDATE jobs SET due=?,attempts=0 WHERE order_id=?",
               (min(expires, seen + cfg.offline_after), oid))


def dispatch_once(store):
    with store.read() as db:
        due = db.execute("SELECT due FROM jobs ORDER BY due LIMIT 1").fetchone()
        if not due or due[0] > store.now():
            return 0
    # Re-read after taking the write lock. No network I/O while holding it.
    with store.write() as db:
        batch = db.execute("""SELECT o.*,j.attempts FROM jobs j JOIN orders o ON o.id=j.order_id
            WHERE j.due<=? ORDER BY j.due LIMIT 8""", (store.now(),)).fetchall()
        # Under a backlog, expand the search area, retaining exact nearest-first ranking.
        backlog = db.execute("""SELECT count(*) FROM (SELECT 1 FROM jobs j WHERE NOT EXISTS
            (SELECT 1 FROM offers f WHERE f.order_id=j.order_id AND f.state='OPEN' AND f.expires>?)
            LIMIT 8)""", (store.now(),)).fetchone()[0]
        radius = store.cfg.radius * (2 if backlog >= 8 else 1)
        for row in batch:
            process(db, row, store.cfg, store.now(), radius)
        return len(batch)


class Worker(threading.Thread):
    def __init__(self, store):
        super().__init__(name="dispatch", daemon=True)
        self.store = store
        self.stopping = threading.Event()
        self.heartbeat = time.monotonic()

    def run(self):
        while not self.stopping.is_set():
            try:
                self.store.wake.clear()
                processed = dispatch_once(self.store)
                self.heartbeat = time.monotonic()
                if not processed:
                    self.store.wake.wait(0.12)
                else:
                    time.sleep(0.001)  # yield the writer to pending requests
            except Exception:
                log.exception("dispatch batch rolled back, retrying")
                self.stopping.wait(0.5)

    def stop(self):
        self.stopping.set()
        self.store.wake.set()
        self.join()


def offers(store, actor, rider_id):
    actor.owns_rider(rider_id)
    with store.read() as db:
        now = store.now()
        rows = db.execute("""SELECT f.id AS offer_id, f.order_id, f.expires AS expires_at,
            f.distance_km,f.radius_km FROM offers f JOIN positions p ON p.rider_id=f.rider_id
            WHERE f.rider_id=? AND f.state='OPEN' AND f.expires>? AND p.seen>?
            ORDER BY f.created""", (rider_id, now, now-store.cfg.offline_after))
        return {"offers": [dict(row) for row in rows]}


def accept(store, actor, rider_id, offer_id):
    actor.owns_rider(rider_id)
    with store.write() as db:
        now = store.now()  # deadline checked after lock acquisition
        offer = db.execute("SELECT * FROM offers WHERE id=? AND rider_id=?",
                           (offer_id, rider_id)).fetchone()
        if not offer:
            raise Problem(404, "OFFER_NOT_FOUND", "Unknown offer for this rider")
        if offer["state"] == "EXPIRED" or (offer["state"] == "OPEN" and offer["expires"] <= now):
            raise Problem(410, "OFFER_EXPIRED", "The deadline has passed")
        if offer["state"] != "OPEN":
            raise Problem(409, "OFFER_CLOSED", "Offer is no longer open")
        rider = db.execute("""SELECT a.capacity,p.seen FROM actors a JOIN positions p
                            ON p.rider_id=a.id WHERE a.id=?""", (rider_id,)).fetchone()
        if not rider or rider["seen"] <= now-store.cfg.offline_after:
            raise Problem(409, "OFFLINE", "Rider is offline")
        load = db.execute(f"SELECT count(*) FROM orders WHERE rider_id=? AND {ACTIVE}",
                          (rider_id,)).fetchone()[0]
        if load >= rider["capacity"]:
            raise Problem(409, "CAPACITY", "Rider has no free slots")
        oid = offer["order_id"]
        updated = db.execute("""UPDATE offers SET state='ACCEPTED' WHERE id=?
            AND state='OPEN' AND expires>?""", (offer_id, now))
        if updated.rowcount != 1:
            raise Problem(409, "OFFER_CLOSED", "Offer is no longer open")
        assigned = db.execute("""UPDATE orders SET rider_id=?,assigned_at=?,updated=?
            WHERE id=? AND status='READY' AND rider_id IS NULL""", (rider_id, now, now, oid))
        if assigned.rowcount != 1:
            raise Problem(409, "ORDER_CLOSED", "Order cannot be assigned")
        db.execute("DELETE FROM jobs WHERE order_id=?", (oid,))
        return record(db, oid, "assigned", now, store.cfg)
