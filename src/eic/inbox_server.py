"""``eic inbox-serve``: a localhost HTTP endpoint for editor plugins that cannot write files
(Roblox Studio). ``POST /delta`` takes inbox records (a JSON array, one object, or JSONL) and
writes them as a new ``.eic/inbox/*.jsonl``; ``POST /errors`` appends error lines to
``.eic/errors.jsonl``; ``GET /health`` answers ``ok``.

It binds to 127.0.0.1 only and refuses requests carrying an ``Origin`` header, which every
browser sends on a cross-site POST, so web pages cannot write into the project.
"""

from __future__ import annotations

import itertools
import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from eic import inbox
from eic.config import eic_dir
from eic.logs import get_logger

MAX_BODY = 32 * 1024 * 1024
DEFAULT_PORT = 7781
_seq = itertools.count(1)
_lock = threading.Lock()


def parse_body(raw: bytes) -> list[Any]:
    """A JSON array, a single object, or JSON lines. Raises ValueError."""
    text = raw.decode("utf-8-sig")
    stripped = text.strip()
    if not stripped:
        return []
    if stripped[0] in "[{":
        try:
            data = json.loads(stripped)
        except ValueError:
            data = None
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return [data]
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def accept_delta(root: Path, raw: bytes) -> tuple[int, str]:
    """Validate and store records; returns (count, file name)."""
    objs = parse_body(raw)
    for i, obj in enumerate(objs, 1):
        try:
            inbox.parse_record(obj)
        except ValueError as e:
            raise ValueError(f"record {i}: {e}") from e
    if not objs:
        return 0, ""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    with _lock:
        path = inbox.write_lines(root, objs, f"{stamp}-{next(_seq):04d}")
    return len(objs), path.name


def accept_errors(root: Path, raw: bytes) -> int:
    """Append error objects (``kind``, ``message`` required) to ``.eic/errors.jsonl``."""
    objs = parse_body(raw)
    for i, obj in enumerate(objs, 1):
        if not isinstance(obj, dict) or not isinstance(obj.get("message"), str):
            raise ValueError(f"error {i}: needs a string 'message'")
    if objs:
        p = eic_dir(root) / "errors.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with _lock, p.open("a", encoding="utf-8", newline="\n") as fh:
            for obj in objs:
                obj.setdefault("kind", "runtime")
                obj.setdefault("time", datetime.now(UTC).isoformat(timespec="seconds"))
                fh.write(json.dumps(obj, ensure_ascii=False) + "\n")
    return len(objs)


def make_handler(root: Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "eic-inbox/1"
        timeout = 15  # a client that stalls mid-body does not hold a thread

        def _host_ok(self) -> bool:
            """Refuse other Host names (DNS rebinding reaches 127.0.0.1 under a foreign name)."""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
            return host in ("127.0.0.1", "localhost", "::1")

        def _reply(self, code: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            get_logger().info("inbox-serve: " + format, *args)

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_ok():
                self._reply(403, {"error": "bad Host"})
                return
            if self.path == "/health":
                self._reply(200, {"ok": True, "root": str(root)})
            else:
                self._reply(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.headers.get("Origin") or not self._host_ok():
                self._reply(403, {"error": "browser requests are refused"})
                return
            if self.headers.get("Content-Length") is None:
                self._reply(411, {"error": "Content-Length is required"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._reply(413, {"error": f"body must be 0..{MAX_BODY} bytes"})
                return
            raw = self.rfile.read(length)
            try:
                if self.path == "/delta":
                    n, name = accept_delta(root, raw)
                    self._reply(200, {"accepted": n, "file": name})
                elif self.path == "/errors":
                    self._reply(200, {"accepted": accept_errors(root, raw)})
                else:
                    self._reply(404, {"error": "not found"})
            except (ValueError, UnicodeDecodeError) as e:
                self._reply(400, {"error": str(e)})
            except OSError as e:
                self._reply(500, {"error": str(e)})

    return Handler


def make_server(root: Path, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(root))
