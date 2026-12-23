"""Wall-clock failover probe on a quiet test deployment. Takes about 31 seconds."""
import argparse
import asyncio
import time

import httpx

from .client import create, headers, result, signed_event, status


async def run(url):
    async with httpx.AsyncClient(base_url=url.rstrip("/"), timeout=75, trust_env=False) as c:
        origin = dict(lat=23.18, lng=75.78)
        actors = result(await c.post("/api/eval/actors", json=dict(
            riders=2, restaurants=1, customers=1, near=origin, rider_capacity=1)))
        nearest, alternate = actors["riders"]
        m = actors["restaurants"][0]
        u = actors["customers"][0]
        def path(actor):
            return "/api/riders/"+actor["id"]
        async def wait_for_offer(actor, oid, timeout):
            async with asyncio.timeout(timeout):
                while True:
                    offers = result(await c.get(path(actor)+"/offers", headers=headers(actor)))["offers"]
                    for f in offers:
                        if f["order_id"] == oid:
                            return f
                    await asyncio.sleep(.1)
        async def claim(actor, offer):
            return await c.post(path(actor)+"/offers/"+offer["offer_id"]+"/accept",
                                headers=headers(actor))
        for i, r in enumerate((nearest,alternate)):
            result(await c.post(path(r)+"/location", headers=headers(r),
                                json={**origin,"lat":origin["lat"]+i*.003}))
        o = await create(c,u,m,origin)
        oid = o["id"]
        result(await c.post("/api/payments/webhook", **signed_event(o)))
        await status(c,m,oid,"ACCEPTED")
        await status(c,m,oid,"READY")
        first = await wait_for_offer(nearest, oid, 5)
        started = time.monotonic()
        second = await wait_for_offer(alternate, oid, 36)
        elapsed = time.monotonic()-started
        late = await claim(nearest,first)
        current = result(await claim(alternate,second))
        if late.status_code != 410 or current["rider_id"] != alternate["id"] or elapsed < 28:
            raise AssertionError("late claim, timing or winner mismatch")
        await status(c,alternate,oid,"PICKED_UP")
        await status(c,alternate,oid,"DELIVERED")
        print(f"PASS: alternate observed after {elapsed:.2f} s, original claim HTTP 410, new rider delivered")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", default="http://127.0.0.1:8000")
    asyncio.run(run(p.parse_args().url))
