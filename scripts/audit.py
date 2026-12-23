"""Independently audit a fresh simulator DB via read-only queries in commit order."""
import argparse
import json
import sqlite3
from collections import Counter
from pathlib import Path


def audit(path, expected):
    db = sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
            raise AssertionError("database integrity check failed")
        caps = dict(db.execute("SELECT id,capacity FROM actors WHERE role='rider'"))
        assigned, terminal = {}, set()
        load = Counter()
        peak = 0
        for row in db.execute("SELECT order_id,kind,payload FROM events ORDER BY seq"):
            data = json.loads(row["payload"])
            rid, oid = data["rider_id"], row["order_id"]
            if row["kind"] == "assigned":
                if oid in assigned:
                    raise AssertionError("multiple assignment events")
                assigned[oid] = rid
                load[rid] += 1
                peak = max(peak, load[rid])
                if load[rid] > caps[rid]:
                    raise AssertionError("capacity violation")
            if row["kind"] == "status" and data["status"] == "DELIVERED":
                if oid in terminal or assigned.get(oid) != rid:
                    raise AssertionError("delivery without matching assignment")
                terminal.add(oid)
                load[rid] -= 1
        winners = dict(db.execute("SELECT order_id,rider_id FROM offers WHERE state='ACCEPTED'"))
        if assigned != winners or set(winners) != terminal or len(winners) != expected or any(load.values()):
            raise AssertionError("incomplete or inconsistent assignment history")
        times = [r[0] for r in db.execute("""SELECT f.created-e.occurred FROM offers f
            JOIN events e ON e.order_id=f.order_id WHERE f.state='ACCEPTED' AND e.kind='status'
            AND json_extract(e.payload,'$.status')='READY' ORDER BY 1""")]
        if len(times) != expected:
            raise AssertionError("missing READY or offer events")
        import math
        return dict(verified_deliveries=len(terminal), peak_rider_load=peak,
                    distinct_riders_assigned=len(set(winners.values())),
                    ready_to_offer_p95_ms=round(times[math.ceil(.95*len(times))-1]*1000,2),
                    result="pass")
    finally:
        db.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path")
    p.add_argument("--expected", type=int, required=True)
    args = p.parse_args()
    print(json.dumps(audit(args.path,args.expected),indent=2))
