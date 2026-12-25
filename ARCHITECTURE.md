# Tomato Live architecture

A restaurant can mark a paid order ready even when every rider is busy. The API commits the new state and a dispatch job together. A background thread searches for a rider and retries until the order is claimed or cancelled. Both the job and any outstanding reservation survive a process restart on the same disk.

[Live API](https://tomato-live-dispatch-production-cae34026.up.railway.app/docs) · [Database constraints](tomato/schema.sql) · [Contract and local setup](README.md) · [Race tests](tests/test_api.py)

## From checkout to tracking

```mermaid
flowchart TD
    Actors["Customer, restaurant and rider"] -->|JWT and request| API["FastAPI routes"]
    Provider["Mock payment provider"] -->|Signed raw body| API
    API -->|State transitions| Orders["Order and payment logic"]
    Orders -->|READY and job in one commit| DB[("SQLite in WAL mode")]
    API -->|Location upsert| Geo["Latest positions and R*Tree"]
    DB -->|Due jobs| Worker["Dispatch thread"]
    Geo -->|Fresh candidates| Worker
    Worker -->|Reserve a slot and schedule expiry| DB
    API -->|Accept an offer| Claim["Conditional assignment"]
    Claim -->|Winner, rider and event| DB
    DB -->|Committed events| SSE["SSE with cursor replay"]
    SSE -->|Status, location and ETA| Customer["Owning customer"]
    DB -->|Authorized snapshot| Tools["Tracking and delay tools"]
```

The diagram separates responsibilities within one service. Positions, the spatial index and the event log share the same database. The worker can discover jobs from the due-time index even if it misses an in-memory wake signal. [API lifecycle](tomato/api.py) · [Transactions](tomato/store.py) · [Worker](tomato/dispatch.py)

## Data model

| Table or index | Relationship and invariant |
|---|---|
| `actors` | Customers place orders, restaurants prepare them and riders have a configured capacity. The evaluation endpoint never issues an admin token. |
| `positions`, `geo` | At most one latest point per rider. An integer key joins it to the spatial R*Tree. Triggers synchronize inserts, movement and deletion. |
| `orders` | One customer, one restaurant and an optional assigned rider. The unique customer and idempotency key pair identifies a retry. A changed payload under that key returns 409. |
| `payments` | Unique provider event ID and unique order ID. A successful receipt and the paid flag commit together. Amounts are stored in paise. |
| `jobs` | At most one pending job per order. Its due time represents the next match, retry or expiry check. |
| `offers` | Each attempt names one rider and one order. Partial unique indexes allow at most one OPEN and at most one ACCEPTED row per order. |
| `events` | A global sequence orders committed frames. The index on order ID and sequence supports scoped replay. The last 120 frames per order are retained. |

## Where races are decided

1. **Payment and readiness.** [Order logic](tomato/orders.py) checks the timestamp and the HMAC of the exact signed bytes. A matching receipt unlocks restaurant acceptance. Only an accepted order can enter READY. The API inserts its job in the same transaction. Cancellation before pickup follows the role rules in the [transition table](README.md#payment-and-state-machine), closes open offers and removes the job.
2. **Reservation.** The worker re-reads up to eight due jobs inside a write transaction. It counts active READY and PICKED_UP assignments plus unexpired open reservations. With capacity two, one active delivery and one pending offer consume both slots. The next job must find another rider or retry.
3. **Concurrent acceptance.** The writer acquires `BEGIN IMMEDIATE` before reading the clock and checking ownership, freshness, state and capacity. It accepts the open offer conditionally and assigns the rider only to an unassigned READY order. It removes the job and records the assignment before committing. A failed check rolls everything back. A duplicate claim for an already accepted offer gets 409. The `one_winner` index and `assignment_guard` trigger independently protect the stored result.
4. **At the 30-second boundary.** If the deadline has passed when the transaction obtains the lock, the old offer returns 410 even if the worker has yet to mark it expired. The worker prefers an untried eligible rider. When nobody qualifies it backs off from 250 ms to 2 s. A stale rider can lose a reservation earlier. After assignment, loss of GPS suppresses ETA while preserving custody of the order.

## Location, ETA and customer support

Each rider pings every five seconds. For 100 riders that is roughly 20 position writes per second before tracking events. An unchanged point refreshes the server timestamp without rewriting the spatial index. At 60 seconds of silence the rider is excluded. A bounding box narrows candidates, then Haversine distance filters and ranks them. Eight waiting jobs without valid offers double the search radius for the batch.

[Routing](tomato/routes.py) checks pickup-before-drop-off permutations for two active orders, minimizing distance and breaking ties by summed arrival times. ETA uses a fixed speed, a road-distance multiplier and stop times. It cannot observe real traffic. Each customer receives only their order's ETA.

[Tracking](tomato/tracking.py) saves the event with the business change. After commit, a signal wakes subscribers for the affected order. Readers resume from `Last-Event-ID` when history permits, otherwise they receive a snapshot. A two-second fallback checks for missed signals and stale GPS. Terminal states close the stream.

[Support](tomato/support.py) classifies intent locally with multinomial naive Bayes and explicit delay terms. It checks access to the requested order, calls `get_order_tracking` and adds `classify_delay` for delay questions. Both tools share a read snapshot. The reply copies status and ETA from that evidence. When the data cannot identify a cause, the answer says so. The operations view uses the same delay rules.

## Failure modes and trade-offs

| Decision | Benefit | Limit and next step |
|---|---|---|
| One API process, a worker thread and SQLite WAL | State, queue and event updates share a transaction. Readers can continue during a write. | One writer serializes changes. Measure lock wait, commit time and job age before moving matching to PostgreSQL/PostGIS with explicit row locks. |
| Persistent directory on one replica | The database and its WAL can remain together under `/app/data`. | A volume does not protect against deletion. Back up the database and test restores before handling real data. |
| In-process signals and rate limits | Low overhead and order-specific wakeups. | Signals and token buckets are process-local. Multiple replicas would need coordinated limits and a shared delivery mechanism for committed events. |
| Public evaluation fixtures and a shared mock payment key | Automated tests can issue actors and sign mock payments. | Use synthetic data only. Real payments require private provider credentials and restricted provisioning. |

## Checks to run locally

Use the [README setup](README.md#start-locally). The unit suite covers deadline races, concurrent claims, cancellation, rollback, payment replay and ownership. The restart check starts its own isolated service.

```sh
python -m unittest discover -v
python -m scripts.restart_check
```

With a local demo already running, use `python -m scripts.timeout_check` for real offer expiry and `python -m scripts.streams` for concurrent customer feeds. The [load and database audit instructions](docs/RESULTS.md) use a fresh local database for each run.
