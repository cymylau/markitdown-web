# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A self-hosted web page and API that converts uploaded documents to Markdown with Microsoft MarkItDown,
for home/hobbyist local-AI use. It runs as a hardened, offline Docker Compose stack. `README.md` holds
the full detail, including a **Threat model** section: update it whenever a change affects security,
privacy, limits or what the app can reach.

## Commands

```bash
docker compose up -d                    # deploy/update to the latest published image (ghcr.io)
docker build --pull --no-cache -t markitdown-web .   # local build, only for testing before a push
docker compose logs -f markitdown-web   # app logs (file type, size, timing, peak memory; never names)
docker compose config --quiet           # validate docker-compose.yml (CI runs this)
```

The stack listens on `BIND_ADDR` only (default `127.0.0.1`; the real LAN address is set in the
git-ignored `.env`, see `.env.example`). Once that's a LAN address, `http://localhost:8000` does
**not** work on the host; use the LAN address. The proxy also rejects unknown `Host` names (421).
Never commit `.env`, real addresses or host names: this is a public repository.

Deployments run only the **published** image (`ghcr.io/cymylau/markitdown-web:latest`), never a local
build: changes reach the server by pushing to `main`, waiting for CI, then `docker compose up -d`.

**Smoke test** (the only test suite; CI runs exactly this). It runs *inside* a container, which has no
curl and no network. To check the published image, substitute `ghcr.io/cymylau/markitdown-web:latest`
for `markitdown-web` below:

```bash
docker run -d --rm --name mdw-smoke --network none --read-only \
  --tmpfs /tmp:size=512m,mode=1777 -e HOME=/tmp -m 2g --memory-swap 2g \
  --cap-drop ALL --security-opt no-new-privileges:true \
  -v "$PWD/tests:/tests:ro" markitdown-web
docker exec mdw-smoke python /tests/smoke_test.py   # stops at the first failing check
docker stop mdw-smoke                               # --rm removes it
```

Run only one check by temporarily editing `tests/smoke_test.py`; checks are sequential `check(...)` calls.

**Browser testing:** the host has no browser or Node. Use throwaway containers and remove them afterwards:
Playwright via `mcr.microsoft.com/playwright/python:v1.49.1-noble` (run `pip install playwright==1.49.1`
inside it first; it ships browsers but not the package) with `--network host`, and JS syntax checks
via `node:22-alpine node --check`.

**Regenerating locks** (edit the source file, never the lock):

```bash
# Python: edit requirements.in, then (in the same pinned Python image as the Dockerfile's FROM)
pip-compile --allow-unsafe --generate-hashes --output-file=requirements.txt --strip-extras requirements.in
# Browser libraries: edit web/package.json, then in the pinned node image
npm install --package-lock-only --ignore-scripts
```

## Architecture

Request path: **browser → Caddy proxy → FastAPI app → per-conversion worker process**.

- **Two containers** (`docker-compose.yml`). `proxy` (Caddy, `Caddyfile`) is the only container on the
  LAN network: host allowlist (`ALLOWED_HOSTS`), 52 MB body limit, forwards to `markitdown-web`.
  `markitdown-web` sits on an `internal: true` network with **no route to the internet or LAN**; it is
  read-only with a RAM-only `/tmp`, all capabilities dropped, a 2 GB memory cap (no swap), 2 CPUs and
  256 pids. The telemetry host is also mapped to `0.0.0.0` as a backstop.
- **`app.py`** (FastAPI): an HTTP middleware (`guard`) runs before any body is read. It rejects
  cross-site uploads (an `Origin` that doesn't match `Host`, including `null`), caps in-flight uploads
  (`MAX_IN_FLIGHT`, 503 beyond it) and sets `Cache-Control: no-store` on everything.
  `/api/convert` queues on an `asyncio.Lock` (**one conversion at a time**), samples cgroup memory
  (`/sys/fs/cgroup/memory.current`) for the page's memory meter (`/api/status?ticket=`), and maps
  failures to 422 (converter error), 504 (`CONVERT_TIMEOUT`) and 507 (worker killed at the memory cap).
- **Workers** come from a multiprocessing **forkserver** preloaded via `preload.py`, which imports
  `worker.py` and loads MarkItDown once, so workers start warm. The web server itself never imports
  MarkItDown: keep `worker.py`'s module level cheap, since `app.py` imports it to name the target. The
  upload is sent to the worker **over a pipe** (never written to `/tmp` by name) and converted with
  `convert_stream`. The worker sets `oom_score_adj=1000`, so the OOM killer takes it rather than the
  server. Server and forkserver are made non-dumpable (`prctl`) so same-UID processes can't read their
  `/proc/<pid>/fd`.
- **`_sweep()`** runs after every conversion, still holding the lock. It kills and reaps every process
  except the server, the forkserver and resource-tracker helpers (`_helper_pids`) and processes with
  PPID 0 (started from outside the container, e.g. Docker health checks), then deletes anything in
  `/tmp` not present at startup. This contains a parser exploit to its own conversion. Don't add
  long-lived child processes or startup files in `/tmp` without updating it.
- **`index.html`** is the entire front end: one file, no build step, loads nothing from the internet.
  The server substitutes `__MAX_UPLOAD_MB__`, `__PROJECT_URL__` (https-only, HTML-escaped) and
  `__APP_VERSION__` at startup; the smoke test asserts none are left. The Markdown **preview** renders
  with marked → DOMPurify into a **sandboxed iframe** (`srcdoc`, no `allow-scripts`) whose own CSP
  blocks all loads, so remote images become text labels. Keep all three layers if you touch it.
  `/static/` serves only `marked.umd.js` and `purify.min.js`, copied from the Dockerfile's Node build
  stage. Node is not in the final image.
- **Dockerfile:** Node stage (`npm ci --ignore-scripts` from `web/package-lock.json`), then
  `python:*-slim` with a pinned `libimage-exiftool-perl` and `pip install --require-hashes --no-deps`.

## Constraints to keep

- **Offline by design.** Don't add URL fetching, cloud converters or any outbound calls. The
  MarkItDown extras are listed explicitly in `requirements.in`, deliberately not `[all]` (which pulls in
  Azure, YouTube and Google speech). Output is **Markdown only** (Pandoc was removed).
- **Everything is pinned:** images by tag + digest, Python and npm via hashed locks, GitHub Actions by
  commit SHA with a version comment. Renovate (`renovate.json`, validated with
  `renovate-config-validator --strict`) maintains them; the exiftool pin uses a `# renovate:` comment and
  a custom regex manager. Python is held at 3.12 because `requirements.txt` is compiled for it.
- **Memory:** file size is a poor guide to memory use (a 6 MB `.xlsx` peaks about 1.6 GB). The 50 MB
  upload limit (`MAX_UPLOAD_MB`, and Caddy's `max_size`) bounds upload size only; the cap, queue and
  timeout protect the host. Measured figures are in the README.
- **Logs** must never contain filenames, URLs or document content.
- **CI** (`.github/workflows/build.yml`): pull requests build and smoke-test without publishing; pushes
  to `main` also publish `ghcr.io/<owner>/markitdown-web`.
