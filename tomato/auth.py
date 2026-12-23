import threading
import time
from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .store import Problem

ISSUER = "tomato-live"
bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Actor:
    id: str
    role: str

    def require(self, *roles):
        if self.role not in roles:
            raise Problem(403, "FORBIDDEN", "Role cannot perform this action")

    def owns_rider(self, rider_id):
        self.require("rider")
        if self.id != rider_id:
            raise Problem(403, "FORBIDDEN", "Use your own rider ID")


def mint(cfg, actor):
    now = int(time.time())
    claims = dict(iss=ISSUER, aud="api", sub=actor.id, role=actor.role,
                  iat=now, exp=now + cfg.token_ttl)
    return jwt.encode(claims, cfg.jwt_secret, algorithm="HS256")


def identify(request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None,
                                                       Depends(bearer)]) -> Actor:
    if credentials:
        try:
            data = jwt.decode(credentials.credentials, request.app.state.cfg.jwt_secret,
                              algorithms=["HS256"], audience="api", issuer=ISSUER,
                              options={"require": ["sub", "role", "exp", "iat"]})
            if data["role"] in ("customer", "restaurant", "rider", "admin"):
                return Actor(data["sub"], data["role"])
        except jwt.InvalidTokenError:
            pass
    raise Problem(401, "UNAUTHORIZED", "Valid bearer token required",
                  {"WWW-Authenticate": "Bearer"})


Identity = Annotated[Actor, Depends(identify)]


class Limiter:
    """Single-instance token buckets. Refill one full burst per minute."""

    def __init__(self):
        self.buckets = {}
        self.lock = threading.Lock()

    def check(self, scope, identity, limit):
        with self.lock:
            now = time.monotonic()
            if len(self.buckets) >= 20000:
                self.buckets = {k: v for k, v in self.buckets.items() if now - v[1] < 120}
            key = (scope, identity)
            if len(self.buckets) >= 20000 and key not in self.buckets:
                raise Problem(429, "BUSY", "Retry shortly", {"Retry-After": "5"})
            tokens, last = self.buckets.get(key, (limit, now))
            available = min(limit, tokens + (now-last)*limit/60)
            if available < 1:
                raise Problem(429, "RATE_LIMITED", "Too many requests",
                              {"Retry-After": str(max(1, int(60/limit)+1))})
            self.buckets[key] = (available-1, now)
