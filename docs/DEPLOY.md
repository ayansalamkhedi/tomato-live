# Publish and verify

## 1 · Check the repository first

The service is a single Python process. Choose a host allowed by the organizer that runs a long-lived container with streaming HTTP. A static host or short-lived function cannot run this worker. A persistent local volume and an always-on process are the most reliable option.

Run from the repository root.

```sh
git status
git log --oneline
git remote -v
python -m unittest discover -v
```

Use the virtual environment's interpreter. Review the implementation, add changes you can explain and commit genuine work as it happens. Preserve original commit dates and authors. Do not upload the outer archive, the Git bundle, credentials or the SQLite database.

## 2 · Publish on GitHub

Create an **empty public** repository at [github.com/new](https://github.com/new) after the brief opens. Leave README, license and gitignore unchecked. Use the HTTPS URL GitHub shows you. Replace YOUR_USERNAME below.

```sh
git remote add origin https://github.com/YOUR_USERNAME/tomato-live.git
git push -u origin main
```

If `origin` already points to the local bundle, use `git remote set-url origin https://github.com/YOUR_USERNAME/tomato-live.git` first instead of adding a second remote. Sign in via Git's credential manager when prompted. Verify commit history in GitHub. Check the Actions tab for the packaged Docker test. Open the public repository in a signed-out window.

## 3 · Configure one service

| Variable | Evaluation value |
|---|---|
| JWT_SECRET | Private random string, at least 32 bytes. Use one stable value across restarts. |
| WEBHOOK_SECRET | `whsec_aiopen_r2_test` exactly. This public mock key cannot protect real payments. |
| EVAL_ENABLED | `true` to enable the required actor hook. Defaults to off. |
| DB_PATH | `/app/data/tomato.db` in the container. Use a persistent local volume for durability. |
| PORT | Assigned by the host or 8000 locally. |
| DISPATCH_RADIUS_KM | 5 by default. |

The normal process reads environment variables. It does not automatically load a .env file. Docker Compose reads the file and passes its values. Never commit private secrets.

### Option A · Render Blueprint for a disposable evaluation

Only use this if allowed by your brief and if you accept the storage and startup limits. Open the [Render Dashboard](https://dashboard.render.com/), choose **New → Blueprint**, connect the public repository, select main and review `render.yaml`. Verify the plan is free before creating resources. It defines one Docker web service, sets the evaluation key, generates a private JWT key and checks `/health`. No separate worker service is needed. If the name is unavailable, select a unique name. Copy the assigned HTTPS service URL once the build completes.

**Free Render has ephemeral storage.** The local SQLite database, actors and queue can disappear on spin-down, restart or redeploy. Free web services can sleep after 15 idle minutes and take about a minute to wake. A cold first request can fail a short grader timeout. Check [Render's free-service limits](https://render.com/docs/free) and [Blueprint reference](https://render.com/docs/blueprint-spec). A free web instance cannot attach a persistent disk. Use the next option when you have a permitted persistent host. Never rely on a last-minute cold start.

### Option B · One Docker host with persistent local storage

On an approved Docker host, copy `.env.example` to `.env`. Generate a private value locally and paste it after `JWT_SECRET=` in that file.

```sh
python -c "import secrets; print(secrets.token_hex(32))"
docker compose up -d --build
docker compose ps
docker compose logs --tail 50
```

The Compose file binds to loopback and mounts the named volume `tomato-data`. Keep the volume. Do not use `docker compose down -v`. Route a public HTTPS hostname through your host's reverse proxy to `127.0.0.1:8000`. Disable buffering for SSE and use a read timeout above the heartbeat interval. For a host running Caddy on the same machine, a minimal example is below. Replace the sample domain, point DNS at the host and permit the host's certificate validation.

```text
orders.example.org {
    reverse_proxy 127.0.0.1:8000 {
        flush_interval -1
    }
}
```

Use one replica. Do not share a WAL file between machines or point separate instances at separate databases. Keep the process and volume intact until review ends. For a manual service without Docker, install requirements and run `python -m tomato` with the same environment variables. The public service must never be started with `--demo` because that mode binds only to loopback.

## 4 · Check the deployed URL

Open the base URL in a private window. It should show **API online**. Select **Run live demo**. Verify a rider appears, the ETA changes and the event stream reaches DELIVERED. Open `/docs` and `/openapi.json`. In another terminal replace the example origin with the actual base URL without `/docs`.

```sh
python -m scripts.smoke --url https://YOUR-HOST
python -m scripts.timeout_check --url https://YOUR-HOST
python -m scripts.streams --url https://YOUR-HOST --count 10 --rounds 2
```

The first command signs a real mock webhook using the evaluation secret, checks replay rejection, observes an authenticated SSE stream and completes a delivery. The second waits for the first offer to expire. The third opens ten real SSE sessions and checks GPS and ETA delivery. Use a quiet deployment for this test. If the response is 401, check the raw body, secret and system clock. A missing actor hook means the flag is off. If SSE times out, verify HTTPS, proxy buffering, worker health and connection timeouts. If a previous simulation left eligible riders nearby, wait 60 seconds or choose a different test city.

After successful checks and a review of the host's usage limits, run the full simulation on your own service if appropriate.

```sh
python -m scripts.simulate --url https://YOUR-HOST --orders 300 --riders 100 --seconds 106 --trip 6 --race --timeout 120
```

Latency on a remote free instance may differ substantially. Run close to the host if network round trips dominate. Confirm the final public link and repository both work without your sign-in. Submit the base URL and the public GitHub URL. Keep the site available through 31 January 2027. The service is intentionally open for synthetic evaluation. After the evaluation period, disable the actor hook and rotate secrets before any other use.
