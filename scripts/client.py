"""HTTP helpers shared by the black-box checks. No application imports."""
import hashlib
import hmac
import json
import os
import time
from uuid import uuid4


def headers(actor):
    return {"Authorization": "Bearer " + actor["token"]}


def result(response):
    if not response.is_success:
        raise RuntimeError(f"{response.request.method} {response.request.url.path}: "
                           f"HTTP {response.status_code} {response.text[:240]}")
    return response.json()


def signed_event(order, event_id=None, timestamp=None, amount=None):
    secret = os.getenv("WEBHOOK_SECRET", "whsec_aiopen_r2_test")
    ts = str(timestamp if timestamp is not None else int(time.time()))
    data = {"order_id": order["id"], "amount": amount if amount is not None else order["total"]}
    raw = json.dumps({"id": event_id or uuid4().hex, "type": "payment.succeeded", "data": data},
                     separators=(",", ":")).encode()
    signature = hmac.new(secret.encode(), ts.encode()+b"."+raw, hashlib.sha256).hexdigest()
    return {"content": raw, "headers": {"Content-Type": "application/json",
                                         "X-Signature": f"t={ts},v1={signature}"}}


async def status(client, actor, oid, target):
    return result(await client.post(f"/api/orders/{oid}/status", headers=headers(actor),
                                    json={"status": target}))


async def create(client, customer, restaurant, point, key=None):
    body = dict(restaurant_id=restaurant["id"], delivery_location=point,
                items=[dict(name="Poha", quantity=2, price=45), dict(name="Chai", price=15)])
    return result(await client.post("/api/orders", json=body,
                                    headers={**headers(customer), "Idempotency-Key": key or uuid4().hex}))
