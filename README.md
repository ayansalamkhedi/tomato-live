# Tomato Live

A dispatch and tracking backend for one city. A paid order goes through restaurant acceptance and preparation. A background worker reserves a slot on the nearest eligible rider. The customer follows assignment, movement and ETA over an authenticated event stream.

[Live demo](https://tomato-live-dispatch-production-cae34026.up.railway.app/) · [Swagger UI](https://tomato-live-dispatch-production-cae34026.up.railway.app/docs) · [Health](https://tomato-live-dispatch-production-cae34026.up.railway.app/health) · [Architecture](ARCHITECTURE.md) · [Deployment](docs/DEPLOY.md) · [Local measurements](docs/RESULTS.md)

## Try the evaluation sandbox

Open **Live demo** and click **Run live demo** to follow one synthetic order through payment, dispatch, rider movement and delivery. Use the support buttons to inspect the tool calls. For local use, open [localhost](http://127.0.0.1:8000/) or [local Swagger](http://127.0.0.1:8000/docs) after starting the app.

**Test logins** use temporary bearer tokens. In Swagger, run `POST /api/eval/actors` with the [fixture body](#minimal-fixtures-and-order). Copy a returned customer, restaurant or rider token into **Authorize**. Switch to the appropriate actor before each action. Admin tokens are operator-only. See [.env.example](.env.example) for configuration. Keep the JWT signing secret private. Use test data only.

### Feature status

| Area | Implemented behavior | How to check |
|---|---|---|
| M1–M2 | JWT roles, ownership, validation, scoped retries, legal transitions and cancellation | [API tests](tests/test_api.py) and [contract](#api-quick-reference) |
| M3–M4 | R*Tree proximity, 60 s freshness, background dispatch, capacity reservations and 30 s offers | [Worker and claim logic](tomato/dispatch.py) and [expiry probe](scripts/timeout_check.py) |
| M5–M6 | Authenticated SSE, ETA and signed, replay-checked mock payments | [Stream test](scripts/streams.py) and [HTTP smoke test](scripts/smoke.py) |
| M7 | Local intent classifier and read-only tracking and delay tools | [Support logic](tomato/support.py) and the demo questions |
| G1–G2 | Concurrent claims and a default workload of 200 orders with 100 moving riders | [Integration tests](tests/test_api.py) and [simulator](scripts/simulate.py) |
| Extras | Two-order routing, backlog-based radius expansion and rate limits on fixtures and support | [Implementation notes](#streaming-eta-and-bonus-features) |

### Public deployment test

On 26 December 2026 at 00:10 IST, a separate Windows HTTP client verified **300 of 300 synthetic deliveries in 104.765 seconds** against the Railway deployment. The 120-second deadline included setup, payment, dispatch, six-second simulated trips and a final authenticated GET for every order. Orders started by the 90-second mark.

| Observation | Result |
|---|---|
| Moving riders / riders who accepted work | 100 / 26. Pickups were clustered and nearby riders could take successive jobs. |
| Concurrent accepts | Two requests per offer. There were 300 successful claims and 300 expected HTTP 409 rejections. |
| Assignment checks | 300 unique assignments, zero observed double assignments and a peak of two active orders per rider against capacity two. |
| GPS | 2,006 acknowledged pings, with no late cycles reported by the client. |
| READY to accepted claim | 6.277 s at p95 using server timestamps. The client polled each rider for offers every 6.5 s. |

This was a client-side check of the public API using synthetic trips. It did not inspect the hosted database, measure SSE fan-out or establish a daily throughput guarantee. The [local workloads](docs/RESULTS.md) use the repository simulator and include separate database audits.

## Start locally

Use Python 3.12 with SQLite R*Tree support. On Windows, double-click **start-windows.cmd** or run the commands below in PowerShell. No external queue, API key or GPU is required.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m tomato --demo
```

On macOS or Linux, run the following commands.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m tomato --demo
```

The demo binds to 127.0.0.1 and uses an ephemeral JWT key unless a key was set in the environment. Click **Run live demo**. It creates test actors, signs a mock payment, waits for a real offer, sends accelerated GPS pings and renders the server's SSE frames. The schematic is illustrative. Select a support question and expand its tool results. The UI needs localhost or HTTPS for Web Crypto.

For a black-box check, keep the server running and open a second terminal in this folder. In the commands below, use the virtual environment's Python. On Windows, replace `python` with `.\.venv\Scripts\python.exe`.

```sh
python -m unittest discover -v
python -m scripts.smoke
python -m scripts.restart_check
python -m scripts.streams
python -m scripts.timeout_check
python -m scripts.simulate
```

The simulator defaults to **200 orders and 100 moving riders** with a 30-second arrival window and six-second synthetic trips. The timeout check takes about 30 seconds. Use a fresh DB or a different city for repeated load runs. Old riders remain eligible for 60 seconds. The HTTP smoke test, streaming test, timeout probe and simulator support `--url https://YOUR-HOST`. Run traffic only on a deployment you control.

### Check durability and streaming

- **Recovery** — scripts/restart_check.py boots its own isolated loopback service with temporary storage. It stops the child process after READY, after an offer and again after acceptance, then checks that a single order is delivered across those restarts. The script never stops a user-managed process. This checks process failures on a retained disk.
- **Fan-out** — scripts/streams.py opens 100 simultaneous SSE connections, waits for all snapshots and checks order ownership, increasing event IDs, the correct rider, movement, falling ETA and privacy after delivery. Three synchronized waves of 100 GPS pings are sent five seconds apart. A smaller trial can use the options --count 12 --rounds 2 --interval 1.

## How requests move

```mermaid
flowchart TD
  C["Customer"] -->|JWT and key| A["Order API"]
  M["Mock provider"] -->|signed bytes| A
  K["Restaurant"] -->|ACCEPTED then READY| A
  A -->|one transaction| S[("Orders, jobs, events")]
  S -->|due jobs| W["Dispatch thread"]
  R["Rider"] -->|GPS| G[("Latest position and R*Tree")]
  G -->|nearby candidates| W
  W -->|reserve with expiry| F[("Offers")]
  R -->|list and claim| F
  F -->|conditional assignment| S
  R -->|pickup and delivery| A
  S -->|ordered events| E["SSE gateway"]
  E --> C
  S --> T["Tracking and delay tools"]
  T --> C
```

One service runs the FastAPI routes and a separate dispatch thread. The database is the durable work queue. An in-memory wake signal only reduces the polling delay. A restart with the same file recovers due jobs. The [schema](tomato/schema.sql) documents constraints and indexes.

| Concern | Where to inspect | Guarantee or decision |
|---|---|---|
| Roles and validation | [auth](tomato/auth.py), [models](tomato/models.py) | Signed, expiring JWTs, role checks and resource ownership. |
| Orders and payments | [orders](tomato/orders.py) | Integer minor units, scoped idempotency keys, immutable payment receipt per order. |
| Dispatch | [dispatch](tomato/dispatch.py) | Worker-only matching, active reservations, timeout rotation, bounded batches. |
| Location and tracking | [tracking](tomato/tracking.py), [routes](tomato/routes.py) | Last known point, authenticated replayable SSE, route-based ETA. |
| Support | [support](tomato/support.py) | Local trained intent classifier, read-only tools, auditable answers. |
| Verification | [tests](tests/test_api.py), [scripts](scripts) | Race tests, live HTTP checks, workload generator and separate event audit. |

## API quick reference

Use `Authorization: Bearer <token>` except for the public health/docs, evaluation setup and signed webhook. In Swagger, paste just the token into **Authorize**. Obtain the machine-readable contract at `/openapi.json`. All timestamps are Unix seconds. Coordinates are decimal degrees.

| Method and path | Caller | Input or output |
|---|---|---|
| POST `/api/eval/actors` | Public when enabled | Returns riders, restaurants and customers with IDs and tokens. |
| POST `/api/orders` | Customer | Required `Idempotency-Key`. 201 on creation or 200 with the same order on retry. |
| POST `/api/payments/webhook` | Mock provider | Required `X-Signature` on exact request bytes. |
| POST `/api/orders/{id}/status` | Owner or admin as below | `{"status":"READY"}` |
| POST `/api/riders/{id}/location` | Same rider | `{"lat":22.72,"lng":75.86}` every five seconds. |
| GET `/api/riders/{id}/offers` | Same rider | `{"offers":[{"offer_id":"…","order_id":"…","expires_at":0,"distance_km":0,"radius_km":5}]}` |
| POST `/api/riders/{id}/offers/{offerId}/accept` | Offered rider | No body required. Returns the assigned order in READY. |
| GET `/api/riders/{id}/route` | Same rider | Ordered pickup and delivery stops for up to two jobs. |
| GET `/api/orders/{id}` | Customer, restaurant, assigned rider or admin | Includes `id`, `status`, `total`, `paid`, `rider_id`, `rider_location` and ETA. |
| GET `/api/orders/{id}/track` | Owning customer or admin | `text/event-stream`. Optional `Last-Event-ID`. |
| POST `/api/support/ask` | Owning customer or admin | `{"order_id":"…","question":"Why is it late?"}` |
| GET `/api/admin/delays?limit=100` | Admin | Reasons and counts for the oldest active stages, limit 1–500. |

### Minimal fixtures and order

```json
{"riders":2,"restaurants":1,"customers":1,"near":{"lat":22.72,"lng":75.86},"rider_capacity":2}
```

The response has exactly three arrays. Rider entries contain `id`, `token` and `capacity`. Other entries contain `id` and `token`. Restaurants and customers start at `near`. Send a rider's first location ping to make them eligible. Tokens last 24 hours. The fixture endpoint never mints admins.

```json
{
  "restaurant_id":"<restaurant id>",
  "items":[{"name":"Poha","quantity":2,"price":45},{"name":"Tea","price":15}],
  "delivery_location":{"lat":22.734,"lng":75.871}
}
```

Amounts are INR with up to two decimals. This order totals 105. The mock contract has no catalogue. A customer can instead supply `total`. If all items have prices, an explicit total must equal their sum. The default pickup is the restaurant's fixture position. An optional `pickup_location` overrides it for simulation. The default drop is the customer's fixture position. The authenticated customer owns the order. A supplied `customer_id` must match. Reusing the same key with a different normalized body returns 409. A successful retry returns the current representation of that same order.

### Payment and state machine

The provider sends this JSON with the actual order and event IDs.

```json
{"id":"evt_01","type":"payment.succeeded","data":{"order_id":"<order id>","amount":105}}
```

Sign `ASCII(t) + b"." + raw_body` with HMAC-SHA256. The header is `X-Signature: t=<seconds>,v1=<lowercase hex>`. Do not reserialize the JSON after signing. [scripts/client.py](scripts/client.py) has a runnable signer. Timestamp skew over 300 seconds and bad signatures return 401. A reused event, second payment, cancelled order or mismatched amount returns 409. Receipt insertion, paid flag and event commit together. The paid flag enables restaurant acceptance.

| Current | Allowed next state | Caller |
|---|---|---|
| PLACED and paid | ACCEPTED | Owning restaurant or admin |
| ACCEPTED | READY | Owning restaurant or admin |
| READY and assigned | PICKED_UP | Assigned rider or admin |
| PICKED_UP | DELIVERED | Assigned rider or admin |
| PLACED or ACCEPTED | CANCELLED | Customer, owning restaurant or admin |
| READY | CANCELLED | Owning restaurant or admin |

CANCELLED and DELIVERED are terminal. Cancellation closes open offers, removes work and frees capacity. A paid cancellation retains the receipt. Refunds are outside this mock contract. Failures follow one envelope, e.g. `{"error":{"code":"PAYMENT_REQUIRED","message":"Payment must succeed first","details":[]}}`. Validation returns 422, ownership failures 403, invalid transitions 409 and expired offers 410.

### Dispatch correctness

1. READY and a due queue record commit together. The HTTP thread never calls matching code.
2. The worker re-reads up to eight due jobs in a `BEGIN IMMEDIATE` transaction. It first filters by R*Tree bounding box and server freshness, then computes exact Haversine distances. Riders at or beyond 60 seconds of silence are excluded. The default radius is 5 km.
3. A rider's occupied slots equal active READY and PICKED_UP assignments plus unexpired OPEN offers. Offers reserve slots for 30 seconds. With no candidate, retries back off from 250 ms to 2 seconds.
4. At the deadline the old offer is ineligible even if the worker has not yet run. The worker prefers an untried rider, then rotates expired candidates after a cooldown. A rider going offline can shorten a reservation.
5. Acceptance takes the write lock before checking time, owner, freshness, state and capacity. It conditionally updates the offer and still-unassigned READY order, removes the job and records the event. A failed check rolls back the entire transaction. Unique partial indexes enforce one open and one winning offer per order. A trigger independently rejects excess assignments.
6. After assignment, a silent rider retains the order. Tracking reports offline and withholds ETA. Automatic reassignment after pickup could create a second courier for the same food and is deliberately excluded.

### Streaming, ETA and bonus features

```sh
curl -N -H "Authorization: Bearer $CUSTOMER_JWT" "$BASE/api/orders/$ORDER_ID/track"
```

Use an authenticated streaming fetch in browsers. The initial `snapshot` and subsequent `payment`, `status`, `assigned`, `location`, `eta` and `offline` frames carry order state, event type and timestamp. The stream closes after a terminal state. Heartbeats keep idle streams open. Reconnect with the previous event ID to replay missed frames. A stale cursor gets a new snapshot. The last 120 committed frames per order are retained. Offline is a derived notification. No later GPS pings are sent for a closed order.

ETA is a duration. `eta` and `eta_seconds` are seconds, `eta_minutes` rounds up. The model uses 20 km/h, a 1.25 road multiplier, preparation and handover allowances. It returns null when unpaid, cancelled or assigned to a stale rider. Delivery returns zero. There is no traffic feed.

- **Batching.** For two active orders, the route planner checks up to 24 stop sequences, enforcing pickup precedence. It minimizes distance, then total arrival time. Each customer sees their own ETA. Larger configured capacities retain dispatch safety but use individual ETA estimates and do not expose a multi-stop route.
- **Surge.** Eight or more queued orders without live offers double the search radius for that batch. Nearest-first ranking still applies. This policy uses city-wide backlog.
- **Rate limiting.** Token buckets allow a 60-request burst and replenish at 60 per minute on actor provisioning per client IP and support per identity. A 429 includes `Retry-After`. The limiter is process-local.

### Support and operations

An offline multinomial naive Bayes classifier learns track, delay and other intents from labeled examples. It selects a read-only tool sequence. Explicit delay terms also activate the delay tool for mixed questions. English, Hinglish and a small set of Hindi phrases are supported. Replies are in English. The tracking and delay tools share an authorized database snapshot. The response includes tool names, arguments and results. A template copies the status and ETA from those results. It cannot write orders or claim a traffic incident. Unknown causes stay unknown. The vocabulary is deliberately small and may misclassify unfamiliar wording.

Delay codes describe observed stages. Thresholds flag prolonged restaurant acceptance (3 min), preparation (15 min), matching (1 min), pickup (10 min) and transit (30 min). These are operational heuristics, not delivery promises. To inspect the admin view, run `python -m tomato --admin-token` in the service environment with the same JWT and webhook secrets. Keep admin credentials private.

## Operating limits

This build is designed for one machine and one SQLite file on a local volume. WAL allows readers during a write. A single writer serializes the short transactions. A location ping upserts one position and adjusts its R*Tree entry only when coordinates change. It appends tracking frames for the rider's active orders. After a commit, the gateway wakes just the subscribers of changed orders. It reads from the indexed event log so coalesced notifications do not drop events. A two-second fallback detects offline riders and missed signals. Larger subscriber counts and sustained writes require separate load testing.

At higher scale, partition by city, use PostgreSQL with PostGIS, lock candidate and order rows in a consistent order, and fan out committed outbox events through a broker. Archive terminal history and add retention policies before handling real data. The public test key, test actors, simulated prices and open provisioning are for evaluation only. See [deployment and storage](docs/DEPLOY.md) before publishing.

## AI usage log

ChatGPT and Codex assisted extensively with design, code generation, tests, debugging and documentation. Railway's assistant helped inspect deployment settings and logs. The running support endpoint uses a local classifier and read-only tools and requires no hosted model.

| Work | AI contribution | Check and decision |
|---|---|---|
| Orders and dispatch | Drafted the state machine, transactional queue, spatial search and placement constraints. | Parallel claim, deadline, cancellation and rollback tests exercise failure cases. Database constraints add a second check on assignments. |
| Tracking and support | Helped implement event replay, ETA calculations, intent classification and response templates. | Stream tests check event order and isolation. Support tests compare replies with order data and cover unknown causes. |
| CI and storage | Diagnosed a container startup reset and identified the need for a persistent SQLite directory. | The next CI run passed after bounding health-check retries. A hosted write succeeded after mounting the volume. Restart recovery was tested locally. |
| Load testing | Compared client timings with Railway logs and revised the separate test client to stagger GPS, reduce redundant polling and time admission waits. | The first timed run verified 240 orders. The revised client verified all 300 under the same deadline. The workload scheduling changed, so this comparison cannot establish a server speedup. |
| Documentation | Helped prepare the architecture diagram, feature map and result summary. | The source links above identify the implementation, checks and limits behind each claim. |
