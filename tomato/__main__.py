import argparse
import os

import uvicorn

from .api import build
from .auth import Actor, mint
from .config import Config
from .store import uid


def main():
    parser = argparse.ArgumentParser(description="Tomato Live dispatch")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--demo", action="store_true", help="Local evaluation, ephemeral JWT key")
    group.add_argument("--admin-token", action="store_true", help="Print an admin token for the configured host")
    options = parser.parse_args()
    cfg = Config.from_env(options.demo)
    if options.admin_token:
        print(mint(cfg, Actor(uid(), "admin")))
        return
    uvicorn.run(build(cfg), host="127.0.0.1" if options.demo else "0.0.0.0",
                port=int(os.getenv("PORT", "8000")), access_log=False, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
