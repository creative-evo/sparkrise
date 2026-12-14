"""Private observation: root+turn+run+watermark from one committed read view."""

import re

from sparkrise.common.auth.private_events import CursorBinding
from sparkrise.common.contracts.observations import ObservedRun, ReadScope, ResourceScope, ReplayUnavailable
from sparkrise.common.db import read_snapshot
from sparkrise.common.workflow_read import location, snapshot
from sparkrise.modules.conversation.infrastructure.persistence.observation_repository import PrivateObservationRepository


PRIVATE_EVENT_NAMES = frozenset({"turn.status", "message.delta", "message.final", "citation"})
STATUS_NAMES = frozenset({"accepted", "created", "awaiting_reservation", "queued", "running", "unknown", "retrying",
                          "waiting_approval", "finalizing", "cancel_requested", "cancelled", "failed", "succeeded"})


def private_event(event: dict, binding: CursorBinding) -> dict:
    """Only registered client-visible fields leave the owner. No hidden payload."""
    name = str(event["event_type"])
    if name in {"RunStateChanged", "PrivateTurnAccepted", "PrivateTurnStatusChanged", "PrivateTurnFinalized"}:
        name = "turn.status"
    source = event.get("payload")
    if name not in PRIVATE_EVENT_NAMES or not isinstance(source, dict):
        raise ValueError("unreplayable private event")
    if source.get("turn_id", binding.turn_id) != binding.turn_id or source.get("run_id", binding.run_id) != binding.run_id:
        raise ValueError("wrong private event binding")
    data = {"turn_id": binding.turn_id, "run_id": binding.run_id}
    if name == "turn.status":
        status = source.get("status")
        if not isinstance(status, str) or status not in STATUS_NAMES:
            raise ValueError("invalid status")
        data["status"] = status
        code = source.get("failure_code")
        if isinstance(code, str) and re.fullmatch(r"E\d{4}", code):
            data["failure_code"] = code
    elif name in {"message.delta", "message.final"}:
        mid, revision = source.get("message_id"), str(source.get("message_revision", ""))
        if not isinstance(mid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,150}", mid) or not re.fullmatch(r"[1-9][0-9]{0,19}", revision):
            raise ValueError("invalid message identity")
        data.update(message_id=mid, message_revision=revision)
        if source.get("role", "assistant") not in {"user", "assistant"}:
            raise ValueError("hidden role")
        data["role"] = source.get("role", "assistant")
        for key in ("content_text", "text_delta"):
            if key in source:
                value = source[key]
                if not isinstance(value, str) or len(value.encode("utf-8")) > 131072:
                    raise ValueError("invalid message text")
                data[key] = value
        if "seq" in source:
            seq = str(source["seq"])
            if not re.fullmatch(r"(0|[1-9][0-9]{0,19})", seq):
                raise ValueError("invalid message sequence")
            data["seq"] = seq
    else:
        # Citation text/hidden context is never projected; expanding a reference
        # still uses the asset owner's current authorization endpoint.
        for key in ("resource_type", "resource_id", "version"):
            value = source.get(key)
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,150}", value):
                raise ValueError("invalid citation reference")
            data[key] = value
    return {"seq": str(event["seq"]), "event_type": name, "schema_version": event["schema_version"],
            "aggregate_revision": str(event["aggregate_revision"]), "attempt_no": event["attempt_no"],
            "occurred_at": event["occurred_at"], "data": data}


class PrivateRunObservation:
    def __init__(self, engine):
        self._engine = engine
        self._repo = PrivateObservationRepository()

    async def root(self, scope: ReadScope, conversation_id: str, *, allow_deleted: bool = False):
        async with read_snapshot(self._engine) as db:
            row = await self._repo.root(db, scope.tenant_id, scope.account_id, conversation_id)
        if row is None or not scope.allows(location(row)) or row["owner_account_id"] != scope.account_id:
            return None
        if not allow_deleted and (row["deleted_at"] is not None or row["status"] in {"deleting", "purged"}):
            return None
        return row

    async def read(self, scope: ReadScope, identifier: str, after_seq: int | None = None) -> ObservedRun | None:
        async with read_snapshot(self._engine) as db:
            turn = await self._repo.turn(db, scope.tenant_id, scope.account_id, identifier)
            if turn is None:
                root = await self._repo.root(db, scope.tenant_id, scope.account_id, identifier)
                if root is None or not scope.allows(location(root)):
                    return None
                row = {**root, "run_type": "conversation.purge", "stage": "purge", "terminal": root["purged_at"] is not None}
                return ObservedRun(ResourceScope(root["tenant_id"], root["workspace_id"], root["library_id"],
                                                 root["business_node_id"], scope.account_id), snapshot("conversation", identifier, row))
            root = await self._repo.root(db, scope.tenant_id, scope.account_id, turn["conversation_id"])
            if root is None or not scope.allows(location(root)) or root["deleted_at"] is not None or root["status"] in {"deleting", "purged"}:
                return None
            if location(turn) != location(root) or int(turn["accepted_privacy_epoch"]) != int(root["privacy_epoch"]):
                return None
            run = await self._repo.run(db, scope.tenant_id, turn["run_id"])
            turn_view = {key: turn[key] for key in ("turn_id", "conversation_id", "turn_no", "status", "failure_code", "revision", "created_at")}
            code = turn_view["failure_code"]
            turn_view["failure_code"] = code if isinstance(code, str) and re.fullmatch(r"E\d{4}", code) else None
            if run is None:
                # Legacy accepted rows have no durable run (55 F09). Metadata is
                # readable, but no signed resume cursor or fabricated event exists.
                row = {**turn, "run_type": "conversation.reply", "error_code": turn.get("failure_code")}
                return ObservedRun(location(turn), snapshot("conversation", turn["run_id"], row), turn_view=turn_view)
            expected_scope = ResourceScope(root["tenant_id"], root["workspace_id"], root["library_id"], root["business_node_id"], scope.account_id)
            if (location(run) != expected_scope or run["access_scope"] != "account_private"
                    or run["conversation_id"] != turn["conversation_id"] or run["aggregate_type"] != "conversation"
                    or run["aggregate_id"] != turn["conversation_id"]):
                return None
            binding = CursorBinding(tenant_id=scope.tenant_id, account_id=scope.account_id,
                                    conversation_id=turn["conversation_id"], turn_id=turn["turn_id"],
                                    run_id=turn["run_id"], privacy_epoch=int(root["privacy_epoch"]))
            events, first = (), 1
            if after_seq is not None:
                first, raw = await self._repo.events(db, scope.tenant_id, turn["run_id"], after_seq, int(run["last_event_seq"]))
                # Unknown event schemas cannot be reinterpreted as success/body.
                try:
                    events = tuple(private_event(event, binding) for event in raw)
                except (ValueError, KeyError, TypeError):
                    raise ReplayUnavailable("private event unavailable") from None
            turn_view["status"] = run["status"]
            return ObservedRun(expected_scope, snapshot("conversation", turn["run_id"], run), events,
                               binding, first, turn_view)
