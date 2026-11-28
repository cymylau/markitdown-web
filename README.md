# MarkItDown Web

A small self-hosted web page and API that converts uploaded documents to Markdown using
Microsoft's [MarkItDown](https://github.com/microsoft/markitdown). It's built for a home server,
for use on the local network only, with no internet access.

- **Web page:** `http://<host>:8000`
- **API docs (interactive):** `http://<host>:8000/docs`

where `<host>` is the address set in `BIND_ADDR` (`127.0.0.1` unless you change it; see
"Configuration").

At the top of the page, **File types** and **API** open panels listing the supported formats and
showing example `curl` commands (with a link to the interactive docs). **Credits** thanks the
open-source projects that do the real work, with their licences. **About** explains that this is a
hobby project for home local-AI enthusiasts, not a production product, and links to GitHub for
issues. **A− / A+** change the text size, from 87.5% to 200% of the browser's own default
(click the percentage to reset), and the last button switches between light and dark.

The GitHub link is a setting, `PROJECT_URL` (https only), defaulting to this repository. If it's
set to empty, the About panel says the project page isn't published yet.

The page follows the device's light/dark setting. The sun/moon button overrides it and is
remembered in that browser; switching back to the device's own theme returns to following it.

The text size is also remembered per browser. Everything on the page, including the preview, is
sized relative to the browser's default font size, so a larger default set in the browser or
operating system is respected even without the buttons. At 200% the page still fits a phone
screen without scrolling sideways (tested at 390 px wide).

## Running it

From this folder:

```bash
cp .env.example .env           # then edit it (see "Configuration")
docker compose up -d           # start, or update to the latest published image
docker compose logs -f         # follow the logs
docker compose down            # stop and remove
```

This runs the published image, `ghcr.io/cymylau/markitdown-web:latest`: CI builds it from
`main` and only publishes it once the smoke test passes. `up` checks for a newer one every time,
so to update after a push, wait for CI to finish and run `docker compose up -d` again. Both
containers restart automatically after a reboot.

To try a change before publishing it, build and smoke-test it locally (`docker build -t
markitdown-web .`, then the commands in `CLAUDE.md`), or open a pull request and let CI do it.

### Configuration

Settings go in a `.env` file next to `docker-compose.yml` (ignored by git; `.env.example` lists
them). With no `.env`, the converter is reachable from the host itself only.

| Setting | Default | Purpose |
|---|---|---|
| `BIND_ADDR` | `127.0.0.1` | The one address the proxy listens on. Set it to the host's LAN address to use the converter from other devices. Avoid `0.0.0.0`: see "On the network" below. |
| `ALLOWED_HOSTS` | `127.0.0.1 localhost` | Host names the proxy answers to (space-separated); others get 421. Include `BIND_ADDR` and any name you type in the browser, e.g. `"192.168.1.10 myserver localhost"`. |
| `PROJECT_URL` | this repository | Project page linked from the About panel (https only). |

## How it's put together

| Container | Image | Job |
|---|---|---|
| `markitdown-proxy` | `caddy:2.11.9-alpine` (pinned by digest) | Listens on port 8000 and forwards requests to the app. Nothing else: no admin API, no HTTPS, no access log. |
| `markitdown-web` | `ghcr.io/cymylau/markitdown-web`, built from `Dockerfile` by CI | FastAPI app (`app.py`) serving the page (`index.html`) and the API. Each conversion runs in its own worker process (`worker.py`). |

The app is on an **internal-only Docker network** with no route to the internet or the LAN.
The proxy is the only container on both networks.

