import asyncio
import html
import contextlib
import logging
import multiprocessing as mp
import os
import re
import shutil
import signal
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

import worker

APP_VERSION = "1.5.0"
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "50"))
# Conversions allowed in flight at once: one running plus this many minus one waiting.
# Beyond it, uploads are turned away before their bodies are read.
MAX_IN_FLIGHT = int(os.environ.get("MAX_IN_FLIGHT", "4"))
CONVERT_TIMEOUT = int(os.environ.get("CONVERT_TIMEOUT", "300"))  # seconds per conversion
CGROUP = Path("/sys/fs/cgroup")
log = logging.getLogger("uvicorn.error")

# Workers are forked from a server process that has already imported MarkItDown,
# so each conversion starts warm and gets a clean process of its own.
CTX = mp.get_context("forkserver")
CTX.set_forkserver_preload(["preload"])

# One conversion at a time: any single file can use most of the memory cap.
# asyncio.Lock wakes waiters in arrival order, so this is a fair queue.
_turn = asyncio.Lock()
# Live state per ticket, for the page's memory meter. Entries exist only while a
# request is in flight, and hold nothing but a state word and memory figures.
_jobs: dict[str, dict] = {}
TICKET_RE = re.compile(r"[A-Za-z0-9]{16,64}")


class _Killed(Exception):
    """The worker died without answering: the memory cap's out-of-memory killer."""


