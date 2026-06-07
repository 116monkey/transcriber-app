"""Live HAL smoke for /recording/* — happy path end-to-end via HTTP
(direct ASGI calls into the FastAPI app, no httpx/TestClient — same
no-deps constraint as scripts/smoke_recording_api.py).

OPERATIONAL REQUIREMENTS (read before running!):

  1. Screen Recording TCC must be granted to the running interpreter.
     If TCC is missing, the script returns exit 2 — NOT a code failure.
  2. Microphone TCC will be prompted on first start — click "Allow".
  3. Aggregate device leak check at the end requires NO other
     transcriber-app-tap-* aggregate to exist at start (any phantom
     will be cleaned up by backend startup).

Run:
    TAP_TRACE=1 .venv/bin/python scripts/smoke_recording_api_live.py

Exit codes:
    0 — online + in_person happy paths completed; no aggregate leak.
    2 — Screen Recording TCC missing.
    1 — real failure.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

os.environ.setdefault("TAP_TRACE", "1")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI  # noqa: E402

from backend.capture.aggregate_cleanup import iterate_aggregate_devices  # noqa: E402
from backend.capture.tap_manager import AGGREGATE_UID_PREFIX  # noqa: E402
from backend.main import create_app  # noqa: E402

ONLINE_RECORD_SECONDS = 3.0
INPERSON_RECORD_SECONDS = 1.5


@dataclass
class _Resp:
    status: int
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8")) if self.body else None

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


async def _asgi_call(
    app: FastAPI, method: str, path: str, body: dict | None = None
) -> _Resp:
    raw = json.dumps(body).encode("utf-8") if body is not None else b""
    headers: list[tuple[bytes, bytes]] = []
    if body is not None:
        headers.append((b"content-type", b"application/json"))
        headers.append((b"content-length", str(len(raw)).encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "server": ("testserver", 80),
        "client": ("testclient", 12345),
        "app": app,
    }
    request_sent = False

    async def receive() -> dict:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        return {"type": "http.disconnect"}

    status_holder: list[int] = []
    body_chunks: list[bytes] = []

    async def send(message: dict) -> None:
        if message["type"] == "http.response.start":
            status_holder.append(message["status"])
        elif message["type"] == "http.response.body":
            body_chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return _Resp(status=status_holder[0], body=b"".join(body_chunks))


def _phantom_count() -> int:
    n = 0
    for dev in iterate_aggregate_devices():
        if (dev.uid or "").startswith(AGGREGATE_UID_PREFIX):
            n += 1
    return n


async def _run_one(app: FastAPI, mode: str, hold_seconds: float) -> int:
    print(f"\n--- {mode} ---")
    r = await _asgi_call(app, "POST", "/recording/start", {"mode": mode})
    if r.status == 403:
        print(f"  TCC denied: {r.text}")
        return 2
    if r.status != 200:
        print(f"  start FAIL code={r.status} body={r.text}")
        return 1
    print(f"  start ok: {r.json()}")

    await asyncio.sleep(hold_seconds)

    s = (await _asgi_call(app, "GET", "/recording/status")).json()
    print(f"  status mid: state={s['state']} dur={s['duration_seconds']:.2f}")
    if s["state"] != "recording":
        print(f"  status FAIL: expected recording, got {s['state']}")
        return 1
    if s["duration_seconds"] < hold_seconds - 0.5:
        print(
            f"  duration FAIL: expected >= {hold_seconds - 0.5}, "
            f"got {s['duration_seconds']}"
        )
        return 1

    r = await _asgi_call(app, "POST", "/recording/stop")
    if r.status != 200:
        print(f"  stop FAIL code={r.status} body={r.text}")
        return 1
    body = r.json()
    print(f"  stop ok: {body}")
    if body["job_state"] != "awaiting_confirmation":
        print(f"  job_state FAIL: {body['job_state']}")
        return 1
    if not body["job_id"]:
        print("  job_id FAIL: empty")
        return 1
    if not Path(body["file_path"]).exists():
        print(f"  file FAIL: {body['file_path']} missing")
        return 1

    s2 = (await _asgi_call(app, "GET", "/recording/status")).json()
    if s2["state"] != "idle":
        print(f"  post-stop state FAIL: {s2['state']}")
        return 1
    print("  post-stop idle ok")
    return 0


async def _amain() -> int:
    phantoms_before = _phantom_count()
    print(f"phantoms_before={phantoms_before}")

    app = create_app()
    phantoms_after_init = _phantom_count()
    print(f"phantoms_after_init={phantoms_after_init}")

    # Drive lifespan via the public async-context-manager path so the
    # QueueManager worker starts (and @app.on_event("startup") hooks
    # fire) the same way ASGI servers (uvicorn) do in production.
    # APIRouter has no public .startup()/.shutdown() — earlier attempt
    # used those and crashed with AttributeError before the first
    # recording.
    async with app.router.lifespan_context(app):
        s = (await _asgi_call(app, "GET", "/recording/status")).json()
        if s["state"] != "idle":
            print(f"initial state FAIL: {s['state']}")
            return 1

        rc = await _run_one(app, "online_meeting", ONLINE_RECORD_SECONDS)
        if rc != 0:
            return rc

        # Wait briefly for aggregate destruction to propagate before
        # the next start.
        await asyncio.sleep(0.3)

        rc = await _run_one(app, "in_person_meeting", INPERSON_RECORD_SECONDS)
        if rc != 0:
            return rc

    phantoms_end = _phantom_count()
    print(f"\nphantoms_end={phantoms_end}")
    if phantoms_end > phantoms_before:
        print(f"AGGREGATE LEAK: {phantoms_end - phantoms_before} new phantom(s)")
        return 1

    print("\nALL GREEN")
    return 0


def main() -> int:
    return asyncio.run(_amain())


if __name__ == "__main__":
    sys.exit(main())