| File | Purpose |
|---|---|
| `app.py` | Web server and API: queue, memory sampling, time limit, error handling |
| `worker.py` | Runs one conversion in a short-lived process, so running out of memory kills the worker, not the server |
| `preload.py` | Loads MarkItDown once into the fork server, so every worker starts warm |
| `index.html` | The page: one self-contained file with no external fonts, scripts or trackers |
| `Dockerfile` | App image: Python 3.12 slim, `exiftool`, MarkItDown's local converters |
| `requirements.in` | Top-level Python packages, pinned exactly. **Edit this one.** MarkItDown extras are listed explicitly; see "Decisions" for why it isn't `[all]` |
| `requirements.txt` | Generated lock: every package (55), including dependencies of dependencies, pinned with hashes. Don't edit by hand |
| `web/package.json`, `web/package-lock.json` | The two browser libraries for the preview (marked, DOMPurify), pinned with integrity hashes. Installed in a build stage; only their two files reach the image |
| `tests/smoke_test.py` | Smoke test run inside a freshly built container (CI runs it; so can you) |
| `.github/workflows/build.yml` | CI: build, smoke-test, and publish to GitHub Container Registry |
| `renovate.json` | Renovate settings for keeping every pinned version current |
| `docker-compose.yml` | Both containers, networks and hardening settings |
| `Caddyfile` | Proxy settings |

## API

```bash
# Print the Markdown to the terminal
curl -F file=@report.pdf http://<host>:8000/api/convert

# Save it as report.md (filename from the server)
curl -OJ -F file=@report.pdf http://<host>:8000/api/convert
```

The response body is the Markdown. The headers `X-Memory-Peak` and `X-Memory-Limit` give the
conversion's peak memory and the cap, in bytes.

Conversions run **one at a time**; a request waits its turn. Errors return JSON with a `detail` message:

| Code | Meaning |
|---|---|
| `400` | No file sent |
| `413` | Over the 50 MB upload limit |
| `422` | MarkItDown couldn't convert the file |
| `504` | Took longer than the time limit (5 minutes) and was stopped |
| `507` | Needed more memory than the 2 GB cap and was stopped |

