from .auth import Actor, mint
from .store import uid


def provision(store, body):
    """Pin fixture actors at 'near'. A rider must actually ping to become eligible."""
    result = {}
    with store.write() as db:
        for role in ("rider", "restaurant", "customer"):
            key = role + "s"
            capacity = body.rider_capacity if role == "rider" else 0
            result[key] = []
            for _ in range(getattr(body, key)):
                actor = Actor(uid(), role)
                db.execute("INSERT INTO actors VALUES(?,?,?,?,?)",
                           (actor.id, role, body.near.lat, body.near.lng, capacity))
                info = {"id": actor.id, "token": mint(store.cfg, actor)}
                if capacity:
                    info["capacity"] = capacity
                result[key].append(info)
    return result
