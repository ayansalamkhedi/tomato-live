"""Drive only public endpoints. Use a clean test city, never a shared production account."""
import argparse
import asyncio
import json
import math
import time
from collections import Counter, defaultdict

import httpx

from .client import create, headers, result, signed_event, status


def percentile(values, p):
    return round(sorted(values)[max(0, math.ceil(len(values)*p)-1)]*1000, 1) if values else None


async def run(args):
    start = time.monotonic()
    elapsed = lambda: time.monotonic()-start
    center = {"lat": args.lat, "lng": args.lng}
    ready, winners, complete = {}, {}, set()
    reservations, carrying = defaultdict(set), defaultdict(set)
    peak, checks, successes_by_order = Counter(), Counter(), Counter()
    claimed = set()
    latencies, offer_times = [], []
    stop = asyncio.Event()
    limits = httpx.Limits(max_connections=args.connections, max_keepalive_connections=args.connections)
    async with httpx.AsyncClient(base_url=args.url.rstrip("/"), timeout=30, limits=limits,
                                 trust_env=False) as client:
        a = result(await client.post("/api/eval/actors", json=dict(
            riders=args.riders, restaurants=10, customers=args.orders,
            rider_capacity=args.capacity, near=center)))
        riders = a["riders"]

        async def ping(idx, rider):
            angle = idx * 2.4 + elapsed() * 0.015
            radius = 0.002 + 0.00012 * (idx % 65)
            point = dict(lat=args.lat + radius*math.sin(angle), lng=args.lng + radius*math.cos(angle))
            result(await client.post(f"/api/riders/{rider['id']}/location",
                                     headers=headers(rider), json=point))
            checks["location_pings"] += 1

        async def move():
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=5)
                except TimeoutError:
                    await asyncio.gather(*(ping(i, rider) for i, rider in enumerate(riders)))

        async def produce(i):
            if args.seconds:
                await asyncio.sleep(max(0, args.seconds*i/args.orders-elapsed()))
            customer, restaurant = a["customers"][i], a["restaurants"][i % 10]
            point = dict(lat=args.lat + (i%10+1)*0.001, lng=args.lng + 0.005)
            order = await create(client, customer, restaurant, point)
            oid = order["id"]
            result(await client.post("/api/payments/webhook", **signed_event(order)))
            await status(client, restaurant, oid, "ACCEPTED")
            ready[oid] = (elapsed(), customer)
            await status(client, restaurant, oid, "READY")
            checks["ready"] += 1

        async def deliver(rider, offer):
            rid, oid = rider["id"], offer["order_id"]
            path = f"/api/riders/{rid}/offers/{offer['offer_id']}/accept"
            tries = 2 if args.race else 1
            replies = await asyncio.gather(*(client.post(path, headers=headers(rider)) for _ in range(tries)))
            successes = [r for r in replies if r.is_success]
            successes_by_order[oid] += len(successes)
            if len(successes) != 1 or any(r.status_code not in (200, 409) for r in replies) or oid in winners:
                raise AssertionError(f"claim conflict: {oid} {[r.status_code for r in replies]}")
            checks["duplicate_claims_rejected"] += tries-1
            assigned = result(successes[0])
            if assigned["rider_id"] != rid or assigned["id"] != oid:
                raise AssertionError("wrong assignment")
            winners[oid] = rid
            latencies.append(elapsed()-ready[oid][0])
            carrying[rid].add(oid)
            peak[rid] = max(peak[rid], len(carrying[rid]))
            if peak[rid] > rider["capacity"]:
                raise AssertionError("capacity exceeded")
            await status(client, rider, oid, "PICKED_UP")
            await asyncio.sleep(args.trip)
            await status(client, rider, oid, "DELIVERED")
            carrying[rid].remove(oid)
            final = result(await client.get(f"/api/orders/{oid}", headers=headers(ready[oid][1])))
            if final["status"] != "DELIVERED" or final["rider_id"] != rid:
                raise AssertionError("final state mismatch")
            complete.add(oid)

        async def poll(rider, group):
            path = f"/api/riders/{rider['id']}/offers"
            for offer in result(await client.get(path, headers=headers(rider)))["offers"]:
                oid, fid = offer["order_id"], offer["offer_id"]
                if oid not in ready or fid in claimed:
                    continue
                reservations[oid].add(rider["id"])
                if len(reservations[oid]) > 1:
                    raise AssertionError("multiple riders offered the same order before expiry")
                claimed.add(fid)
                offer_times.append(elapsed()-ready[oid][0])
                group.create_task(deliver(rider, offer))

        async def watch(group):
            while len(complete) < args.orders:
                if len(ready) > len(winners):
                    await asyncio.gather(*(poll(r, group) for r in riders))
                await asyncio.sleep(args.poll)
            stop.set()

        await asyncio.gather(*(ping(i, r) for i, r in enumerate(riders)))
        async with asyncio.timeout(max(1, args.timeout - elapsed())), asyncio.TaskGroup() as group:
            group.create_task(move())
            group.create_task(watch(group))
            for i in range(args.orders):
                group.create_task(produce(i))

    if len(winners) != args.orders or set(winners) != complete:
        raise AssertionError("missing orders")
    return dict(orders=args.orders, riders=args.riders, capacity=args.capacity,
                offer_observed_p95_ms=percentile(offer_times, .95),
                ready_to_claim_p95_ms=percentile(latencies, .95),
                elapsed_seconds=round(elapsed(), 2), unique_assignments=len(winners),
                delivered_and_verified=len(complete), max_active_per_rider=max(peak.values()),
                observed_double_assignments=sum(n > 1 for n in successes_by_order.values()),
                observed_capacity_violations=sum(peak[r["id"]] > r["capacity"] for r in riders),
                **checks)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", default="http://127.0.0.1:8000")
    p.add_argument("--orders", type=int, default=200)
    p.add_argument("--riders", type=int, default=100)
    p.add_argument("--capacity", type=int, default=2)
    p.add_argument("--seconds", type=float, default=30, help="Arrival window, 0 for a burst")
    p.add_argument("--timeout", type=float, default=120)
    p.add_argument("--trip", type=float, default=6, help="Synthetic seconds between pickup and delivery")
    p.add_argument("--race", action="store_true", help="Race two claims on every offer")
    p.add_argument("--connections", type=int, default=24)
    p.add_argument("--poll", type=float, default=.35)
    p.add_argument("--lat", type=float, default=22.7196)
    p.add_argument("--lng", type=float, default=75.8577)
    args = p.parse_args()
    if not (0 < args.riders <= 1000 and 0 < args.orders <= 1000):
        p.error("Use 1..1000 actors per role")
    print(json.dumps(asyncio.run(run(args)), indent=2))


if __name__ == "__main__":
    main()
