"""Kill the worker mid-send and prove exactly one email is delivered.

1. Start the API with FAULT_CRASH_ONCE_FILE: the next send hard-kills the process
   (os._exit) right AFTER the mail provider accepted the message, BEFORE the outbox
   records it. This is the worst possible moment to die.
2. Approve a draft. QStash delivers the send job, the worker dies.
3. A supervisor restarts the worker (like any real platform would). QStash retries.
4. Assert: the mailbox holds exactly one copy, the outbox says sent, and a manual retry
   is skipped safely.

Run: make kill-test   (needs `docker compose up` from infra/ and a GOOGLE_API_KEY)
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
PORT = int(os.environ.get("KILL_TEST_PORT", "8000"))
BASE = f"http://localhost:{PORT}"


def wait_up(timeout: float = 20) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{BASE}/api/health", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    raise SystemExit("API did not start")


def main() -> None:
    crash_flag = Path(tempfile.mkdtemp()) / "crash-once"
    env = {**os.environ, "FAULT_CRASH_ONCE_FILE": str(crash_flag)}
    cmd = ["uv", "run", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", str(PORT)]
    restarts = 0
    proc = subprocess.Popen(cmd, cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_up()
        c = httpx.Client(base_url=BASE, timeout=120)
        c.get("/api/demo/state")
        print("▶ Running the agent on the demo tracker…")
        with c.stream("POST", "/api/demo/runs", json={}) as r:
            for _ in r.iter_lines():
                pass
        props = [p for p in c.get("/api/demo/approvals").json() if p["status"] == "pending"]
        target = next(p for p in props if p["kind"] != "task_note")
        print(f"✓ {len(props)} drafts. Approving the {target['kind']} to {target['to_name']}")

        crash_flag.touch()  # arm: the next delivery kills the process
        c.post(f"/api/proposals/{target['id']}/decision", json={"decision": "approve", "version": target["version"]})

        print("… waiting for the worker to die mid-send")
        deadline = time.time() + 30
        while proc.poll() is None and time.time() < deadline:
            time.sleep(0.2)
        if proc.poll() is None:
            raise SystemExit("worker never crashed: is QStash dev (infra/docker-compose.yml) running?")
        print(f"💥 worker exited with code {proc.returncode} after the provider accepted the email")

        proc = subprocess.Popen(cmd, cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        restarts += 1
        wait_up()
        print("↻ worker restarted; waiting for QStash to retry…")
        item = None
        deadline = time.time() + 60
        while time.time() < deadline:
            items = c.get("/api/demo/outbox").json()["items"]
            item = next((o for o in items if o["proposal_id"] == target["id"]), None)
            if item and item["state"] == "sent":
                break
            time.sleep(1)
        assert item is not None and item["state"] == "sent", f"not sent: {item}"
        assert item["deliveries"] == 1, f"expected exactly one delivery, got {item['deliveries']}"
        retry = c.post(f"/api/outbox/{item['idempotency_key']}/retry").json()
        assert retry["status"] == "already_sent", retry
        dups = c.get("/api/demo/outbox").json()["duplicates"]
        assert dups == 0, dups
        print(f"✓ outbox: sent · deliveries: {item['deliveries']} · duplicates: {dups}")
        print(f"✓ manual retry: {retry['message']}")
        print("PASS: killed mid-send, restarted, exactly one email.")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(10)


if __name__ == "__main__":
    sys.exit(main())
