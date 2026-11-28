"""Smoke test, run INSIDE a freshly built container (it has no curl, and runs with no network).

    docker run -d --name mdw-smoke --network none --read-only \
        --tmpfs /tmp:size=512m,mode=1777 -e HOME=/tmp -m 2g --memory-swap 2g \
        -v "$PWD/tests:/tests:ro" markitdown-web
    docker exec mdw-smoke python /tests/smoke_test.py

Exits non-zero, with a message, on the first failure.
"""
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "http://127.0.0.1:8000"
SAMPLE = b"""<!doctype html><html><head><title>Smoke</title><style>.x{color:red}</style></head>
<body><nav><a href="/a">Nav</a></nav><h1>Hello smoke test</h1>
<p>Some <b>bold</b> text and a <a href="https://example.com">link</a>.</p>
<table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table></body></html>"""


def check(cond: bool, msg: str) -> None:
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)
    print(f"ok    {msg}")


def request(path: str, body: bytes | None = None, headers: dict | None = None):
    req = urllib.request.Request(BASE + path, body, headers or {})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.headers, r.read()  # case-insensitive lookups
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def multipart(filename: str, data: bytes, fields: dict | None = None) -> tuple[bytes, dict]:
    b = uuid.uuid4().hex
    parts = [f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode() for k, v in (fields or {}).items()]
    parts.append(f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
                 f"Content-Type: application/octet-stream\r\n\r\n".encode() + data + b"\r\n")
    return b"".join(parts) + f"--{b}--\r\n".encode(), {"Content-Type": f"multipart/form-data; boundary={b}"}


# Wait for startup (the fork server loads MarkItDown first)
for _ in range(120):
    try:
        if request("/healthz")[0] == 200:
            break
    except OSError:
        pass
    time.sleep(0.5)
else:
    check(False, "server became healthy within 60s")
check(True, "server is healthy")

status, headers, body = request("/")
check(status == 200 and b"MarkItDown" in body, "page loads")
check(headers.get("Cache-Control") == "no-store", "responses carry Cache-Control: no-store")
check(b"up to 50 MB" in body and b"__MAX_UPLOAD_MB__" not in body, "page states the 50 MB upload limit")
check(b"__" + b"APP_VERSION__" not in body and b"__" + b"PROJECT_URL__" not in body, "server filled in every page setting")

for lib, marker in (("purify.min.js", b"DOMPurify"), ("marked.umd.js", b"marked")):
    status, headers, body = request(f"/static/{lib}")
    check(status == 200 and marker in body[:400] and "javascript" in headers.get("Content-Type", ""),
          f"preview library {lib} is served")

exiftool = shutil.which("exiftool")
version = subprocess.run([exiftool, "-ver"], capture_output=True, text=True).stdout.strip() if exiftool else ""
check(bool(version), f"exiftool is installed (version {version or 'missing'})")

body, hdrs = multipart("smoke.html", SAMPLE)
status, headers, out = request("/api/convert", body, hdrs)
md = out.decode("utf-8", "replace")
check(status == 200, f"conversion returns 200" + ("" if status == 200 else f" (got {status}: {md[:300]})"))
check("# Hello smoke test" in md and "**bold**" in md and "| a | b |" in md, "Markdown has the heading, bold text and table")
check("smoke.md" in headers.get("Content-Disposition", ""), "download filename is smoke.md")
check(int(headers.get("X-Memory-Peak", 0)) > 0 and int(headers.get("X-Memory-Limit", 0)) > 0, "memory headers are present")

body, hdrs = multipart("smoke.html", SAMPLE)
check(request("/api/convert", body, {**hdrs, "Origin": "https://evil.example"})[0] == 403, "cross-site uploads are refused (403)")
check(request("/api/convert", body, {**hdrs, "Origin": "null"})[0] == 403, "uploads from sandboxed/opaque origins are refused (403)")
check(request("/api/convert", body, {**hdrs, "Origin": BASE})[0] == 200, "same-site uploads still work")

body, hdrs = multipart("big.txt", b"x" * (51 * 1024 * 1024))
check(request("/api/convert", body, hdrs)[0] == 413, "uploads over 50 MB are refused (413)")

status, _, out = request("/api/status?ticket=" + "a" * 32)
check(status == 200 and json.loads(out)["state"] == "unknown", "status endpoint answers for an unknown ticket")

print("All smoke tests passed.")
