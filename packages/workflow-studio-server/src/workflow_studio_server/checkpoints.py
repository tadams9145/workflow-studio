"""Bounded JSON storage for the installed native LangGraph checkpoint interface.

Only this compiler's sequential scalar channels are supported. No pickle, object
revivers, public checkpoint editing, time travel, or caller-selected thread IDs.
History walks the one signed parent chain in pages of at most 50. There is no
unscoped store listing: even list(None) is bound to this run and worker epoch.
Only sync invoke, the root namespace and JSON metadata are supported. The
compiler uses no delta channels or forks. Never revive user-selected types.

https://docs.langchain.com/oss/python/langgraph/checkpointers#build-a-custom-checkpointer
https://reference.langchain.com/python/langgraph/checkpoints/#custom-checkpoint-savers
"""

import json
import re
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.types import Interrupt

from . import checkpoint_lifecycle
from .contracts import Denied, encoded
from .interfaces.storage import PAGE_SIZE

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime


class LocalCheckpoints(BaseCheckpointSaver[int]):
    def __init__(self, service: "WorkflowRuntime", team: str, run_id: str, epoch: int):
        super().__init__()
        self.service, self.team, self.run_id, self.epoch = service, team, run_id, epoch

    def _check(self, config: RunnableConfig) -> dict[str, Any]:
        options = config.get("configurable", {})
        if options.get("thread_id") != self.run_id or options.get("checkpoint_ns", "") != "":
            raise Denied("checkpoint_scope", "The checkpoint does not belong to this run.", 403)
        run = self.service.assert_worker(self.team, self.run_id, self.epoch)
        if not self.service.store.lease.held or (
            run["status"] != "running"
            and (self.team, self.run_id) not in self.service._checkpoint_flushes
        ):
            raise Denied("worker_fenced", "This worker no longer owns the run.", 409)
        checkpoint_lifecycle.require_compatible(run["_execution"])
        return run

    def _config(self, checkpoint_id: str) -> RunnableConfig:
        return {
            "configurable": {
                "thread_id": self.run_id,
                "checkpoint_ns": "",
                "checkpoint_id": checkpoint_id,
            }
        }

    @staticmethod
    def _id(value: Any) -> str:
        if not isinstance(value, str) or not value or len(value) > 128 or "." in value:
            raise Denied("checkpoint_integrity", "The checkpoint ID is invalid.", 409)
        return value

    def _record(self, checkpoint_id: str, release_digest: str) -> dict[str, Any]:
        record = self.service.store.get_checkpoint(self.team, self.run_id, checkpoint_id)
        if (
            record is None
            or record.get("run_id") != self.run_id
            or record.get("release_digest") != release_digest
            or not isinstance(record.get("checkpoint"), dict)
            or record["checkpoint"].get("id") != checkpoint_id
            or not isinstance(record.get("metadata"), dict)
            or not isinstance(record.get("writes"), list)
            or "parent" not in record
        ):
            raise Denied("checkpoint_integrity", "The checkpoint failed run verification.", 409)
        if record["parent"] is not None and self._id(record["parent"]) == checkpoint_id:
            raise Denied("checkpoint_integrity", "The checkpoint parent is invalid.", 409)
        return record

    @staticmethod
    def _limit(body: Any) -> str:
        try:
            text = encoded(body)
        except (TypeError, ValueError, RecursionError):
            raise Denied("checkpoint_integrity", "Invalid checkpoint data.", 409) from None
        if len(text.encode()) > 65536:
            raise Denied("checkpoint_limit", "The local checkpoint limit was exceeded.")
        return text

    @staticmethod
    def _metadata(metadata: dict[str, Any]) -> CheckpointMetadata:
        # JSON encodes native counter pairs as arrays. Restore the pinned tuple shape.
        if "counters_since_delta_snapshot" in metadata:
            counters = metadata["counters_since_delta_snapshot"]
            if not isinstance(counters, dict) or any(
                not isinstance(key, str)
                or not isinstance(pair, (tuple, list))
                or len(pair) != 2
                or any(type(n) is not int or n < 0 for n in pair)
                for key, pair in counters.items()
            ):
                raise Denied("checkpoint_integrity", "Invalid checkpoint counters.", 409)
            metadata = {
                **metadata,
                "counters_since_delta_snapshot": {
                    key: tuple(pair) for key, pair in counters.items()
                },
            }
        return cast(CheckpointMetadata, metadata)

    def _store_checkpoint(self, checkpoint_id: str, record: dict[str, Any]) -> None:
        # JSON round-trip detaches mutable framework values without serializer hooks.
        clean = json.loads(self._limit(record))
        self.service.store.put_checkpoint(self.team, self.run_id, checkpoint_id, clean)

    def _store_head(self, checkpoint_id: str) -> None:
        head = {"id": checkpoint_id}
        self._limit(head)
        self.service.put("checkpoint_head", self.run_id, self.team, head)

    def _head(self, run: dict[str, Any]) -> str | None:
        head = self.service.get("checkpoint_head", self.run_id, self.team, required=False)
        if head is not None:
            return self._id(head.get("id"))
        if run["_execution"]["node_attempts"] or self.service.store.keys(
            "checkpoint", self.team, limit=1, prefix=f"{self.run_id}."
        ):
            raise Denied("checkpoint_integrity", "The run's saved checkpoint head is missing.", 409)
        return None

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        with self.service.lock:
            run = self._check(config)
            checkpoint_id = config.get("configurable", {}).get("checkpoint_id")
            if checkpoint_id is None:
                checkpoint_id = self._head(run)
                if checkpoint_id is None:
                    return None
            checkpoint_id = self._id(checkpoint_id)
            record = self._record(checkpoint_id, run["release_digest"])
            pending = sorted(record["writes"], key=lambda w: (w["path"], w["task"], w["index"]))
            return CheckpointTuple(
                config=self._config(checkpoint_id),
                checkpoint=cast(Checkpoint, record["checkpoint"]),
                metadata=self._metadata(record["metadata"]),
                parent_config=self._config(record["parent"]) if record["parent"] else None,
                pending_writes=[
                    (
                        w["task"],
                        w["channel"],
                        tuple(Interrupt(id=i["id"], value=i["value"]) for i in w["value"])
                        if w["channel"] == "__interrupt__"
                        else w["value"],
                    )
                    for w in pending
                ],
            )

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        """Read an exclusive cursor or the current head. Never hold a lock across yield."""
        if config is None:
            config = {"configurable": {"thread_id": self.run_id}}
        with self.service.lock:
            self._check(config)
            if before is not None:
                self._check(before)
        remaining = PAGE_SIZE if limit is None else limit
        if type(remaining) is not int or not 0 <= remaining <= PAGE_SIZE:
            raise Denied("checkpoint_limit", "Choose at most one page of checkpoints.")
        if not remaining:
            return
        exact = config["configurable"].get("checkpoint_id")
        if exact is not None:
            self._id(exact)
        boundary = self._id(before["configurable"].get("checkpoint_id")) if before else None
        # A scoped cursor and an exact selector must be on the signed chain. UUID order
        # is only process-local. Follow the head's ancestry, including across takeovers.
        config = {"configurable": {"thread_id": self.run_id}}
        seen: set[str] = set()
        for _ in range(2 * PAGE_SIZE):
            item = self.get_tuple(config)
            if item is None:
                break
            key = item.checkpoint["id"]
            if key in seen:
                raise Denied("checkpoint_integrity", "Checkpoint history contains a cycle.", 409)
            seen.add(key)
            if boundary is not None:
                if key == boundary:
                    boundary = None
                    if exact in seen:
                        return
            elif exact is None or key == exact:
                if not filter or all(item.metadata.get(k) == v for k, v in filter.items()):
                    yield item
                    remaining -= 1
                if not remaining or exact is not None:
                    return
            if item.parent_config is None:
                break
            config = item.parent_config
        else:
            raise Denied("checkpoint_limit", "The checkpoint history scan limit was exceeded.")
        if boundary is not None or exact is not None:
            raise Denied("checkpoint_integrity", "The checkpoint is outside this history.", 409)

    def delete_thread(self, thread_id: str) -> None:
        if thread_id != self.run_id:
            raise Denied("checkpoint_scope", "The checkpoint does not belong to this run.", 403)
        checkpoint_lifecycle.delete(self.service, self.team, self.run_id, self.epoch)

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        with self.service.lock:
            run = self._check(config)
            checkpoint_id = self._id(checkpoint["id"])
            parent = config.get("configurable", {}).get("checkpoint_id")
            if parent is not None and self._id(parent) == checkpoint_id:
                raise Denied("checkpoint_integrity", "The checkpoint parent is invalid.", 409)
            record = {
                "run_id": self.run_id,
                "release_digest": run["release_digest"],
                "checkpoint": checkpoint,
                # Keep the entire native metadata argument. Config includes private context.
                "metadata": self._metadata(dict(metadata)),
                "parent": parent,
                "writes": [],
            }
            with self.service.store.write():
                existing = self.service.store.get_checkpoint(self.team, self.run_id, checkpoint_id)
                if existing is not None:
                    if self._limit({**existing, "writes": []}) != self._limit(record):
                        raise Denied("checkpoint_integrity", "A saved checkpoint changed.", 409)
                    return self._config(checkpoint_id)
                if self._head(run) != parent:
                    raise Denied("checkpoint_integrity", "The checkpoint parent is stale.", 409)
                if parent is not None:
                    # Verify the signed record as well as the head pointer. A new writer's
                    # UUID clock can be earlier than its predecessor's.
                    self._record(parent, run["release_digest"])
                self._store_checkpoint(checkpoint_id, record)
                self._store_head(checkpoint_id)
            self.service._boundary("checkpoint_saved", self.run_id)
            return self._config(checkpoint["id"])

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        with self.service.lock:
            run = self._check(config)
            checkpoint_id = self._id(config["configurable"].get("checkpoint_id"))
            record = self._record(checkpoint_id, run["release_digest"])
            slots = {(w["task"], w["index"]): w for w in record["writes"]}
            for index, (channel, value) in enumerate(writes):
                # Never persist raw exception text. Controls carry opaque references only.
                if channel == "__error__":
                    continue
                if channel == "__interrupt__":
                    if (
                        not isinstance(value, (list, tuple))
                        or len(value) != 1
                        or not isinstance(value[0], Interrupt)
                        or not isinstance(value[0].id, str)
                        or not re.fullmatch(r"[a-f0-9]{32}", value[0].id)
                        or type(value[0].value) is not dict
                        or set(value[0].value) != {"review_id"}
                        or not isinstance(value[0].value["review_id"], str)
                        or not re.fullmatch(r"rev_[a-f0-9]{24}", value[0].value["review_id"])
                    ):
                        raise Denied("checkpoint_integrity", "Invalid review pause control.", 409)
                    value = [{"id": value[0].id, "value": value[0].value}]
                if channel == "__resume__":
                    if (
                        not isinstance(value, list)
                        or len(value) != 1
                        or not isinstance(value[0], str)
                        or not re.fullmatch(r"dec_[a-f0-9]{24}", value[0])
                    ):
                        raise Denied(
                            "checkpoint_integrity", "Invalid review continuation control.", 409
                        )
                idx = WRITES_IDX_MAP.get(channel, index)
                # Normal writes are first-win. Native negative control slots are upserts.
                if idx >= 0 and (task_id, idx) in slots:
                    continue
                slots[task_id, idx] = {
                    "task": task_id,
                    "index": idx,
                    "channel": channel,
                    "value": value,
                    "path": task_path,
                }
            record["writes"] = list(slots.values())
            with self.service.store.write():
                self._store_checkpoint(checkpoint_id, record)
            for channel, _ in writes:
                if channel == "__interrupt__":
                    self.service._boundary("review_interrupt_saved", self.run_id)
                elif channel == "__resume__":
                    self.service._boundary("review_resume_saved", self.run_id)
