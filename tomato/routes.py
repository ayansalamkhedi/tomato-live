"""Precedence-constrained two-order routing for one rider."""
from itertools import permutations
import math

from .store import Problem

EARTH_KM = 6371.009
TRAVEL_SECONDS_PER_KM = 225  # 20 km/h with a 1.25 road multiplier


def distance(a, b):
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2-lat1)/2)**2
         + math.cos(lat1)*math.cos(lat2)*math.sin((lng2-lng1)/2)**2)
    return 2 * EARTH_KM * math.asin(math.sqrt(min(1, h)))


def plan(origin, orders):
    """Minimize distance first, then sum of arrival times. Never reorder actual state."""
    if len(orders) > 2:
        raise Problem(409, "ROUTE_LIMIT", "Routing supports at most two active orders")
    stops = []
    for row in orders:
        if row["status"] == "READY":
            stops.append(("pickup", row["id"], (row["pickup_lat"], row["pickup_lng"])))
        stops.append(("dropoff", row["id"], (row["drop_lat"], row["drop_lng"])))
    # Columns may coincide. Cache at most 5x5 distances per plan.
    points = {origin, *(s[2] for s in stops)}
    km = {(a,b): distance(a,b) for a in points for b in points}
    on_board = {row["id"] for row in orders if row["status"] == "PICKED_UP"}
    best = result = None
    for sequence in permutations(stops):
        collected = on_board.copy()
        here, total, elapsed, score = origin, 0, 0, 0
        steps = []
        for action, oid, point in sequence:
            if action == "dropoff" and oid not in collected:
                break
            leg = km[here, point]
            total += leg
            elapsed += leg * TRAVEL_SECONDS_PER_KM
            if action == "pickup":
                collected.add(oid)
                elapsed += 60
            else:
                elapsed += 30
                score += elapsed
            steps.append(dict(action=action, order_id=oid, lat=point[0], lng=point[1],
                              eta_seconds=math.ceil(elapsed)))
            here = point
        else:
            rank = (round(total, 8), score)
            if best is None or rank < best:
                best = rank
                result = dict(batched=len(orders)==2, distance_km=round(total, 4), stops=steps)
    return result


def active(db, rider_id):
    return db.execute("""SELECT * FROM orders WHERE rider_id=? AND status IN ('READY','PICKED_UP')
                         ORDER BY assigned_at,id LIMIT 3""", (rider_id,)).fetchall()


def route(store, actor, rider_id):
    actor.owns_rider(rider_id)
    with store.read() as db:
        pos = db.execute("SELECT * FROM positions WHERE rider_id=?", (rider_id,)).fetchone()
        if not pos or pos["seen"] <= store.now()-store.cfg.offline_after:
            raise Problem(409, "OFFLINE", "A fresh location is required")
        return plan((pos["lat"],pos["lng"]), active(db, rider_id))
