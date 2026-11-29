"""Background work via QStash: at-least-once delivery with retries.

At-least-once + the idempotent outbox = exactly-once effects.
"""

from __future__ import annotations

import time
from functools import lru_cache
from typing import Any

import httpx

from opsagent.config import get_settings


@lru_cache
def _client():  # type: ignore[no-untyped-def]
    """A person is usually waiting on this call, and the sweeper re-sends whatever isn't accepted. The
    library's defaults (six tries, 600 s to read) would hang an Approve click for 30 s or more."""
    from qstash import QStash

    s = get_settings()
    client = QStash(s.qstash_token, base_url=s.qstash_url, retry={"retries": 1, "backoff": lambda _: 300})
    client.http._client.timeout = httpx.Timeout(8, connect=3)
    return client


def publish_send(idempotency_key: str, delay_s: int = 0, dedup: str = "") -> dict[str, Any]:
    """Queue a send. The first publish is deduplicated by the key alone (a double approve can't even
    enqueue twice); later ones pass their own `dedup`, or QStash would drop them as repeats."""
    s = get_settings()
    if s.queue_mode == "inline":
        if delay_s:  # nothing waits inside a request
            return {"mode": "inline", "delayed": delay_s}
        from opsagent.outbox import service

        return {"mode": "inline", "result": service.send(idempotency_key).as_dict()}
    if s.queue_mode == "manual":  # tests drive the worker themselves
        return {"mode": "manual"}
    res = _client().message.publish_json(
        url=f"{s.public_base_url}/api/worker/send",
        body={"key": idempotency_key},
        retries=s.qstash_max_retries,
        retry_delay="pow(2, retried) * 4000",  # 4s, 8s, 16s …: outlasts a dead worker's 10s lock
        deduplication_id=f"{idempotency_key}-{dedup}" if dedup else idempotency_key,
        delay=delay_s or None,
        timeout=60,
        label="send",
    )
    return {"mode": "qstash", "message_id": getattr(res, "message_id", None)}


def publish_retry(idempotency_key: str, delay_s: int, stage: str) -> dict[str, Any]:
    """A fresh delivery later, outside QStash's own short retry window (about 30 s in all)."""
    return publish_send(idempotency_key, delay_s, f"{stage}-{int(time.time() // 30)}")


def publish_run(path: str, body: dict[str, Any]) -> dict[str, Any]:
    s = get_settings()
    res = _client().message.publish_json(url=f"{s.public_base_url}{path}", body=body, retries=2, timeout=280)
    return {"message_id": getattr(res, "message_id", None)}


def verify_signature(signature: str, body: str, url: str | None = None) -> None:
    from qstash import Receiver

    s = get_settings()
    Receiver(current_signing_key=s.qstash_current_signing_key, next_signing_key=s.qstash_next_signing_key).verify(
        signature=signature, body=body, url=url
    )
