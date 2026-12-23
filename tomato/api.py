import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from . import dispatch, orders, routes, support, tracking
from .actors import provision
from .auth import Identity, Limiter
from .config import TEST_SECRET, Config
from .models import (Actors, Change, DelayReport, ErrorEnvelope, Fixtures, Itinerary,
                     LocationReceipt, NewOrder, Offers, OrderView, Payment, PaymentReceipt,
                     Ping, Question, SupportReply)
from .store import Problem, Store

STATIC = Path(__file__).with_name("static")
ERRORS = {code: {"model": ErrorEnvelope} for code in (400, 401, 403, 404, 409, 410, 422, 429)}
PAYMENT_SCHEMA = Payment.model_json_schema(ref_template="#/components/schemas/{model}")
PAYMENT_DEFS = PAYMENT_SCHEMA.pop("$defs", {})


def error(status, code, message, details=None, headers=None):
    return JSONResponse({"error": {"code": code, "message": message, "details": details or []}},
                        status_code=status, headers=headers)


def build(cfg: Config, *, clock=time.time, run_worker=True):
    @asynccontextmanager
    async def lifespan(app):
        nonlocal store, worker
        store = app.state.store = Store(cfg, clock)
        worker = dispatch.Worker(store)
        if run_worker:
            worker.start()
        try:
            yield
        finally:
            if run_worker:
                worker.stop()
            store.close()

    store = worker = None
    app = FastAPI(title="Tomato Live", version="1.0.0", lifespan=lifespan,
                  description="Dispatch and tracking API. Use a fixture actor's token in Authorize. "
                              "Coordinates are degrees. Amounts are rupees. Times are Unix seconds.",
                  responses=ERRORS)
    app.state.cfg = cfg
    limiter = Limiter()

    @app.exception_handler(Problem)
    async def problem(_, exc):
        return error(exc.status, exc.code, str(exc), headers=exc.headers)

    @app.exception_handler(HTTPException)
    async def http_error(_, exc):
        return error(exc.status_code, "HTTP_ERROR", str(exc.detail), headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        if request.url.path == "/api/payments/webhook" and "X-Signature" not in request.headers:
            return error(401, "INVALID_SIGNATURE", "Missing X-Signature")
        details = [{"field": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in exc.errors()]
        return error(422, "VALIDATION_ERROR", "Invalid request", details)

    @app.exception_handler(Exception)
    async def unexpected(_, exc):
        logging.exception("Unhandled request error")
        return error(500, "INTERNAL_ERROR", "Unable to complete request")

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/health", tags=["Service"])
    def health():
        if run_worker and (not worker.is_alive() or time.monotonic()-worker.heartbeat > 10):
            raise Problem(503, "WORKER_DOWN", "Dispatch is unhealthy")
        with store.read() as db:
            db.execute("SELECT 1 FROM jobs LIMIT 1").fetchone()
        return {"status": "ok", "worker": "running" if run_worker else "disabled",
                "evaluation": cfg.evaluation,
                "demo_enabled": cfg.evaluation and cfg.webhook_secret == TEST_SECRET}

    @app.post("/api/eval/actors", response_model=Actors, tags=["Evaluation"])
    def actors(body: Fixtures, request: Request):
        """Test fixtures. Riders become eligible on their first location ping."""
        if not cfg.evaluation:
            raise Problem(404, "DISABLED", "Evaluation is disabled")
        limiter.check("actors", request.client.host if request.client else "local", cfg.eval_limit)
        return provision(store, body)

    @app.post("/api/orders", response_model=OrderView, status_code=201,
              responses={200: {"model": OrderView, "description": "Idempotent retry"}}, tags=["Orders"])
    def create_order(body: NewOrder, actor: Identity, response: Response,
                     idempotency_key: Annotated[str, Header(min_length=1, max_length=128)]):
        """Customer only. Supply a total or priced items. Reuse the key only for the same request."""
        result, replay = orders.create(store, actor, body, idempotency_key)
        if replay:
            response.status_code = 200
            response.headers["Idempotent-Replayed"] = "true"
        return result

    @app.get("/api/orders/{id}", response_model=OrderView, tags=["Orders"])
    def order(id: str, actor: Identity):
        """Visible to the customer, owning restaurant, assigned rider and admin."""
        with store.read() as db:
            return tracking.view(db, tracking.get_order(db, id, actor), store.now(), cfg)

    @app.post("/api/orders/{id}/status", response_model=OrderView, tags=["Orders"])
    def set_status(id: str, body: Change, actor: Identity):
        """Restaurant ACCEPTED then READY. Assigned rider PICKED_UP then DELIVERED."""
        return orders.transition(store, actor, id, body.status)

    @app.post("/api/payments/webhook", response_model=PaymentReceipt, tags=["Payments"], openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {"schema": PAYMENT_SCHEMA}}}})
    async def webhook(request: Request, x_signature: Annotated[str, Header(alias="X-Signature")]):
        """HMAC-SHA256 over ASCII timestamp, '.' and exact raw body. t=...,v1=... . Window ±300 s."""
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw)+len(chunk) > 16384:
                raise Problem(413, "TOO_LARGE", "Webhook exceeds 16 KiB")
            raw.extend(chunk)
        event = orders.verify(bytes(raw), x_signature or "", cfg, store.now())
        return await run_in_threadpool(orders.payment, store, event)

    @app.post("/api/riders/{id}/location", response_model=LocationReceipt, tags=["Riders"])
    def location(id: str, body: Ping, actor: Identity):
        """Ping every five seconds. Freshness uses server receipt time."""
        return dispatch.ping(store, actor, id, body)

    @app.get("/api/riders/{id}/route", response_model=Itinerary, tags=["Riders"])
    def route(id: str, actor: Identity):
        """Shortest feasible stop order for up to two active deliveries, with pickup precedence."""
        return routes.route(store, actor, id)

    @app.get("/api/riders/{id}/offers", response_model=Offers, tags=["Riders"])
    def offers(id: str, actor: Identity):
        return dispatch.offers(store, actor, id)

    @app.post("/api/riders/{id}/offers/{offerId}/accept", response_model=OrderView, tags=["Riders"])
    def accept(id: str, offerId: str, actor: Identity):
        """Claim an open offer. A late claim returns 410 even before the next worker pass."""
        return dispatch.accept(store, actor, id, offerId)

    @app.get("/api/orders/{id}/track", tags=["Tracking"], response_class=StreamingResponse,
             responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}})
    def track(id: str, actor: Identity, last_event_id: Annotated[int | None, Header(ge=0)] = None):
        """Bearer-authenticated SSE with snapshot, payment, status, assigned, location, eta and offline frames."""
        start = tracking.start_feed(store, id, actor, last_event_id)
        return StreamingResponse(tracking.stream(store, id, start), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache, no-transform",
                                          "X-Accel-Buffering": "no"})

    @app.post("/api/support/ask", response_model=SupportReply, tags=["Support"])
    def ask(body: Question, actor: Identity):
        """Ask about location, ETA or delay. Tool calls are read only and restricted to this order."""
        limiter.check("support", actor.id, cfg.support_limit)
        return support.ask(store, actor, body)

    @app.get("/api/admin/delays", response_model=DelayReport, tags=["Support"])
    def delays(actor: Identity, limit: Annotated[int, Query(ge=1, le=500)] = 100):
        """Admin only. Classify the oldest active stages in the selected sample."""
        return support.ops(store, actor, limit)

    # The webhook must verify original bytes before deserializing its body.
    original = app.openapi
    def schema():
        result = original()
        result["components"]["schemas"].update(PAYMENT_DEFS)
        return result
    app.openapi = schema
    return app


def create_app():
    return build(Config.from_env())
