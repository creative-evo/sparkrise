"""Bounded source-backed SSE shared by generic and private endpoints."""
from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import date, datetime

from fastapi import Request
from sparkrise.common.auth.observations import observation_port, read_observation
from sparkrise.common.auth.stream_guard import StreamGuard, request_auth, session_expiry
from sparkrise.common.contracts.errors import AppError, DependencyUnavailableError, ReasonCode, ValidationError
from sparkrise.common.contracts.observations import ReplayUnavailable
from sparkrise.common.transport.sse import HEARTBEAT_SECONDS, QuotaStreamingResponse

MAX_BATCH_BYTES = 8192
POLL_SECONDS = 0.5


def _json(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError("unsupported public event value")


def frame(name: str, data: dict, cursor: str | None = None) -> str:
    return ((f"id: {cursor}\n" if cursor is not None else "") + f"event: {name}\ndata: "
            + json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=_json) + "\n\n")


def reset(reason: str) -> str:
    return frame("reset", {"schema_version": "private-reset.v1", "reason": reason})


async def stream_observation(request: Request, owner: str, identifier: str, *, conversation_id=None, turn_id=None):
    observed, scope = await read_observation(request, owner, identifier, conversation_id=conversation_id, turn_id=turn_id)
    private, binding = owner == "conversation", observed.private_binding
    if private and binding is None:
        raise DependencyUnavailableError(message="此历史记录没有可续传事件源", reason=ReasonCode.NOT_IMPLEMENTED)
    state, auth = request.app.state.sr, request_auth(request)
    guard = StreamGuard(request, scope)
    raw_cursor = request.headers.get("last-event-id")
    reset_reason = None
    if private:
        if not raw_cursor:
            raise ValidationError(message="请先读取轮次快照取得游标", reason=ReasonCode.CURSOR_EXPIRED)
        point = state.private_event_cursors.verify(raw_cursor, binding, session_expiry(auth))
        cursor = point.seq
        if point.expired:
            reset_reason = "CURSOR_EXPIRED"
    else:
        raw_cursor = raw_cursor or "0"
        if not re.fullmatch(r"0|[1-9][0-9]{0,19}", raw_cursor) or int(raw_cursor) > 2**64 - 1:
            raise ValidationError(message="事件序号无效", reason=ReasonCode.VALIDATION_FAILED)
        cursor = int(raw_cursor)
    port = observation_port(request, owner)
    quota = getattr(state, "sse_quota", None)
    if quota is None:
        raise DependencyUnavailableError(message="实时连接不可用", reason=ReasonCode.DEPENDENCY_TIMEOUT)
    lease = quota.acquire(str(auth.actor.realm), auth.actor.actor_id)

    async def generate():
        nonlocal cursor
        heartbeat, last_snapshot = time.monotonic(), None
        try:
            if reset_reason:
                yield reset(reset_reason)
                return
            while not await request.is_disconnected():
                scope_now = await guard.current_scope()
                try:
                    async with asyncio.timeout(3):
                        current = await port.read(scope_now, identifier, cursor)
                except ReplayUnavailable:
                    yield reset("GAP_DETECTED")
                    return
                if current is None or not scope_now.is_current() or current.private_binding != binding:
                    return
                watermark = int(current.snapshot.last_event_seq)
                if cursor > watermark or (cursor < watermark and cursor < current.first_event_seq - 1):
                    yield reset("HISTORY_GONE")
                    return
                if cursor < watermark and not current.events:
                    yield reset("GAP_DETECTED")
                    return
                batch, size, next_seq = [], 0, cursor
                for event in current.events:
                    seq = int(event["seq"])
                    if seq != next_seq + 1:
                        yield reset("GAP_DETECTED")
                        return
                    event_cursor = (state.private_event_cursors.issue(binding, seq, session_expiry(guard.auth))
                                    if private else str(seq))
                    encoded = frame(event["event_type"], {"run_id": current.snapshot.run_id, **event}, event_cursor)
                    event_size = len(encoded.encode("utf-8"))
                    if event_size > MAX_BATCH_BYTES:
                        yield reset("GAP_DETECTED")
                        return
                    if size + event_size > MAX_BATCH_BYTES:
                        break
                    batch.append(encoded)
                    size += event_size
                    next_seq = seq
                if private:
                    async with asyncio.timeout(3):
                        root = await port.root(scope_now, binding.conversation_id)
                    if root is None or int(root["privacy_epoch"]) != binding.privacy_epoch:
                        return
                if not scope_now.is_current():
                    continue
                if batch:
                    cursor = next_seq
                    yield "".join(batch)
                    heartbeat = time.monotonic()
                if cursor < watermark:
                    continue
                snap = current.snapshot.model_dump(mode="json")
                if snap != last_snapshot:
                    yield frame("run.snapshot", snap)
                    last_snapshot = snap
                if current.snapshot.terminal:
                    return
                if time.monotonic() - heartbeat >= HEARTBEAT_SECONDS:
                    yield ": heartbeat\n\n"
                    heartbeat = time.monotonic()
                await asyncio.sleep(POLL_SECONDS)
        except (AppError, TimeoutError, OSError):
            return
        finally:
            lease.release()

    return QuotaStreamingResponse(generate(), lease, media_type="text/event-stream", headers={
        "Cache-Control": "no-store", "X-Accel-Buffering": "no",
    })
