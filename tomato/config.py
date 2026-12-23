import os
import secrets
from dataclasses import dataclass

TEST_SECRET = "whsec_aiopen_r2_test"


@dataclass(frozen=True)
class Config:
    db_path: str
    jwt_secret: str
    webhook_secret: str
    evaluation: bool = False
    radius: float = 5.0
    offer_ttl: float = 30
    offline_after: float = 60
    token_ttl: int = 86400
    eval_limit: int = 60
    support_limit: int = 60

    def __post_init__(self):
        if len(self.jwt_secret.encode()) < 32 or not self.webhook_secret:
            raise ValueError("Provide JWT_SECRET (at least 32 bytes) and WEBHOOK_SECRET")
        if self.jwt_secret == self.webhook_secret or not 0 < self.radius <= 100:
            raise ValueError("Use distinct keys and a radius in (0, 100] km")
        if self.db_path == ":memory:":
            raise ValueError("WAL requires a file database")

    @classmethod
    def from_env(cls, demo=False):
        # Explicit --demo is local only. Its tokens die with the process.
        return cls(
            db_path=os.getenv("DB_PATH", "data/tomato.db"),
            jwt_secret=os.getenv("JWT_SECRET") or (secrets.token_hex(32) if demo else ""),
            webhook_secret=os.getenv("WEBHOOK_SECRET") or (TEST_SECRET if demo else ""),
            evaluation=demo or os.getenv("EVAL_ENABLED", "").lower() in {"true", "yes", "1"},
            radius=float(os.getenv("DISPATCH_RADIUS_KM", "5")),
        )
