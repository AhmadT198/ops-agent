"""Kill the worker mid-send and prove exactly one email is delivered.

1. Start the API with FAULT_CRASH_ONCE_FILE: the next send hard-kills the process
   (os._exit) right AFTER the mail provider accepted the message, BEFORE the outbox
   records it. This is the worst possible moment to die.
2. Approve a draft. QStash delivers the send job, the worker dies.
3. A supervisor restarts the worker (like any real platform would). QStash retries.
4. Assert: the process died from our kill (exit code 1, crash flag consumed), the mailbox holds
   exactly one copy, the outbox says sent after a single attempt, the audit log shows the retry
   found the delivery instead of sending again, and a manual retry is skipped safely.

It starts its own worker on its own port and refuses to run if something else answers there:
otherwise it would approve a draft on the wrong server, see one email, and "pass" without
having killed anything.

Run: make kill-test   (needs `make up` and `make migrate`; works without an LLM key, on the recorded run)
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
PORT = int(os.environ.get("KILL_TEST_PORT", "8017"))  # not 8000: `make api` may be running
BASE = f"http://localhost:{PORT}"


KILLED = 1  # os._exit(1) in outbox.service


def check(ok: bool, message: str) -> None:
    """Like assert, but still checks under `python -O`."""
    if not ok:
        raise SystemExit(f"FAIL: {message}")


def preflight() -> None:
    with socket.socket() as s:
        check(s.connect_ex(("127.0.0.1", PORT)) != 0,
              f"port {PORT} is already in use. Stop that process or set KILL_TEST_PORT.")
    os.chdir(BACKEND)  # so settings read the same .env the worker will
    from opsagent.config import get_settings

    s = get_settings()
    check(urlparse(s.database_url).hostname in ("localhost", "127.0.0.1"), "DATABASE_URL is not local; refusing to run.")
    check(bool(s.qstash_token), "QSTASH_TOKEN is empty, so nothing would be sent. Copy it from .env.example.")
    try:
        httpx.get(s.qstash_url, timeout=3)
    except httpx.HTTPError:
        check(False, f"QStash isn't reachable at {s.qstash_url}. Run `make up`.")


def wait_up(proc: subprocess.Popen, timeout: float = 30) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        check(proc.poll() is None, f"the worker exited while starting (code {proc.poll()})")
        try:
            if httpx.get(f"{BASE}/api/health", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    raise SystemExit("API did not start")


def main() -> None:
    preflight()
    crash_flag = Path(tempfile.mkdtemp()) / "crash-once"
    env = {
        **os.environ,
        "FAULT_CRASH_ONCE_FILE": str(crash_flag),
        "PUBLIC_BASE_URL": f"http://host.docker.internal:{PORT}",  # where QStash reaches *this* worker
        "ENV": "dev", "TURNSTILE_SECRET_KEY": "", "DEMO_RUNS_PER_IP_PER_HOUR": "1000",
        "NEW_SANDBOXES_PER_IP_PER_HOUR": "1000", "QUEUE_MODE": "qstash",
    }
    cmd = [sys.executable, "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", str(PORT)]

    def start() -> subprocess.Popen:
        p = subprocess.Popen(cmd, cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_up(p)
        return p

    proc = start()
    first_pid = proc.pid
    try:
        c = httpx.Client(base_url=BASE, timeout=120)
        r = c.get("/api/demo/state")
        check(r.status_code == 200, f"no sandbox: {r.status_code} {r.text[:200]}")
        print("▶ Running the agent on the demo tracker…")
        with c.stream("POST", "/api/demo/runs", json={}) as r:
            for _ in r.iter_lines():
                pass
        props = [p for p in c.get("/api/demo/approvals").json() if p["status"] == "pending"]
        target = next(p for p in props if p["kind"] != "task_note")
        print(f"✓ {len(props)} drafts. Approving the {target['kind']} to {target['to_name']}")

        crash_flag.touch()  # arm: the next delivery kills the process
        r = c.post(f"/api/proposals/{target['id']}/decision", json={"decision": "approve", "version": target["version"]})
        check(r.status_code == 200, f"approve failed: {r.status_code} {r.text[:200]}")

        print("… waiting for the worker to die mid-send")
        deadline = time.time() + 30
        while proc.poll() is None and time.time() < deadline:
            time.sleep(0.2)
        check(proc.poll() is not None, "the worker never crashed. Can QStash reach it? (PUBLIC_BASE_URL)")
        check(proc.returncode == KILLED, f"the worker exited with {proc.returncode}, not from our kill")
        check(not crash_flag.exists(), "the worker died, but not at the kill point")
        print(f"💥 worker (pid {first_pid}) exited with code {proc.returncode} after the provider accepted the email")

        proc = start()
        print(f"↻ worker restarted (pid {proc.pid}); waiting for QStash to retry…")
        item = None
        deadline = time.time() + 90
        while time.time() < deadline:
            items = c.get("/api/demo/outbox").json()["items"]
            item = next((o for o in items if o["proposal_id"] == target["id"]), None)
            if item and item["state"] == "sent":
                break
            time.sleep(1)
        check(item is not None and item["state"] == "sent", f"not sent: {item}")
        check(item["deliveries"] == 1, f"expected exactly one delivery, got {item['deliveries']}")
        check(item["attempts"] == 1, f"expected one attempt to deliver, got {item['attempts']}")
        audit = c.get(f"/api/runs/{target['run_id']}/trace").json()["audit"]
        actions = [a["action"] for a in audit if a["proposal_id"] == target["id"]]
        check("reconciled" in actions, f"the retry didn't reconcile with the provider: {actions}")
        check("sent" not in actions, f"the retry sent the email itself: {actions}")
        retry = c.post(f"/api/outbox/{item['idempotency_key']}/retry").json()
        check(retry["status"] == "already_sent", str(retry))
        dups = c.get("/api/demo/outbox").json()["duplicates"]
        check(dups == 0, f"{dups} duplicates")
        print(f"✓ outbox: sent · deliveries: {item['deliveries']} · attempts: {item['attempts']} · duplicates: {dups}")
        print("✓ audit: the retry found the earlier delivery (reconciled) and did not send again")
        print(f"✓ manual retry: {retry['message']}")
        print("PASS: killed mid-send, restarted, exactly one email.")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(10)


if __name__ == "__main__":
    sys.exit(main())