def _read_int(name: str) -> int | None:
    try:
        return int((CGROUP / name).read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def memory_used() -> int:
    return _read_int("memory.current") or 0


def memory_limit() -> int:
    """The container's memory cap in bytes; the machine's RAM if there is no cap."""
    cap = _read_int("memory.max")  # "max" (no cap) fails int() and gives None
    if cap:
        return cap
    with contextlib.suppress(OSError, ValueError):
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    return 0


def _safe_stem(name: str) -> str:
    return re.sub(r"[^\w.\- ]+", "_", Path(name).stem).strip()[:120] or "output"


def _ahead_of(job: dict) -> int:
    """Conversions that will run before this queued one."""
    return sum(1 for j in _jobs.values() if j is not job and (j["state"] == "running" or j["seq"] < job["seq"]))


def _gb(n: int) -> str:
    return f"{n / 1024**3:.2f} GB"


def _run_worker(data: bytes, filename: str) -> str:
    """Convert in a fresh worker process. Blocking: call from a thread.
    The file goes to the worker over a pipe, never to disk under a name."""
    data_recv, data_send = CTX.Pipe(duplex=False)
    recv, send = CTX.Pipe(duplex=False)
    proc = CTX.Process(target=worker.convert, args=(data_recv, send, filename), daemon=True)
    proc.start()
    send.close()  # the worker holds the only sending end, so its death closes the pipe
    data_recv.close()
    try:
        try:
            data_send.send_bytes(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            raise EOFError from None
        finally:
            data_send.close()
        if not recv.poll(CONVERT_TIMEOUT):
            proc.kill()
            raise TimeoutError
        status, err = recv.recv()
        if status != "ok":
            raise RuntimeError(err)
        return recv.recv_bytes().decode("utf-8")
    except EOFError:
        raise _Killed from None
    finally:
        recv.close()
        proc.join(5)
        if proc.is_alive():
            proc.kill()
            proc.join()


def _helper_pids() -> set[int]:
    """The server's own long-lived helpers: the fork server and the resource tracker."""
    pids = set()
    for mod, obj, attr in (("forkserver", "_forkserver", "_forkserver_pid"),
                           ("resource_tracker", "_resource_tracker", "_pid")):
        with contextlib.suppress(Exception):
            pid = getattr(getattr(getattr(mp, mod), obj), attr)
            if pid:
                pids.add(pid)
    return pids


def _sweep() -> None:
    """Run after every conversion, while nothing else is converting. If a hostile file
    got code running in its worker, anything it left behind is removed before the next
    user's file arrives: every process except the server, its helpers and processes
    started from outside the container (parent pid 0, e.g. Docker health checks) is
    killed, and anything new in /tmp is deleted."""
    me = os.getpid()
    keep = {me, *_helper_pids()}
    killed, reap = 0, []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) in keep:
            continue
        with contextlib.suppress(OSError, ValueError, StopIteration):
            fields = dict(l.split(":", 1) for l in (entry / "status").read_text().splitlines() if ":" in l)
            ppid, state = int(fields["PPid"]), fields["State"].split()[0]
            if ppid == 0:
                continue  # started from outside the container
            pid = int(entry.name)
            if state != "Z":
                os.kill(pid, signal.SIGKILL)
                killed += 1
            if ppid == me:
                reap.append(pid)  # orphans are re-parented to us (PID 1): clear their table entries
    for pid in reap:
        for _ in range(40):
            try:
                if os.waitpid(pid, os.WNOHANG)[0]:
                    break
            except ChildProcessError:
                break
            time.sleep(0.05)
    removed = 0
    for entry in Path(tempfile.gettempdir()).iterdir():
        if entry.name in _tmp_baseline:
            continue
        with contextlib.suppress(OSError):
            shutil.rmtree(entry) if entry.is_dir() and not entry.is_symlink() else entry.unlink()
            removed += 1
    if killed or removed:
        log.warning("Sweep removed %d leftover process(es) and %d file(s) after a conversion", killed, removed)


_tmp_baseline: set[str] = set()


async def _sample_memory(job: dict) -> None:
    while True:
        job["current"] = used = memory_used()
        job["peak"] = max(job["peak"], used)
        await asyncio.sleep(0.1)


@contextlib.asynccontextmanager
async def lifespan(_app):
    """Start the fork server (it loads MarkItDown) before the first upload arrives."""
    def start() -> None:
        p = CTX.Process(target=worker.warm_up)
        p.start()
        p.join()
    await run_in_threadpool(start)
    worker.make_undumpable()  # hide the server's open files (queued uploads) from other processes
    _tmp_baseline.update(e.name for e in Path(tempfile.gettempdir()).iterdir())  # fork server's socket dir etc.
    log.info("Worker pool ready; memory cap %s, time limit %ds", _gb(memory_limit()), CONVERT_TIMEOUT)
    yield


app = FastAPI(
    lifespan=lifespan,
    title="MarkItDown Web",
    version=APP_VERSION,
    description=(
        "Convert uploaded documents to Markdown with Microsoft MarkItDown. Everything runs "
        "locally: nothing is fetched from, or sent to, the internet. Conversions run one at "
        "a time, each in its own process under the server's memory cap."
    ),
)
# The page shows and checks the same upload limit the server enforces
# Project page for the About panel; only an https:// URL is accepted, and it's HTML-escaped
PROJECT_URL = os.environ.get("PROJECT_URL", "").strip()
PROJECT_URL = html.escape(PROJECT_URL, quote=True) if re.fullmatch(r"https://[^\s\"'<>]+", PROJECT_URL) else ""
INDEX_HTML = ((Path(__file__).parent / "index.html").read_text(encoding="utf-8")
              .replace("__MAX_UPLOAD_MB__", str(MAX_UPLOAD_MB))
              .replace("__PROJECT_URL__", PROJECT_URL)
              .replace("__APP_VERSION__", APP_VERSION))
# Browser libraries for the preview (marked, DOMPurify), copied in at image build time
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static", check_dir=False), name="static")


_in_flight = 0


@app.middleware("http")
async def guard(request, call_next):
    """Checks that run before a request body is read, then no-store on every response."""
    global _in_flight
    is_upload = request.method == "POST" and request.url.path == "/api/convert"
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        # Cross-site check: a browser always sends Origin on a cross-site POST. Without
        # this, any web page you visit could make your browser submit files here.
        # Scripts and curl send no Origin and are unaffected.
        origin = request.headers.get("origin")
        if origin is not None and urlsplit(origin).netloc != request.headers.get("host", ""):
            return _json(403, "Cross-site requests are not allowed")
    if is_upload and _in_flight >= MAX_IN_FLIGHT:
        return _json(503, "The converter is busy with other files. Try again in a minute.")
    if is_upload:
        _in_flight += 1
    try:
        response = await call_next(request)
    finally:
        if is_upload:
            _in_flight -= 1
    response.headers["Cache-Control"] = "no-store"
    return response


def _json(status: int, detail: str) -> Response:
    return JSONResponse({"detail": detail}, status_code=status, headers={"Cache-Control": "no-store"})


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index() -> str:
    return INDEX_HTML


@app.get("/healthz", response_class=PlainTextResponse, include_in_schema=False)
def healthz() -> str:
    return "ok"


@app.get("/api/status", summary="Memory use for a conversion in progress")
def status(ticket: str = Query(..., description="The `ticket` sent with the conversion")) -> dict:
    """Polled by the page's memory meter. `state` is `queued`, `running` or `unknown`
    (not started yet, or already finished). Memory figures are in bytes."""
    job = _jobs.get(ticket)
    limit = memory_limit()
    if job is None:
        return {"state": "unknown", "limit": limit}
    if job["state"] == "queued":
        return {"state": "queued", "ahead": _ahead_of(job), "limit": limit}
    return {"state": "running", "used": job["current"], "peak": job["peak"], "limit": limit}


@app.post(
    "/api/convert",
    summary="Convert an uploaded file to Markdown",
    response_class=Response,
    responses={
        200: {"description": "The Markdown. `Content-Disposition` carries a `.md` filename; "
                             "`X-Memory-Peak` and `X-Memory-Limit` give memory use in bytes.",
              "content": {"text/markdown": {}}},
        400: {"description": "No file was sent"},
        403: {"description": "Cross-site request (Origin is another site)"},
        413: {"description": "Upload too large"},
        422: {"description": "MarkItDown could not convert the file"},
        504: {"description": "The conversion took longer than the time limit"},
        503: {"description": "Busy: too many conversions running or waiting; try again shortly"},
        507: {"description": "The conversion needed more memory than the server allows"},
    },
)
async def api_convert(
    file: UploadFile | None = File(None, description="Document to convert"),
    ticket: str | None = Form(None, description="Optional random ID (16-64 letters/digits) "
                                                "for following memory use via GET /api/status"),
    download: bool = Query(False, description="Send `Content-Disposition: attachment` (for browsers)"),
) -> Response:
    """Send `file` as multipart form data. The response body is the Markdown text.
    Conversions run one at a time; a request waits its turn."""
    if file is None or not file.filename:
        raise HTTPException(400, "Provide a file")
    data = await file.read()
    # Logs record only the file type and size, never the name or contents
    label = f"{Path(file.filename).suffix.lower() or 'file'} upload ({len(data) / 1024 / 1024:.1f} MB)"
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"File exceeds {MAX_UPLOAD_MB} MB limit")

    if not (ticket and TICKET_RE.fullmatch(ticket)) or ticket in _jobs:
        ticket = os.urandom(16).hex()  # internal-only; the caller just can't follow this one
    job = {"state": "queued", "seq": time.monotonic_ns(), "current": 0, "peak": 0}
    _jobs[ticket] = job
    limit = memory_limit()
    sampler = None
    await file.close()  # release the upload's spool copy; `data` is the only copy now
    try:
        async with _turn:
            job["state"] = "running"
            job["peak"] = job["current"] = memory_used()
            sampler = asyncio.create_task(_sample_memory(job))
            log.info("Converting %s", label)
            t0 = time.monotonic()
            try:
                text = await run_in_threadpool(_run_worker, data, file.filename)
            except _Killed:
                log.warning("Out of memory: %s after %.1fs (cap %s)", label, time.monotonic() - t0, _gb(limit))
                raise HTTPException(507, f"This file needs more memory than the server allows ({_gb(limit)}), "
                                         "so the conversion was stopped.") from None
            except TimeoutError:
                log.warning("Timed out: %s after %ds", label, CONVERT_TIMEOUT)
                raise HTTPException(504, f"The conversion took longer than {CONVERT_TIMEOUT // 60} minutes, "
                                         "so it was stopped.") from None
            except RuntimeError as e:
                log.warning("Failed %s after %.1fs", label, time.monotonic() - t0)
                raise HTTPException(422, f"Conversion failed: {e}") from None
            finally:
                del data
                sampler.cancel()
                job["peak"] = max(job["peak"], memory_used())
                # Before the next file is let in, remove anything this one left behind
                await run_in_threadpool(_sweep)
            log.info("Converted %s in %.1fs -> %d chars, peak memory %s of %s",
                     label, time.monotonic() - t0, len(text), _gb(job["peak"]), _gb(limit))
    finally:
        _jobs.pop(ticket, None)

    fname = f"{_safe_stem(file.filename)}.md"
    ascii_name = fname.encode("ascii", "replace").decode().replace("?", "_")
    disp = "attachment" if download else "inline"
    return Response(
        text.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f"{disp}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(fname)}",
            "X-Memory-Peak": str(job["peak"]),
            "X-Memory-Limit": str(limit),
        },
    )
