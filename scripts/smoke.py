"""Live-link preflight: signed payment, real queue, streaming, support and delivery."""
import argparse
import asyncio
import json
import time
import secrets
from uuid import uuid4

import httpx

from .client import create, headers, result, signed_event, status


def check(condition, explanation):
    if not condition:
        raise RuntimeError(explanation)


async def run(url):
    # Repeated preflights should not tie with a still-online rider from the previous run.
    point = {"lat": 22.96 + secrets.randbelow(10000)/1e6, "lng": 76.05 + secrets.randbelow(10000)/1e6}
    end = {"lat": point["lat"] + .01, "lng": point["lng"] + .004}
    async with httpx.AsyncClient(base_url=url.rstrip("/"), timeout=80, trust_env=False) as c:
        health = result(await c.get("/health"))
        check(health["evaluation"] and health["worker"] == "running", "Enable evaluation and dispatch")
        check((await c.get("/docs")).is_success, "Docs missing")
        check("/api/orders/{id}/track" in result(await c.get("/openapi.json"))["paths"], "SSE missing")
        actors = result(await c.post("/api/eval/actors", json=dict(
            riders=1, restaurants=1, customers=2, rider_capacity=2, near=point)))
        r, m = actors["riders"][0], actors["restaurants"][0]
        u, stranger = actors["customers"]
        rp = "/api/riders/" + r["id"]
        result(await c.post(rp+"/location", headers=headers(r), json=point))
        key = uuid4().hex
        o = await create(c, u, m, end, key)
        oid = o["id"]
        check(oid == (await create(c, u, m, end, key))["id"], "Idempotency failed")
        path = "/api/orders/" + oid
        check((await c.get(path, headers=headers(stranger))).status_code == 403, "Ownership leak")
        unpaid = await c.post(path+"/status", headers=headers(m), json={"status":"ACCEPTED"})
        check(unpaid.status_code == 409, "Payment gate failed")
        started = time.monotonic()
        async with c.stream("GET", path+"/track", headers=headers(u)) as resp:
            check("text/event-stream" in resp.headers.get("content-type", ""), "Incorrect SSE response")
            lines = resp.aiter_lines()
            async def next_event(kind):
                async with asyncio.timeout(7):
                    async for line in lines:
                        if line.startswith("data:"):
                            state = json.loads(line[5:])
                            check(state["type"] == kind and state["id"] == oid,
                                  "Unexpected tracking frame " + str(state["type"]))
                            print(kind, state["status"], "ETA", state["eta_seconds"])
                            return state
                    raise RuntimeError("SSE closed early")

            await next_event("snapshot")
            payment = signed_event(o)
            result(await c.post("/api/payments/webhook", **payment))
            check((await c.post("/api/payments/webhook", **payment)).status_code == 409, "Replay accepted")
            await next_event("payment")
            for stage in ("ACCEPTED", "READY"):
                await status(c, m, oid, stage)
                await next_event("status")
            offer = None
            async with asyncio.timeout(10):
                while not offer:
                    offers = result(await c.get(rp+"/offers", headers=headers(r)))["offers"]
                    offer = next((f for f in offers if f["order_id"] == oid), None)
                    if not offer:
                        await asyncio.sleep(.15)
            result(await c.post(rp+"/offers/"+offer["offer_id"]+"/accept", headers=headers(r)))
            check((await next_event("assigned"))["rider_id"] == r["id"], "Wrong rider")
            await status(c,r,oid,"PICKED_UP")
            before = await next_event("status")
            result(await c.post(rp+"/location", headers=headers(r), json=end))
            after = await next_event("location")
            check(after["eta_seconds"] < before["eta_seconds"], "ETA did not fall")
            for question, intent in [("Where is my order?", "track"), ("Why is it late?", "delay")]:
                answer = result(await c.post("/api/support/ask", headers=headers(u),
                                             json=dict(question=question,order_id=oid)))
                check(answer["intent"] == intent and answer["status"] == "PICKED_UP"
                      and answer["tool_calls"][0]["result"]["id"] == oid, "Support mismatch")
            await status(c,r,oid,"DELIVERED")
            check((await next_event("status"))["status"] == "DELIVERED", "Missing terminal event")
        print(f"PASS: {oid} | stream to delivery {time.monotonic()-started:.2f}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    asyncio.run(run(parser.parse_args().url))
