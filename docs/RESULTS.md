# Reproducible local observations

Measured on 23 December 2026 in a Linux development sandbox, Python 3.12.16, SQLite 3.55.0 and one Uvicorn process. Each workload used its own fresh DB. Each dispatch load client used loopback HTTP and at most 24 pooled connections. Streaming used an additional pool. Other independent local tests overlapped in time. This is a local test with synthetic trips. There is no hosted or official-grader result here.

| Metric | Default G2 | Paced race | Burst race |
|---|---:|---:|---:|
| Orders / riders | 200 / 100 | 300 / 100 | 300 / 100 |
| Order arrival window | 30 s | 106 s | 0 s |
| End-to-end test duration | 36.70 s | 112.64 s | 22.15 s |
| Delivered and verified by GET | 200 | 300 | 300 |
| Rejected concurrent duplicate claims | 0 attempted | 300 | 300 |
| Peak active orders per rider | 2 | 2 | 2 |
| Observed double assignments | 0 | 0 | 0 |
| Observed capacity violations | 0 | 0 | 0 |
| Rider location writes | 700 | 2,100 | 400 |
| Distinct riders who accepted | 25 | 13 | 100 |
| Server READY to offer, p95 | 2.83 ms | 2.90 ms | 8,051.77 ms |
| Client READY request to claim, p95 | 952.6 ms | 995.4 ms | 11,280.5 ms |

[Machine-readable output](measurements.json) includes polling latency. The test moves 100 riders around a shared restaurant area. In a paced run the nearest riders can serve many orders in succession. The burst saturates the 200 available slots. The remaining 100 orders must wait for a delivery or a released reservation. The measured time includes this wait. Synthetic trips last six seconds, so the result does not establish a real-world delivery throughput or a daily SLA.

**Two measurements answer different questions.** The server time subtracts the READY event timestamp from the winning offer creation timestamp. The client starts timing just before the READY request and stops after claim responses. That includes connection contention, polling and simulated rider behavior. A second audit reads event sequence numbers in commit order, reconstructs every rider load, checks each assignment against its winning offer and checks every delivery. It expects a fresh short-lived test DB with all relevant event frames retained.

## Repeat

Use the virtual environment described in the [README](../README.md). For a clean paced run, start the service with an unused filename. On PowerShell, use `$env:DB_PATH="data/paced.db"` followed by `python -m tomato --demo`. On Linux or macOS, use the following command.

```sh
DB_PATH=data/paced.db python -m tomato --demo
```

In a second terminal, run these two commands.

```sh
python -m scripts.simulate --orders 300 --riders 100 --seconds 106 --trip 6 --timeout 120 --race
python -m scripts.audit data/paced.db --expected 300
```

For the burst, use a fresh `burst.db` and change `--seconds 106` to `--seconds 0`. For G2, use another DB and `python -m scripts.simulate` with `--expected 200` on the audit. The simulator fails if a claim race has other than one winner, a rider exceeds capacity, the final order differs from the assignment, or the run times out.

## 100 simultaneous customer streams

Run `python -m scripts.streams` on a fresh service. Each customer opens a separate HTTP stream before READY. Riders start at 100 distinct pickups. Three waves of GPS pings arrive five seconds apart. The client checks the exact sequence of eight frames for every order, including assignment, all three coordinates, decreasing ETA and a private terminal state.

| Client measurement | Fixed 350 ms polling | Post-commit signals |
|---|---:|---:|
| Complete streams | 100 / 100 | 100 / 100 |
| Verified frames | 800 / 800 | 800 / 800 |
| GPS frames | 300 / 300 | 300 / 300 |
| Ping to event, median | 417.1 ms | 193.5 ms |
| Ping to event, p95 | 535.3 ms | 349.9 ms |
| Ping to event, worst | 701.9 ms | 378.5 ms |

Timing starts immediately before the client requests a connection for a ping and ends when the stream consumer reads the frame. This includes waiting for an HTTP connection, excludes UI drawing and uses the same monotonic clock. These are separate local runs. They illustrate a difference in this environment, with no guarantee for a hosted system. The initial version of the stream test is committed as a32edfb. The change to notifications is ec100b8.

## Three hard restarts

Run `python -m scripts.restart_check`. A local child server is forcibly stopped after READY, after an offer and after assignment. The probe passed all three recovery checks. The repeated order request recovered the same ID, the second webhook got 409, the open offer could still be accepted, and its next claim got 409. The original rider delivered. This test retains one database file and signing configuration across processes. It does not test power loss, volume deletion or host migration.

## Additional checks

- 25 automated tests pass, covering ownership, malformed input, forged and replayed signatures, atomic rollback, worker races, late claims, route ordering and SSE replay.
- The live loopback preflight observed snapshot, payment, ACCEPTED, READY, assignment, PICKED_UP, location and DELIVERED. The ETA dropped as the test rider moved.
- A wall-clock test observed a second offer after 30.11 seconds. The old rider received HTTP 410 and the next rider delivered. The fake-clock tests exercise the exact boundary without scheduler jitter.
- The Docker build, Windows launcher, browser appearance and public host require separate verification. The included GitHub workflow builds and probes the container after a push.
