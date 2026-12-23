"""Open actual customer SSE connections and measure receipt against local ping start times."""
import argparse
import asyncio
import json
import math
import time
from uuid import uuid4

import httpx

from .client import headers, result, signed_event, status


def location(index, step):
    # A grid makes each courier the unique nearest rider to their own pickup.
    return {"lat": 22.31 + .002 * (index // 20) + .0003 * step,
            "lng": 75.51 + .002 * (index % 20)}


def check(ok, message):
    if not ok:
        raise AssertionError(message)


async def run(url, count, rounds, interval):
    limits = httpx.Limits(max_connections=24, max_keepalive_connections=24)
    stream_limits = httpx.Limits(max_connections=count + 2, max_keepalive_connections=0)
    params = dict(base_url=url.rstrip("/"), trust_env=False, timeout=60)
    async with (httpx.AsyncClient(**params, limits=limits) as c,
                httpx.AsyncClient(**params, limits=stream_limits) as feed):
        actors = result(await c.post("/api/eval/actors", json=dict(
            near=location(0, 0), restaurants=1, customers=count, riders=count, rider_capacity=1)))
        riders = actors["riders"]
        users = actors["customers"]
        restaurant = actors["restaurants"][0]
        prefix = ["/api/riders/"+r["id"] for r in riders]
        opened, picked = [asyncio.Event() for _ in riders], [asyncio.Event() for _ in riders]
        sent = {}
        latency, tracking = [], []
        async def setup(i):
            body = dict(restaurant_id=restaurant["id"], total=89.50, pickup_location=location(i,0),
                        delivery_location=location(i,rounds+1))
            result(await c.post(prefix[i]+"/location", json=location(i,0), headers=headers(riders[i])))
            order = result(await c.post("/api/orders", json=body, headers={
                **headers(users[i]),"Idempotency-Key":uuid4().hex}))
            result(await c.post("/api/payments/webhook", **signed_event(order)))
            await status(c, restaurant, order["id"], "ACCEPTED")
            return order["id"]

        orders = await asyncio.gather(*(setup(i) for i in range(count)))

        async def listen(i):
            oid = orders[i]
            events = []
            previous = math.inf
            last_seq = -1
            step = 0
            async with feed.stream("GET", "/api/orders/"+oid+"/track", headers=headers(users[i])) as r:
                check(r.status_code == 200, "SSE authorization failed")
                async for line in r.aiter_lines():
                    if line.startswith("id: "):
                        seq = int(line[4:])
                        check(seq > last_seq, "Duplicate or out-of-order event ID")
                        last_seq = seq
                    if not line.startswith("data: "):
                        continue
                    state = json.loads(line[6:])
                    check(state["id"] == oid and state["customer_id"] == users[i]["id"], "Event crossed customers")
                    kind = state["type"]
                    events.append((kind,state["status"]))
                    if kind == "snapshot":
                        opened[i].set()
                    if kind == "assigned":
                        check(state["rider_id"] == riders[i]["id"], "Mismatched rider")
                    if state["status"] == "PICKED_UP":
                        check(state["eta_seconds"] < previous, "ETA did not decrease on the approach")
                        previous = state["eta_seconds"]
                        picked[i].set()
                    if kind == "location":
                        step += 1
                        check(state["rider_location"] == location(i,step), "GPS mismatch")
                        latency.append(time.monotonic()-sent[i,step])
                    if state["status"] == "DELIVERED":
                        check(state["eta_seconds"] == 0 and state["rider_location"] is None,
                              "Terminal event still exposes rider location")
                        break
            want = [("snapshot","ACCEPTED"), ("status","READY"), ("assigned","READY"),
                    ("status","PICKED_UP")] + [("location","PICKED_UP")]*rounds + [("status","DELIVERED")]
            check(events == want, f"Unexpected stream sequence {events}")
            tracking.append(len(events))

        async def assign(i):
            await status(c,restaurant,orders[i],"READY")
            async with asyncio.timeout(15):
                while True:
                    offers = result(await c.get(prefix[i]+"/offers",headers=headers(riders[i])))["offers"]
                    if offers:
                        break
                    await asyncio.sleep(.1)
            check(len(offers)==1 and offers[0]["order_id"]==orders[i],"Nearest rider mismatch")
            path = prefix[i]+"/offers/"+offers[0]["offer_id"]+"/accept"
            result(await c.post(path,headers=headers(riders[i])))
            await status(c,riders[i],orders[i],"PICKED_UP")

        async def ping(i, step):
            sent[i, step] = time.monotonic()
            result(await c.post(prefix[i]+"/location", json=location(i,step), headers=headers(riders[i])))

        async with asyncio.timeout(75+interval*rounds), asyncio.TaskGroup() as group:
            for i in range(count):
                group.create_task(listen(i))
            await asyncio.gather(*(e.wait() for e in opened))
            await asyncio.gather(*(assign(i) for i in range(count)))
            await asyncio.gather(*(e.wait() for e in picked))
            t0 = time.monotonic()
            for step in range(1, rounds+1):
                await asyncio.sleep(max(0, t0+(step-1)*interval-time.monotonic()))
                await asyncio.gather(*(ping(i,step) for i in range(count)))
            await asyncio.gather(*(status(c,riders[i],orders[i],"DELIVERED") for i in range(count)))
        latency.sort()
        pct = lambda f: round(1000*latency[math.ceil(f*len(latency))-1],1)
        return {"streams_verified":len(tracking), "frames_verified":sum(tracking),
                "location_frames_verified":len(latency), "movement_interval_s":interval,
                "ping_to_frame_p50_ms":pct(.5), "ping_to_frame_p95_ms":pct(.95),
                "ping_to_frame_max_ms":pct(1)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url",default="http://127.0.0.1:8000")
    parser.add_argument("--count",type=int,default=100)
    parser.add_argument("--rounds",type=int,default=3)
    parser.add_argument("--interval",type=float,default=5)
    args = parser.parse_args()
    if not 1 <= args.count <= 250 or not 1 <= args.rounds <= 50 or not 0 < args.interval <= 10:
        parser.error("Use 1–250 streams, 1–50 rounds and an interval in (0,10] seconds")
    print(json.dumps(asyncio.run(run(args.url,args.count,args.rounds,args.interval)),indent=2))
