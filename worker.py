"""Runs one conversion in its own short-lived process.

The server starts each conversion here so that a file which exhausts the container's
memory cap gets this process killed by the kernel, not the web server.

The file arrives over a pipe and is converted from memory: it is never written to disk
under a name another process could find. After each conversion the server kills any
process this one left behind (see app.py, _sweep).

Importing this module is cheap (the web server does, to name the target function).
MarkItDown itself is loaded by `load()`, which `preload.py` runs inside the fork server,
so it is loaded once there and every worker starts already warmed up.
"""
import ctypes
import io
import os

_md = None


def make_undumpable() -> None:
    """Hide this process's open files and memory from other processes, even as the same
    user: /proc/<pid>/fd, /mem, /environ become root-only. Inherited by forked workers."""
    try:
        ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE = 4
    except Exception:
        pass


def load() -> None:
    global _md
    if _md is None:
        # ONNX Runtime (used by MarkItDown for file-type detection) ships Microsoft
        # telemetry. Turn it off before MarkItDown imports it.
        os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")
        try:
            import onnxruntime

            onnxruntime.disable_telemetry_events()
        except Exception:
            pass
        from markitdown import MarkItDown

        _md = MarkItDown(enable_plugins=False)


def convert(data_conn, result_conn, filename: str) -> None:
    """Read the file from data_conn and convert it; send ("ok", None) then the Markdown
    bytes on result_conn, or ("err", message)."""
    # Volunteer as the first process the out-of-memory killer takes, ahead of the server.
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass
    make_undumpable()
    try:
        data = data_conn.recv_bytes()
        data_conn.close()
        load()
        from markitdown import StreamInfo

        ext = os.path.splitext(filename)[1].lower() or None
        info = StreamInfo(extension=ext, filename=filename)
        text = _md.convert_stream(io.BytesIO(data), stream_info=info).text_content or ""
        del data
        result_conn.send(("ok", None))
        result_conn.send_bytes(text.encode("utf-8"))
    except Exception as e:  # markitdown raises a variety of converter errors
        result_conn.send(("err", f"{type(e).__name__}: {e}"))
    finally:
        result_conn.close()


def warm_up() -> None:
    """No-op, run once at startup so the fork server is ready before the first upload."""
