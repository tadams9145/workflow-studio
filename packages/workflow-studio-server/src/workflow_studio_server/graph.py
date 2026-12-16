"""Compile the validated visual definition into native LangGraph nodes and branches."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, Interrupt, RetryPolicy, StateSnapshot, interrupt
from langsmith import tracing_context

from . import finance, reviews
from .contracts import Denied, Workflow
from .runtime import SynchronousRun, WorkflowRuntime


class State(TypedDict):
    run_id: str
    outcome: str


@dataclass(frozen=True)
class Context:
    step: Callable[[str], str] = field(repr=False)
    review: Callable[[str], dict[str, str]] | None = field(default=None, repr=False)
    decide: Callable[[str, object], str] | None = field(default=None, repr=False)


class StepCallable(Protocol):
    def __call__(self, state: State, *, runtime: Runtime[Context]) -> dict[str, str]: ...


def _builder(spec: Workflow, retry_policy: RetryPolicy) -> StateGraph[State, Context, State, State]:
    builder = StateGraph(State, context_schema=Context)
    for node in spec.nodes:

        def build_step(key: str, kind: str) -> StepCallable:
            def call(state: State, *, runtime: Runtime[Context]) -> dict[str, str]:
                if kind == "review":
                    assert runtime.context.review and runtime.context.decide
                    packet = runtime.context.review(key)
                    if "outcome" in packet:
                        return {"outcome": packet["outcome"]}
                    decision = interrupt(packet)
                    return {"outcome": runtime.context.decide(key, decision)}
                return {"outcome": runtime.context.step(key)}

            return call

        builder.add_node(node.id, build_step(node.id, node.kind), retry_policy=retry_policy)
    root = next(n.id for n in spec.nodes if not any(e.target == n.id for e in spec.edges))
    builder.add_edge(START, root)
    for node in spec.nodes:
        edges = [e for e in spec.edges if e.source == node.id]
        if node.kind == "condition":
            builder.add_conditional_edges(
                node.id, lambda state: state["outcome"], {e.port: e.target for e in edges}
            )
        elif node.kind == "review":
            builder.add_conditional_edges(
                node.id,
                lambda state: state["outcome"],
                {"approved": edges[0].target, "rejected": END},
            )
        elif node.kind == "publish":
            builder.add_edge(node.id, END)
        else:
            builder.add_edge(node.id, edges[0].target)
    return builder


def execute(
    service: WorkflowRuntime, team: str, run_id: str, spec: Workflow, local: SynchronousRun
) -> None:
    # Legacy synchronous method remains compatible with SDK 0.2 callers.
    def dispatch(node_id: str) -> str:
        return service.step(team, run_id, node_id, local=local)

    builder = _builder(spec, RetryPolicy(max_attempts=1))
    with tracing_context(enabled=False):
        builder.compile().invoke(
            {"run_id": run_id, "outcome": "next"},
            config={"recursion_limit": 30, "callbacks": []},
            context=Context(step=dispatch),
        )


def _review_input(
    service: WorkflowRuntime,
    team: str,
    run: dict[str, Any],
    spec: Workflow,
    snapshot: StateSnapshot,
    writes: Sequence[tuple[str, str, Any]],
) -> Command[str] | Literal["waiting"] | None:
    """Only a decision bound to the current, single paused task can answer it."""
    saved = reviews.record(service, team, run["_review_id"])
    packet, decision = saved["packet"], saved["decision"]
    node_id = packet["node_id"]
    # ReviewRecord verifies the decision digest and reviewer independence. Check
    # current roles, the pinned type's own grant and source evidence again.
    reviews.live(service, team, run, saved)
    if decision:
        reviewer = decision["reviewer"]
        release = service.release(team, run["release_id"])
        service._type_authorize(team, reviewer, spec, service.release_pack(release), "review")
        finance.review_identity(service, team, reviewer, packet)

    invalid = Denied("checkpoint_integrity", "The saved review pause is unavailable.", 409)
    pauses = [(task, value) for task, channel, value in writes if channel == "__interrupt__"]
    answers = [(task, value) for task, channel, value in writes if channel == "__resume__"]
    if node_id in run["receipts"]:
        receipt = service.receipt(team, run["id"], run["receipts"][node_id])
        if not decision or receipt["payload"] != {
            "review_id": packet["id"],
            "packet_digest": saved["packet_digest"],
            "decision_id": decision["id"],
            "outcome": saved["status"],
        }:
            raise invalid
        # The human decision already committed. Re-entry observes its receipt.
        return None
    if node_id != run["next_node"]:
        raise invalid
    if not (pauses or answers or decision):
        return None  # Prepared packet, interrupted before the graph persisted the pause.
    if len(pauses) != 1:
        raise invalid
    task, controls = pauses[0]
    if (
        not isinstance(controls, (tuple, list))
        or len(controls) != 1
        or not isinstance(controls[0], Interrupt)
        or controls[0].value != {"review_id": packet["id"]}
        or not isinstance(controls[0].id, str)
        or not re.fullmatch("[a-f0-9]{32}", controls[0].id)
        or snapshot.next != (node_id,)
        or len(snapshot.tasks) != 1
        or snapshot.tasks[0].id != task
        or snapshot.tasks[0].interrupts != tuple(controls)
        or (answers and (not decision or answers != [(task, [decision["id"]])]))
    ):
        raise invalid
    if not decision:
        return "waiting"  # The pause committed before the worker marked the run waiting.
    return Command(resume={controls[0].id: decision["id"]})


def execute_durable(
    service: WorkflowRuntime, team: str, run_id: str, spec: Workflow, epoch: int
) -> bool:
    """Native synchronous checkpoints; committed receipts reconcile a lagging checkpoint."""
    from langchain_core.runnables import RunnableConfig

    from .checkpoints import LocalCheckpoints
    from .runtime import RetryableFixtureError

    def dispatch(node_id: str) -> str:
        return service.step(team, run_id, node_id, epoch=epoch)

    builder = _builder(
        spec,
        RetryPolicy(
            max_attempts=3,
            initial_interval=0.01,
            backoff_factor=2.0,
            jitter=False,
            retry_on=RetryableFixtureError,
        ),
    )
    saver = LocalCheckpoints(service, team, run_id, epoch)
    graph = builder.compile(checkpointer=saver)
    config: RunnableConfig = {
        "configurable": {"thread_id": run_id},
        # Sync durability waits at the end of a superstep. Use one worker for this
        # single-path graph so START's writes cannot overtake the input checkpoint.
        "max_concurrency": 1,
        "recursion_limit": 30,
        "callbacks": [],
    }
    with tracing_context(enabled=False):
        # Always address the head by thread. Supplying a checkpoint ID here would
        # request historical replay and discard the native pending-write semantics.
        existing = saver.get_tuple(config)
        run = service.assert_worker(team, run_id, epoch)
        graph_input: State | Command[str] | None = None
        if existing is None:
            if (
                run["steps"]
                or run["receipts"]
                or run.get("_review_id")
                or run["_execution"].get("dispatch")
            ):
                raise Denied(
                    "checkpoint_integrity", "The run's saved checkpoint head is missing.", 409
                )
            graph_input = {"run_id": run_id, "outcome": "next"}
        else:
            writes = existing.pending_writes or []
            if run.get("_review_id"):
                continuation = _review_input(
                    service, team, run, spec, graph.get_state(config), writes
                )
                if continuation == "waiting":
                    return True
                graph_input = continuation
            elif any(channel in ("__interrupt__", "__resume__") for _, channel, _ in writes):
                raise Denied("checkpoint_integrity", "The pause has no saved review.", 409)
            elif run["_execution"].get("dispatch"):
                state = graph.get_state(config)
                if state.next != (run["next_node"],) or state.values.get("run_id") != run_id:
                    raise Denied(
                        "checkpoint_integrity", "The pending call does not match the head.", 409
                    )
        result = graph.invoke(
            graph_input,
            config=config,
            context=Context(
                step=dispatch,
                review=lambda key: reviews.prepare(service, team, run_id, key, epoch),
                decide=lambda key, value: reviews.finish(service, team, run_id, key, epoch, value),
            ),
            durability="sync",
        )
    return bool(result.get("__interrupt__"))