To follow memory use while a conversion runs (this is what the page's meter does), send a
random `ticket` (16–64 letters/digits) with the upload and poll `GET /api/status?ticket=…`. It
returns `queued` (with how many are ahead), `running` (memory in use and peak), or `unknown`.
A ticket only reveals its own conversion's memory figures, nothing about the file.

## Supported files

| Format | Extensions | Notes |
|---|---|---|
| PDF | `.pdf` | Text only; scanned pages give little or no text (no OCR) |
| Word | `.docx` | Not old `.doc` |
| PowerPoint | `.pptx` | Includes speaker notes; not old `.ppt` |
| Excel | `.xlsx`, `.xls` | Each sheet becomes a table. **The most memory-hungry type; see below.** |
| EPUB | `.epub` | |
| Outlook email | `.msg` | |
| Web pages | `.html`, `.htm` | |
| CSV, Jupyter, RSS/Atom | `.csv`, `.ipynb`, `.rss`, `.atom`, `.xml` | |
| Text & data | `.txt`, `.text`, `.md`, `.markdown`, `.json`, `.jsonl` | |
| ZIP | `.zip` | Each supported file inside is converted |
| Images | `.jpg`, `.jpeg`, `.png` | Metadata only |
| Audio | `.wav`, `.mp3`, `.m4a`, `.mp4` | Metadata only; no transcription |

Uploads are limited to **50 MB** (`MAX_UPLOAD_MB`).

## Threat model

Last reviewed 2026-11-28. This summarises the risks identified so far, how each is mitigated,
and what's left. The detail behind each mitigation is in the sections that follow.

### Scope and assumptions

- **Deployment:** one Docker host on a home LAN, reached over plain HTTP at its LAN address
  (`BIND_ADDR`, port 8000), with no login. Both of those are deliberate, accepted choices.
- **Trusted:** the host and anyone with admin or `docker` group access to it (that
  access is equivalent to root, so it's outside what this app can defend against); the build
  pipeline, to the extent that every input is pinned and hash-checked.
- **Untrusted:** every uploaded file's contents; every other device and person on the LAN; any
  website a user's browser visits; the internet.

### What's being protected

1. **Users' documents and results:** they shouldn't be seen by anyone else or kept longer than needed.
2. **The host and its other services:** a bad file mustn't harm the host or starve its neighbours.
3. **The converter's availability:** it should stay usable.
4. **Users' browsers:** converted content mustn't be able to attack the person viewing it.

### Trust boundaries

```
 User's browser ──HTTP, LAN only──▶ Caddy proxy ──internal network──▶ App server ──pipe──▶ Worker
 (also visits                       • LAN address only                • no internet         • parses the untrusted file
  other websites)                   • known host names only           • origin check        • one at a time, 5 min, 2 GB
                                    • 52 MB body limit                • queue cap           • swept away afterwards
```

The worker is where untrusted input is parsed, so it's treated as potentially compromised.
Everything between it and the outside world is designed to hold even if it is.

### Threats and mitigations

**Reaching the converter**

| Threat | Mitigation | What's left |
|---|---|---|
| **Exposure beyond the LAN.** Docker's published ports bypass the host firewall (e.g. `ufw`), so on a host with a public IPv6 address, listening on all interfaces could mean reachable from the internet. | Published on one address only (`BIND_ADDR`, default `127.0.0.1`). *Tested on a host with a public IPv6 address: that address and localhost refused.* | Relies on `BIND_ADDR` being set to a LAN address and kept correct if it changes. |
| **Drive-by websites.** A web page a user visits makes their browser submit files here (e.g. to deliver an exploit from outside the LAN, or flood the queue). | Uploads whose `Origin` is another site or `null` are refused (403). *Tested; also in the CI smoke test.* | Scripts on the LAN (which send no `Origin`) can still upload, by design. |
| **DNS rebinding.** A hostile domain is pointed at this server so an outside page can use it *and read the results*. | The proxy answers only to `ALLOWED_HOSTS` (421 otherwise). *Tested.* | None known. |
| **Anyone on the LAN can use it,** including guests or compromised smart devices. | None: accepted (no login). The protections below limit what they can do. | Accepted. A password via the proxy is possible later. |
| **Eavesdropping on the LAN.** Plain HTTP means files and results cross the network unencrypted. | None: accepted. | Accepted. HTTPS via Caddy is possible later. |

**Availability**

| Threat | Mitigation | What's left |
|---|---|---|
| **Oversized uploads** filling RAM-backed storage. | The proxy refuses bodies over 52 MB before receiving them; the page checks size before uploading. *Tested: 60 MB refused in 4 ms.* | None known. |
| **Flooding** with many parallel uploads. | At most 1 running + 3 waiting; more get 503 "busy" before their bodies are read. *Tested.* | One person can still keep it busy by resubmitting heavy files back to back. |
| **Heavy or "bomb" files** (zip bombs, huge spreadsheets) exhausting the host. | 2 GB memory cap with no swap, 2 CPUs, 256 processes, 5-minute limit per conversion; the worker volunteers to be the one killed when memory runs out. *Tested: a file needing over 2 GB got 507, the server and host carried on.* | A heavy file still takes up to 5 minutes of the converter's time. |

**A hostile file (code execution in a parser)**

| Threat | Mitigation | What's left |
|---|---|---|
| **Code execution in a parser.** 55 Python packages plus exiftool parse untrusted files; such libraries have a history of serious bugs. | The worker runs with no network, a read-only filesystem, no Linux privileges, `no-new-privileges`, a non-root user and the resource caps above. Dependencies are kept current by Renovate. | A Linux kernel exploit could escape the container (gVisor or Kata would add a boundary). Compromised code could kill the server (denial of service only). |
| **Spying on later users' files** by leaving a process behind. | Files go to workers through a private pipe, never named in `/tmp`; the server's file handles, memory and environment are hidden even from the same user; after every conversion a sweep kills leftover processes and deletes new files in `/tmp`. *Tested: planted processes and files removed by the next conversion.* | Workers can't run as a separate user (that needs privileges the container doesn't have). |
| **Sending data out** (phoning home, telemetry, fetching URLs). | The app container has no network at all; URL conversion and cloud features are removed; ONNX Runtime telemetry is off. *Tested: DNS, internet, LAN and the telemetry host all unreachable from inside.* | None known. |

**The converted output**

| Threat | Mitigation | What's left |
|---|---|---|
| **Attacking the viewer's browser** (scripts or HTML in a converted document). | The Markdown view is plain text. The preview has three layers: DOMPurify, a sandboxed frame with no scripts, and a policy blocking all loads. *Tested with a hostile document: nothing ran.* | Relies on the browser's sandbox and DOMPurify. |
| **Tracking images** revealing that a document was opened. | The preview never requests remote images; they're shown as labels. *Tested: zero requests reached the server.* | The downloaded Markdown still contains the links; other apps may load them. |
| **Prompt injection.** Hidden text (white-on-white, comments, speaker notes, hidden sheets) carries instructions to whatever AI reads the Markdown. | A red warning bar at the top of the page: "This is a conversion tool, not a safety filter". It shows as that one red line by default; **Show details** expands the full explanation, which includes links to Wikipedia on prompt injection, Exif and metadata. Also a "Check before sharing" note in the **File types** panel. | **High:** inherent to extracting hidden text. The tool deliberately doesn't filter; users must read the Markdown before giving it to an AI. |
| **Unexpected personal data** in the output: GPS location in photos, author names, comments. | The same red banner, and the File types panel calls out GPS. | Users must check before sharing. |

**Traces left behind**

| Threat | Mitigation | What's left |
|---|---|---|
| **Copies kept on the server.** | Nothing is stored; uploads live in RAM only during the conversion; the worker exits afterwards; logs record only file type, size and timing. | Ordinary deletes, not secure wipes; RAM can reach the host's swap. |
| **Copies kept in the browser** (cache, Back button, unattended screen). | `Cache-Control: no-store`; the page clears itself on leaving and starts empty; a Clear button; auto-clear after 15 minutes of inactivity. *Tested, including the Back-button leak found and fixed.* | The clipboard, the Downloads folder, and browser memory until the tab is closed. |

**The build**

| Threat | Mitigation | What's left |
|---|---|---|
| **A compromised dependency, base image or CI action.** | Everything pinned: images by digest, Python packages (55) and browser libraries by hash, Actions by commit. Renovate proposes updates only once they're 3 days old, and CI smoke-tests each one before a person merges it. npm install scripts are disabled. | A malicious release older than 3 days that passes the smoke test. Never enable auto-merge. The CI job holds package-publish permission even for pull requests (the publish steps themselves only run on `main`); moving publishing to a separate job would tighten this. |

### Accepted risks and possible further hardening

- **Accepted:** plain HTTP on the LAN, no login, anyone on the LAN can use the converter, and
  prompt injection or personal metadata in the output (mitigated only by the warning). The tool is
  a converter, not a guardrail, and the page says so prominently. The full explanation is
  collapsed by default (one red line, expanded on request), a deliberate trade-off of space
  against how many people read the detail.
- **Possible later:**
  - HTTPS and a password via Caddy.
  - gVisor (or Kata, with more RAM) for a stronger boundary around the parsers.
  - A separate CI job for publishing.
  - Stripping GPS from image metadata by default.
  - A warning when the output contains common injection phrases.

## Security and privacy

What happens to an uploaded file:

- **It stays in memory.** Uploads and temp files live in a RAM-only `/tmp` (512 MB) and are
  deleted as soon as the response is sent. The response is held in memory only.
- **It's never stored.** There is no job list, history or download link, so other visitors can't
  see or fetch anyone else's conversion.
- **Logs don't record it.** Logs hold only the file type, size and timings
  (e.g. `Converting .epub upload (2.2 MB)`), never names or contents. They're capped at 3 × 10 MB.

In the browser:

- **No caching.** Every response (page, API, docs) carries `Cache-Control: no-store`, so
  browsers and anything in between don't keep copies of pages or converted documents.
- **Clear button** next to Copy and Download empties the result, filename, stats and memory bar,
  and suggests closing the tab: the page can only drop its references to the result, while
  closing the tab ends the browser process holding it. (Overwriting the text with random data
  wouldn't help: browser strings can't be overwritten in place, and copies live elsewhere.)
- **Auto-clear after 15 minutes of inactivity** (no mouse, keyboard, scrolling or typing), for a
  shared computer left unattended. It never fires during a conversion, and a background tab
  checks the moment it's shown again. Set by `IDLE_MINUTES` in `index.html`.
- **Back/Forward never brings a result back.** The page clears itself when left, and the text box
  has `autocomplete="off"` and starts empty, because browsers otherwise refill it on Back even
  after reloading the page (found in testing).
- What's outside the page's control: downloaded files stay in Downloads, and copied text stays
  on the clipboard.

On the network:

- **One address only.** The proxy is published on `BIND_ADDR` (default `127.0.0.1`), not on
  every interface. Docker's published ports bypass the host firewall, so on a host with a public
  IPv6 address "all interfaces" could mean reachable from the internet. Set `BIND_ADDR` to the
  host's LAN address in `.env`, and update it if that address changes. A side effect: once it's
  a LAN address, `http://localhost:8000` no longer works on the host itself; use the LAN address.
- **Known host names only.** The proxy answers only to `ALLOWED_HOSTS` (default
  `127.0.0.1 localhost`) and returns 421 otherwise. This blocks DNS rebinding, where
  a hostile domain is pointed at this server so an outside web page can use it and read results.
- **No cross-site uploads.** Uploads whose `Origin` is another site (or the opaque `null`) get
  403, so a web page you visit can't make your browser submit files here. Scripts and curl send
  no `Origin` and are unaffected.
- **Flood limits.** The proxy refuses bodies over 52 MB before receiving them (413). At most four
  uploads are in flight (one running, three waiting, `MAX_IN_FLIGHT`); more get 503 "busy"
  before their bodies are read. The page checks file size before uploading.

Between conversions (in case a hostile file gets code running in a parser):

- **Uploads never sit in `/tmp` by name.** The server hands each file to its worker through a
  private pipe, and MarkItDown converts it from memory.
- **Server internals are hidden.** The server and the fork server mark themselves non-dumpable, so
  other processes, even as the same user, can't open their file handles (queued uploads), memory
  or environment through `/proc`.
- **A sweep after every conversion,** before the next file is let in, kills every process except
  the server, its two helpers, and processes started from outside the container (Docker health
  checks), reaps them, and deletes anything new in `/tmp`. A planted process or stashed file lives
  at most until the end of the conversion that created it. Tested by planting detached processes
  and files as the app user: the next conversion removed them all.
- **Not possible here:** running workers as a separate user, because switching users needs Linux
  privileges the container deliberately doesn't have. gVisor or Kata would add a stronger boundary
  (see "Decisions").

How the app container is locked down:

- **No network:** internal-only Docker network. Checked from inside: DNS, `1.1.1.1`, the LAN
  router and Microsoft's telemetry host are all unreachable.
- **Read-only filesystem:** only the RAM-only `/tmp` is writable.
- **No privileges:** all Linux capabilities are dropped, and `no-new-privileges` is set.
- **No telemetry:** ONNX Runtime (which MarkItDown uses to detect file types) has Microsoft
  telemetry. It's switched off with `ORT_DISABLE_TELEMETRY=1` and
  `onnxruntime.disable_telemetry_events()`, and its server name resolves to nowhere. The network
  isolation would block it anyway.

What the output can contain (a red bar at the top of the page says this to every user; "Show
details" expands it, with links to Wikipedia on prompt injection, Exif and metadata):

- **Hidden content.** MarkItDown extracts text people don't see in the original: hidden or
  white-on-white text, comments, speaker notes, hidden sheets, image descriptions. That text can
  carry instructions aimed at AI tools (prompt injection), so read the Markdown before giving it
  to an AI.
- **Personal metadata.** Photos can include GPS location, camera serial numbers and timestamps;
  Office files can include author names and comments.

Known, accepted gaps:

- **Plain HTTP and no login.** Traffic on the LAN isn't encrypted, and anyone on the LAN can use
  it. Adding HTTPS (via Caddy) and a password was considered and declined for now.
- **Swap.** RAM can be written to the host's swap, which is a host setting.
- **Ordinary deletes.** Deleted data isn't securely wiped.

## Memory use: measured 2026-11-25

**File size is a poor guide to memory use.** Each file below was converted once in an isolated
copy of the container, restarted between runs, reading the cgroup's `memory.peak`. The
container idles at about 115–155 MB.

| File | Output | File size | Peak extra RAM | × file size | Time |
|---|---|---|---|---|---|
| EPUB | Markdown | 2.2 MB | 34 MB | 16× | 0.5 s |
| EPUB (bigger) | Markdown | 6.6 MB | 90 MB | 14× | 3 s |
| Spreadsheet (150k rows) | Markdown | 6.1 MB | **1.4 GB** | 235× | 88 s |
| EPUB | Word (via Pandoc) | 2.2 MB | 285 MB | 130× | 3 s |
| EPUB (bigger) | Word (via Pandoc) | 6.6 MB | 1.2 GB | 177× | 15 s |
| Spreadsheet | Word (via Pandoc) | 6.1 MB | 2.7 GB | 443× | 148 s |

The Word rows are from when Pandoc output formats were supported. They were removed partly
because of this; see "Decisions".

Why it's nowhere near the 2× you might expect:

- **Compression:** EPUB, DOCX, XLSX and PPTX are zipped XML, so the real document can be ten
  times the upload size.
- **Parsing:** in-memory parsed documents run to tens of times the raw XML.
- **Spreadsheets** go through pandas tables and then become one very large Markdown table.
- **Pandoc** (when it was used) built a full copy of the document of its own on top of that.

**What follows from it:** the upload size limit can't protect memory, because a 6 MB file can
need 1.4 GB, and the small home server it was built for has 3.4 GB of RAM and runs other services. So memory, concurrency
and time are limited directly instead.

### Limits (applied 2026-11-25)

| Limit | Setting | Where |
|---|---|---|
| Memory cap on the app container | **2 GB**, no swap; the RAM-only `/tmp` counts towards it | `docker-compose.yml` (`mem_limit`, `memswap_limit`) |
| CPU and processes | 2 CPUs, 256 processes | `docker-compose.yml` (`cpus`, `pids_limit`) |
| One conversion at a time | Others queue in arrival order | `app.py` |
| Time limit per conversion | 5 minutes | `CONVERT_TIMEOUT` in `docker-compose.yml` |
| Upload size | 50 MB: bounds upload and temp-file size, not memory | `MAX_UPLOAD_MB` |

Each conversion runs in its own worker process, which marks itself as the out-of-memory killer's
first choice. A file that hits the cap gets its worker killed and a `507` error; the server, and
the rest of the host, carry on.

Idle, the container uses about 190 MB: the web server itself (~55 MB) plus the fork server
holding MarkItDown (~150 MB).

Verified after applying, with peak memory as logged (including that idle baseline):

| Test | Result |
|---|---|
| 2.2 MB EPUB | OK, 0.6 s, peak 0.24 GB |
| 6.6 MB EPUB | OK, 2.8 s, peak 0.29 GB |
| 6.1 MB spreadsheet | OK, 90 s, peak 1.62 GB |
| 12.2 MB spreadsheet | **Stopped at the cap** after 87 s: `507`, worker killed, container not restarted, next conversion fine, host unaffected |
| Two uploads at once | Second waited (`queued, 1 ahead`), then completed |
| Time limit (test copy set to 5 s) | Stopped at 5 s: `504`; next conversion fine |

### Memory meter

While a file converts, the page shows a bar of the container's memory against the 2 GB cap,
updated a couple of times a second, with a tick at the peak so far. When it finishes, the bar
shows the peak. It uses the fixed status colours, each paired with an icon and a label, so
colour never carries the meaning alone:

| Level | Colour | Label |
|---|---|---|
| Below 70% | Green | OK |
| 70–90% | Amber | High |
| 90% and over | Red | Near limit |
| Stopped at the cap | Red, full | Out of memory |
| Queued | Grey, empty | Waiting in queue |

The theme's orange wasn't used for the "OK" state: it measured too close to the amber warning
(ΔE 14.3, below the 15 minimum) to tell apart reliably.

## Preview

The **Markdown | Preview** switch in the output panel shows the result rendered. Copy and
Download always use the Markdown; edits made in the Markdown view show up in the preview.

A one-line note at the top of the preview says it's a GitHub-style rendering that other apps may
display differently, and that remote images and embedded HTML are hidden in the preview but kept
in the Markdown.

Converted documents are untrusted, so the preview has three layers of protection:

1. **DOMPurify** cleans the rendered HTML: scripts, event handlers, `javascript:` links, frames,
   forms and inline styles are removed.
2. The preview is a **sandboxed frame**: no script can run in it, and it can't reach this page.
3. The frame's own **content policy** blocks loading anything at all. Images that point at
   another server (which could be tracking pixels) are never requested; they appear as
   "[name: not loaded]" labels. Images embedded in the document itself still show.

Links open in a new tab without telling the other site where they came from. Results over
1,000,000 characters preview only the first million, with a note, because rendering more
freezes the browser.

Tested with a hostile document (script tag, `onerror` handler, `javascript:` link, frame, fake
login form, tracking image at this server): nothing ran, the page title was untouched, and the
server logged no request for the tracking image.

## Token estimate

After each conversion the page shows a **rough** token count for Claude models, e.g.
`≈ 8.1K tokens · source ≈ 28K (−70%)`. It's worked out in the browser; nothing is sent anywhere.

- **Method:** about 3.2 characters per token for ordinary text (prose, code, tables), and about
  one token per character beyond Latin scripts. Expect roughly ±25%, worse on dense tables.
  Exact counts would need Anthropic's `count_tokens` API (internet, an API key, and sending the
  text to Anthropic), which this app deliberately avoids. OpenAI's `tiktoken` isn't used: it
  undercounts Claude tokens.
- **"Source" figure:** shown only for inputs that are already text (HTML, XML, RSS/Atom, JSON,
  CSV, Jupyter, plain text, Markdown), estimated from the original file. Word, Excel, PowerPoint,
  EPUB, PDF, images and audio have no honest text "before", so they show the Markdown figure only.
- **Context warning:** above 1M tokens (current Claude models' context window) the page says the
  result is too big for one AI conversation.
- Examples from testing: a markup-heavy 87 KB web page went from ≈ 28K to ≈ 8.1K tokens (−70%);
  the 6.1 MB spreadsheet produced ≈ 3M tokens of Markdown, three times the context window.
- Fewer tokens isn't automatically better: some savings come from dropping things a model might
  need (images, charts, layout).

## Decisions

| Decision | Why |
|---|---|
| **Markdown output only** | Pandoc output formats (HTML, Word, ODT, RTF, EPUB, text) lost formatting and multiplied memory use (see above). |
| **No URL conversion** (web pages, YouTube, Wikipedia) | It let anyone make the server fetch any address, including devices on the LAN. |
| **No audio transcription** | It sent audio to Google's speech service. |
| **`markitdown[pdf,docx,pptx,xlsx,xls,outlook]`, not `[all]`** | `[all]` adds Azure Document Intelligence, YouTube transcripts and Google speech-to-text: all cloud services. |
| **App container has no network** | Guarantees nothing is fetched or sent, even through code paths that weren't spotted. |
| **Processing in the browser (WebAssembly) — not adopted** | Would keep files on the user's device. Costs: about 30–80 MB first load, a patch to replace Magika (no Pyodide build of ONNX Runtime), slower, and weak on phones. Revisit if files must never leave the device. |
| **Kata Containers / gVisor — not adopted** | Would add a kernel boundary around the parsers. Kata worked on the test host (it has nested virtualization), but needs more RAM than a small home server has. gVisor is the cheaper option if wanted later. |

## Versions, CI and updates

**Everything is pinned**, so a build today and a build next month produce the same image:

| What | Pinned as | Where |
|---|---|---|
| Python base image | `python:3.12.16-slim-trixie` + digest | `Dockerfile` |
| exiftool (Debian package) | `libimage-exiftool-perl=13.25+dfsg-1` | `Dockerfile` (`EXIFTOOL_VERSION`) |
| Python packages | 4 top-level exact pins; 55 total locked with hashes; pip refuses anything else | `requirements.in` → `requirements.txt` |
| Proxy image | `caddy:2.11.9-alpine` + digest | `docker-compose.yml` |
| Preview libraries | `marked` 18.2.0, `dompurify` 3.4.17, locked with integrity hashes | `web/package.json` → `web/package-lock.json` |
| Node (build stage only) | `node:24.22.3-alpine` + digest; not in the final image | `Dockerfile` |
| GitHub Actions | Commit hashes, with the version in a comment | `.github/workflows/build.yml` |

To change a Python package by hand, edit `requirements.in`, then regenerate the lock with the
command at the top of `requirements.txt` (run it in the same Python 3.12 image).

**CI** (`.github/workflows/build.yml`):

- **Pull requests**, including Renovate's: build the image, validate `docker-compose.yml`, and run
  the smoke test inside the container with production's limits (read-only, no network, 2 GB, no
  privileges). Nothing is published.
- **Pushes to `main`:** the same, then publish `ghcr.io/cymylau/markitdown-web` (or your fork's owner) tagged `latest`
  and `sha-<commit>`.
- Build layers are cached between runs.

**Renovate** (`renovate.json`, checked with Renovate 44's validator in strict mode) opens a PR
whenever a pinned version has an update, and CI tests it before you merge:

- Base images and Caddy: new versions and digests.
- Python packages: bumps `requirements.in` and regenerates the hashed lock. Lock maintenance
  every Monday morning also refreshes dependencies of dependencies.
- exiftool: new Debian package versions, via a custom rule reading the `# renovate:` comment.
- Preview libraries: `web/package.json` and its lockfile, like any npm project.
- GitHub Actions: new releases, grouped into one PR.
- The Renovate GitHub App must be installed on the repository for any of this to run.
- Releases must be 3 days old before Renovate proposes them.
- Python stays on 3.12 until moved deliberately, because the lock file is generated for it.

**Deploying** uses the published image: `docker compose up -d` pulls the latest one. Renovate
doesn't track this image itself (CI republishes it from `main`, so that would loop).

## License

MIT, © 2026 Richard Johnson. See [`LICENSE`](LICENSE).

This covers this project's own files. The Docker image also contains third-party software under
its own licenses, notably MarkItDown (MIT), FastAPI (MIT), Uvicorn (BSD-3-Clause),
python-multipart (Apache-2.0), exiftool (Artistic/GPL), the Debian and Python base image, and
the preview's browser libraries marked (MIT) and DOMPurify (Apache-2.0 or MPL-2.0), whose licence
notices are kept in their files.
