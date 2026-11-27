from __future__ import annotations

import json
import logging
import time
from collections import defaultdict
from functools import lru_cache
from threading import Condition
from typing import Any, Dict, List, Protocol, Tuple

import redis

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


def task_stream_key(task_id: str) -> str:
    return f"dp:task:events:{task_id}"


class TaskEventBus(Protocol):
    """Incremental background task progress event bus (D-05 / P1-07)."""

    def publish(self, task_id: str, event: Dict[str, Any]) -> str: ...

    def read_events(
        self,
        task_id: str,
        last_id: str = "0-0",
        block_ms: int = 1000,
        count: int = 50,
    ) -> List[Tuple[str, Dict[str, Any]]]: ...

    def clear(self, task_id: str) -> None: ...


class RedisStreamTaskEventBus:
    """Redis Streams-backed progress bus with maxlen capping and TTL."""

    def __init__(self, redis_url: str, stream_ttl_seconds: int = 86400) -> None:
        self._stream_ttl_seconds = max(60, stream_ttl_seconds)
        self._client = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=1.0,
            socket_timeout=5.0,
        )

    def ping(self) -> bool:
        return bool(self._client.ping())

    def publish(self, task_id: str, event: Dict[str, Any]) -> str:
        key = task_stream_key(task_id)
        entry_id = str(
            self._client.xadd(
                key,
                {"payload": json.dumps(event, ensure_ascii=False)},
                maxlen=500,
                approximate=True,
            )
        )
        self._client.expire(key, self._stream_ttl_seconds)
        return entry_id

    def read_events(
        self,
        task_id: str,
        last_id: str = "0-0",
        block_ms: int = 1000,
        count: int = 50,
    ) -> List[Tuple[str, Dict[str, Any]]]:
        key = task_stream_key(task_id)
        cursor = last_id or "0-0"
        rows = self._client.xread({key: cursor}, count=count, block=max(1, block_ms))
        if not rows:
            return []
        events: List[Tuple[str, Dict[str, Any]]] = []
        for _stream_name, entries in rows:
            for entry_id, fields in entries:
                raw_payload = fields.get("payload", "{}")
                try:
                    parsed = json.loads(raw_payload)
                except json.JSONDecodeError:
                    parsed = {"raw": raw_payload}
                events.append((str(entry_id), parsed))
        return events

    def clear(self, task_id: str) -> None:
        self._client.delete(task_stream_key(task_id))


class InMemoryTaskEventBus:
    """Thread-safe in-memory task event stream double for deterministic unit/SSE tests."""

    def __init__(self) -> None:
        self._cond = Condition()
        self._streams: Dict[str, List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)

    @staticmethod
    def _parse_seq(last_id: str) -> int:
        if not last_id or last_id == "0-0":
            return 0
        head = last_id.split("-", 1)[0]
        try:
            return max(0, int(head))
        except ValueError:
            return 0

    def publish(self, task_id: str, event: Dict[str, Any]) -> str:
        with self._cond:
            bucket = self._streams[task_id]
            seq = len(bucket) + 1
            entry_id = f"{seq}-0"
            bucket.append((entry_id, dict(event)))
            self._cond.notify_all()
            return entry_id

    def read_events(
        self,
        task_id: str,
        last_id: str = "0-0",
        block_ms: int = 1000,
        count: int = 50,
    ) -> List[Tuple[str, Dict[str, Any]]]:
        after_seq = self._parse_seq(last_id)
        deadline = time.monotonic() + (max(0, block_ms) / 1000.0)
        with self._cond:
            while True:
                bucket = self._streams.get(task_id, [])
                if len(bucket) > after_seq:
                    return list(bucket[after_seq : after_seq + count])
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                self._cond.wait(timeout=remaining)

    def clear(self, task_id: str) -> None:
        with self._cond:
            self._streams.pop(task_id, None)
            self._cond.notify_all()


def build_task_event_bus(settings: Settings) -> TaskEventBus:
    backend = settings.task_event_bus_backend.lower()
    if backend == "memory":
        return InMemoryTaskEventBus()
    if backend == "redis":
        return RedisStreamTaskEventBus(
            settings.redis_url,
            stream_ttl_seconds=settings.task_stream_ttl_seconds,
        )
    try:
        candidate = RedisStreamTaskEventBus(
            settings.redis_url,
            stream_ttl_seconds=settings.task_stream_ttl_seconds,
        )
        candidate.ping()
        return candidate
    except (redis.RedisError, OSError):
        logger.debug("Redis unavailable for task event bus; using InMemoryTaskEventBus.")
        return InMemoryTaskEventBus()


@lru_cache(maxsize=1)
def _default_task_event_bus() -> TaskEventBus:
    return build_task_event_bus(get_settings())


def get_task_event_bus() -> TaskEventBus:
    return _default_task_event_bus()
