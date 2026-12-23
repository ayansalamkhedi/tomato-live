"""Hard-stop only this script's temporary child process. Requires no running server."""
import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from uuid import uuid4

import httpx

from .client import create, headers, result, signed_event, status


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


@asynccontextmanager
async def child(env):
    # Every launch uses a new loopback port but the same database and stable signing keys.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "tomato.api:create_app", "--factory",
         "--host", "127.0.0.1", "--port", str(port), "--no-access-log", "--log-level", "error"],
        env=env,
    )
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
            async with asyncio.timeout(12):
                while True:
                    require(proc.poll() is None, "Temporary process exited during startup")
                    try:
                        health = result(await client.get("/health"))
                        if health["worker"] == "running":
                            break
                    except httpx.ConnectError:
                        pass
                    await asyncio.sleep(.08)
            yield client
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "DB_PATH":str(Path(tmp)/"recovery.db"),
               "EVAL_ENABLED":"true", "JWT_SECRET":secrets.token_hex(32),
               "WEBHOOK_SECRET":os.environ.get("WEBHOOK_SECRET","whsec_aiopen_r2_test")}
        point = {"lat":22.7196,"lng":75.8577}
        key = uuid4().hex
        async with child(env) as c:
            a = result(await c.post("/api/eval/actors", json=dict(
                riders=1,restaurants=1,customers=1,rider_capacity=1,near=point)))
            rider, rest, user = a["riders"][0], a["restaurants"][0], a["customers"][0]
            rp = "/api/riders/"+rider["id"]
            order = await create(c,user,rest,point,key)
            oid = order["id"]
            event = signed_event(order)
            result(await c.post("/api/payments/webhook", **event))
            await status(c,rest,oid,"ACCEPTED")
            await status(c,rest,oid,"READY")
            # Intentionally no rider ping. READY work cannot be assigned yet.
        async with child(env) as c:
            require((await create(c,user,rest,point,key))["id"] == oid, "Lost idempotency key")
            require((await c.post("/api/payments/webhook",**event)).status_code == 409, "Replay accepted")
            result(await c.post(rp+"/location",headers=headers(rider),json=point))
            async with asyncio.timeout(5):
                while True:
                    offers = result(await c.get(rp+"/offers",headers=headers(rider)))["offers"]
                    if offers:
                        break
                    await asyncio.sleep(.1)
            require(len(offers)==1 and offers[0]["order_id"]==oid,"READY job missing or duplicated")
            claim = rp+"/offers/"+offers[0]["offer_id"]+"/accept"
        async with child(env) as c:
            assigned = result(await c.post(claim,headers=headers(rider)))
            require(assigned["rider_id"] == rider["id"],"Open offer lost")
        async with child(env) as c:
            require((await c.post(claim,headers=headers(rider))).status_code == 409,"Second claim accepted")
            await status(c,rider,oid,"PICKED_UP")
            final = await status(c,rider,oid,"DELIVERED")
            require(final["status"]=="DELIVERED" and final["id"]==oid,"Wrong terminal state")
        print("PASS | three forced restarts | one order, payment and winner | DELIVERED")


if __name__ == "__main__":
    asyncio.run(run())
