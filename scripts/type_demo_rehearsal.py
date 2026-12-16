"""Rehearse the governed journey of certified types against local, foreground Studios.

Usage: python scripts/type_demo_rehearsal.py --evidence .demo-tmp/<new directory> \
    --artifacts <output of scripts/build_sdk.py> --wheelhouse <folder of local wheels> \
    [--type <certified type ID>] [--port 8787]

One foreground process. It runs the type's starter from a clean folder, starts the Studio on
a new synthetic workspace, drives the screens in a headless browser as each role, runs the
exported worker against the activated version, stops the Studio and confirms the port is
closed. The access codes stay in memory, and no step is given the store key.

Supported shape. The type must fit all of this, or the rehearsal refuses to start:
  1. This Studio offers the type, and the type reserves no workflow ID.
  2. The SDK ships a starter with the same name as the type's ID.
  3. Every workflow ID the rehearsal derives from the type's ID is a valid workflow ID.
  4. The type has exactly one review block and one save block, at most one rule block and
     at most one AI draft block, and one of its accepted graphs holds every optional block.
  5. Its request form has at least one field. Its example cases include an approval and a
     return that keep form values and change at least one form field from its default.
  6. The rehearsal uses three of those examples: the first such approval, the first such
     return and, for the request it leaves waiting, the last such approval. Only these three
     are sampled for time: the request each builds was the same at five moments over six
     years. That is a sample, not a proof that the request never depends on the time.
  7. Each of those three states at least one expected value, and every value it states is a
     top-level field of the review packet that the review block shows and the save block
     saves. They need not state what the rule recommends: that is read from each run's
     own rule receipt.
  8. In every accepted graph that holds the rule block, the block pins the newest version
     of its rule that the type ships.
A type with no rule block or no AI draft block still fits. The steps that need one are then
reported as not applicable and are never counted as passed.
Repeat --type to exercise multiple types sequentially on the same port. Each type starts
with a clean Studio and writes its own subdirectory under the requested evidence directory.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager, redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

SCRATCH = ROOT / ".demo-tmp"
DEFAULT_TYPE = "supplier-onboarding"
SUPPORTED_SHAPE = (__doc__ or "").split("\n\n")[-1]
# The roles the screens sign in as. The start-up helper waits for exactly these.
ROLES = ("developer", "analyst", "release-owner", "requester", "reviewer", "rule-owner")
# The roles the exported worker's part signs in as. A part is sent no other role's code.
WORKER_ROLES = ("developer", "reviewer")
# The moments at which each chosen example case's request is built, to sample whether it
# depends on the time. The first is the one the rehearsal's expected requests are built at.
MOMENTS = (
    "2026-01-01T00:00:00+00:00",
    "2026-06-01T12:00:00+00:00",
    "2027-02-28T23:59:59+00:00",
    "2028-02-29T12:00:00+00:00",
    "2031-12-31T23:59:59+00:00",
)
SCREENS = "studio-ui/tests/type-rehearsal.browser.mjs"
# Every step of the journey, in order: its key, its name and what the type must have for it.
# The whole list must be reported, by number and name, for the rehearsal to pass.
JOURNEY: tuple[tuple[str, str, str | None], ...] = (
    ("starter", "The type's starter runs from a clean folder with local wheels only", None),
    ("build", "An analyst builds a separately named workflow of the type in the browser", None),
    ("draft_refused", "AI text wired to the saved result is refused", "draft"),
    ("review_required", "A workflow with its review removed is refused", None),
    ("uncertified", "An analyst cannot save a workflow that is not a certified type", None),
    (
        "rehearse",
        "The analyst cannot confirm or submit before the gate is met, then rehearses an "
        "approval and a return, confirms the summary the Studio holds and submits, and has "
        "no way to activate",
        None,
    ),
    (
        "rule",
        "A rule's author lacks the right to approve it, a workflow that uses the unapproved "
        "version is refused at submission, and a second person then approves it",
        "rule",
    ),
    (
        "activate",
        "A different person, the release owner, is shown the stored evidence and activates "
        "that exact version in the Studio",
        None,
    ),
    (
        "approved",
        "A request is approved: the requester submits it and sees its status, a reviewer "
        "reads the packet and decides, and the run list and run details show the outcome",
        None,
    ),
    (
        "returned",
        "A request is returned: the requester submits it and sees its status, a reviewer "
        "reads the packet and decides, and the run list and run details show the outcome",
        None,
    ),
    (
        "deadline",
        "A requester and a reviewer see the whole time by which a request must be decided",
        None,
    ),
    (
        "draft_labelled",
        "A reviewer sees the scripted model's text labelled as an AI draft, and the saved "
        "result leaves it out",
        "draft",
    ),
    (
        "suspend",
        "A release owner suspends the active version: a new request is refused, a reviewer "
        "is refused before deciding and told why, and past runs stay readable",
        None,
    ),
    (
        "restore",
        "The release owner restores and activates the version again, and the waiting "
        "request is decided",
        None,
    ),
    ("download", "A developer downloads the active version's Python project", None),
    ("worker", "The exported worker receives the approved result once", None),
)
_LOOPBACK = re.compile(r"http://127\.0\.0\.1:[1-9][0-9]{3,4}")
_OFFLINE = {
    "UV_LINK_MODE": "copy",
    "UV_NO_CONFIG": "1",
    "UV_OFFLINE": "1",
    "UV_PYTHON_DOWNLOADS": "never",
    "LANGCHAIN_TRACING_V2": "false",
    "LANGSMITH_TRACING": "false",
    "NO_PROXY": "127.0.0.1",
}

from pricing_demo_rehearsal import FixtureStartup as _FixtureStartup  # noqa: E402
from pricing_demo_rehearsal import run_command  # noqa: E402


class FixtureStartup(_FixtureStartup):
    """Waits for the access code of every role this rehearsal signs in as, the rule owner too."""

    def __init__(self) -> None:
        super().__init__(ROLES)


class RehearsalError(Exception):
    """The rehearsal cannot go on, for the reason given."""


# The shape of a type the rehearsal supports -----------------------------------------------


def _roles(pack: Any, kind: str) -> list[Any]:
    return [role for role in pack.descriptor.roles if role.kind == kind]


def _full_graph(pack: Any) -> Any | None:
    """The accepted graph that holds every optional block, if the type has one."""
    wanted = {role.node for role in pack.descriptor.roles}
    for graph in pack.descriptor.templates():
        if {node.id for node in graph.nodes} == wanted:
            return graph
    return None


def _form_cases(pack: Any, action: str) -> list[Any]:
    return [case for case in pack.cases if case.action == action and case.form is not None]


def examples(pack: Any) -> dict[str, Any] | None:
    """The three example cases the rehearsal uses, or None when the type has not got them.

    Each keeps form values and changes at least one form field from the form's default, so
    that a form which sent only its defaults would not send what the example asks for.
    """
    from workflow_studio_server import type_packs

    defaults = {item.name: item.default for item in pack.form}

    def usable(action: str) -> list[Any]:
        found = []
        for case in _form_cases(pack, action):
            try:
                changed = type_packs.form_values(pack, case.form) != defaults
            except ValueError:
                changed = False
            if changed:
                found.append(case)
        return found

    approvals, returns = usable("approve"), usable("reject")
    if not approvals or not returns:
        return None
    return {"approval": approvals[0], "returned": returns[0], "waiting": approvals[-1]}


def derived_ids(type_id: str) -> dict[str, str]:
    """Every workflow ID the rehearsal makes from the type's ID."""
    main = f"rehearsal-{type_id}"
    return {
        "main": main,
        "draft_saved": f"{main}-draft-saved",
        "no_review": f"{main}-no-review",
        "new_rule": f"{main}-new-rule",
        "plain": f"{main}-plain",
        "plain_analyst": f"{main}-plain-analyst",
    }


def shape_problems(pack: Any, starters: Any) -> list[str]:
    """Why this type cannot be rehearsed, one line for each part of the shape it does not fit."""
    from pydantic import TypeAdapter, ValidationError
    from workflow_studio_sdk.contracts import Name
    from workflow_studio_server import type_packs

    kind = pack.descriptor
    problems = []
    if kind.workflow_id is not None:
        problems.append(
            "The type reserves one workflow ID, so no separately named workflow of it can be "
            "built. Rehearse it with its own script."
        )
    if kind.id not in starters:
        problems.append("The SDK ships no starter with the same name as the type's ID.")
    for workflow_id in derived_ids(kind.id).values():
        try:
            TypeAdapter(Name).validate_python(workflow_id)
        except ValidationError:
            problems.append(
                f"The type's ID is too long: the rehearsal would need the workflow ID "
                f"{workflow_id}, which is not a valid workflow ID."
            )
            break
    reviews, saves = _roles(pack, "review"), _roles(pack, "publish")
    rules = _roles(pack, "logic")
    drafts = [role for role in kind.roles if role.ai_draft]
    if len(reviews) != 1 or len(saves) != 1:
        problems.append("The type must have exactly one review block and one save block.")
    if len(rules) > 1 or len(drafts) > 1:
        problems.append("The type may have at most one rule block and one AI draft block.")
    graph = _full_graph(pack)
    if graph is None:
        problems.append("None of the type's accepted graphs holds every optional block.")
    if not pack.form:
        problems.append("The type's request form has no fields.")
    if not _form_cases(pack, "approve") or not _form_cases(pack, "reject"):
        problems.append(
            "The type's example cases must include an approval and a return that keep form values."
        )
    if problems:
        return problems
    used = examples(pack)
    if used is None:
        return [
            "The type's example cases must include an approval and a return that change at "
            "least one form field from the form's default."
        ]
    assert graph is not None
    nodes = {node.id: node for node in graph.nodes}
    shown, saved = nodes[reviews[0].node].bindings, nodes[saves[0].node].bindings
    observed = {item.name: item for item in pack.observed}
    for case in {case.name: case for case in used.values()}.values():
        try:
            built = [type_packs.build(pack, case, moment) for moment in MOMENTS]
        except (ValueError, KeyError, TypeError):
            problems.append(f"The example case {case.name} builds no request.")
            continue
        if any(request != built[0] for request in built):
            problems.append(
                f"The request the example case {case.name} builds depends on the time it is built."
            )
        if not case.expected:
            problems.append(f"The example case {case.name} states no expected value.")
        for name in case.expected:
            path = observed[name].path
            if len(path) != 1 or path[0] not in shown or path[0] not in saved:
                problems.append(
                    f"The expected value {name} of the example case {case.name} is not a "
                    "top-level field that the review block shows and the save block saves."
                )
    if rules:
        newest = {
            rule.id: max(other.version for other in pack.rules if other.id == rule.id)
            for rule in pack.rules
        }
        for accepted in kind.templates():
            # An optional rule block is absent from some accepted graphs. Those pin nothing.
            blocks = [node for node in accepted.nodes if node.id == rules[0].node]
            if blocks and (
                blocks[0].logic is None or newest.get(blocks[0].logic.id) != blocks[0].logic.version
            ):
                problems.append(
                    "A rule block does not pin the newest version of its rule that the type ships."
                )
                break
    return problems


def applicable(pack: Any) -> dict[str, bool]:
    """Which of the optional parts of the journey apply to this type."""
    return {
        "draft": any(role.ai_draft for role in pack.descriptor.roles),
        "rule": bool(_roles(pack, "logic")),
    }


def plan(pack: Any) -> dict[str, Any]:
    """What the browser part needs to know beyond what the Studio tells it."""
    from workflow_studio_server import type_packs

    used = examples(pack)
    assert used is not None
    observed = {item.name: item.path[0] for item in pack.observed}

    def request(case: Any) -> dict[str, Any]:
        inputs = type_packs.build(pack, case, MOMENTS[0])
        item = {
            "name": case.name,
            "form": type_packs.form_values(pack, case.form),
            "inputs": inputs,
            "expected": {observed[name]: value for name, value in case.expected.items()},
        }
        if pack.expected_outputs is not None:
            # The type's own answer key, which does not run its rule: the browser part holds
            # the receipt, the packet and the saved result to it.
            item["outputs"] = pack.expected_outputs(inputs)
        return item

    return {
        "type": pack.descriptor.id,
        "pin": pack.descriptor.pin().model_dump(mode="json"),
        "applicable": applicable(pack),
        "workflow_ids": derived_ids(pack.descriptor.id),
        "approval": request(used["approval"]),
        "returned": request(used["returned"]),
        "waiting": request(used["waiting"]),
        "steps": [
            {"number": number, "key": key, "name": name}
            for number, (key, name, _) in enumerate(JOURNEY, start=1)
            if key not in ("starter", "worker")
        ],
    }


def fitting_pack(type_id: str) -> Any:
    """The pack of a type the rehearsal can run for. Raises RehearsalError for any other."""
    from workflow_studio_sdk import starter
    from workflow_studio_server import type_packs

    # A type is named by ID, which picks its default version (version 1 of the pricing review).
    offered = {
        type_id: type_packs.get(type_id)
        for type_id in {pack.descriptor.id for pack in type_packs.packs()}
    }
    if type_id not in offered:
        raise RehearsalError(
            f"This Studio offers no such type. Choose one of: {', '.join(sorted(offered))}."
        )
    unfit = shape_problems(offered[type_id], starter.TEMPLATES)
    if unfit:
        raise RehearsalError(
            "This type does not have the shape the rehearsal supports, so nothing was run.\n- "
            + "\n- ".join(unfit)
        )
    return offered[type_id]


# Steps ------------------------------------------------------------------------------------


def evidence_problem(evidence: Path, scratch: Path = SCRATCH) -> str | None:
    """Why this evidence folder cannot be used, or None."""
    if scratch not in evidence.parents:
        return "Use a new evidence directory under .demo-tmp."
    if evidence.exists() or evidence.is_symlink():
        return "Choose a new evidence directory. This one already exists."
    return None


def _loaded(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _own_result(path: Path, number: int, key: str, status: Any) -> bool:
    """True for a result file that says it is this step's, and that the step ended this way."""
    report = _loaded(path)
    if not isinstance(report, dict) or (report.get("step"), report.get("key")) != (number, key):
        return False
    if key in ("starter", "worker"):
        ended = "passed" if report.get("passed") is True and report.get("problems") == [] else None
        return status == ended
    return report.get("status") == status


def _picture(path: Path) -> bool:
    """True for a PNG that starts with a header giving a width and a height, holds picture data
    that can be read and has at least one byte for every row, and ends as a PNG ends."""
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return False
    at = 8
    chunks: list[tuple[bytes, bytes]] = []
    while at + 12 <= len(data):
        (length,) = struct.unpack(">I", data[at : at + 4])
        if at + 12 + length > len(data):
            return False
        chunks.append((data[at + 4 : at + 8], data[at + 8 : at + 8 + length]))
        at += 12 + length
    if at != len(data) or len(chunks) < 3:
        return False
    if chunks[0][0] != b"IHDR" or len(chunks[0][1]) != 13 or chunks[-1][0] != b"IEND":
        return False
    width, height = struct.unpack(">II", chunks[0][1][:8])
    drawn = b"".join(body for kind, body in chunks if kind == b"IDAT")
    if width <= 0 or height <= 0 or not drawn:
        return False
    try:
        rows = zlib.decompress(drawn)
    except zlib.error:
        return False
    # Every row of a picture begins with one byte that says how the row is stored.
    return len(rows) >= height


def _right_kind(path: Path) -> bool:
    """True for a non-empty file that is what its name says: a picture, a document or an archive."""
    if not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
        return False
    if path.suffix == ".png":
        return _picture(path)
    if path.suffix == ".json":
        return _loaded(path) is not None
    if path.suffix == ".zip":
        return zipfile.is_zipfile(path)
    return False


_RUN_FILES: tuple[str | tuple[str, str], ...] = (
    "result.json",
    "request-awaiting-review.png",
    "review-packet.png",
    "decision-recorded.png",
    "request-outcome.png",
    "run-details.png",
    ("run-rule-receipt.png", "rule"),
    "run.json",
)
# Every file each step keeps, by the name after its "stepNN-" prefix. The first is the step's
# own result file. A name paired with a part of the type is kept only when the type has it.
# This table, and not what the browser part reports, says which files must be on disk.
INVENTORY: dict[str, tuple[str | tuple[str, str], ...]] = {
    "starter": ("starter.json",),
    "build": ("result.json", "builder.png", "draft.json"),
    "draft_refused": ("result.json", "draft-saved.png", "refused-draft.json"),
    "review_required": ("result.json", "no-review.png", "refused-draft.json"),
    "uncertified": ("result.json", "new-workflow-dialog.png", "read-only.png"),
    "rehearse": (
        "result.json",
        "cases-failing.png",
        "cases-passed.png",
        "submitted.png",
        "gate.json",
        "submitted-version.json",
    ),
    "rule": (
        "result.json",
        "author-cannot-approve.png",
        "second-person-approves.png",
        "rule-approval.json",
    ),
    "activate": ("result.json", "evidence.png", "active.png", "activated-version.json"),
    "approved": _RUN_FILES,
    "returned": _RUN_FILES,
    "deadline": ("result.json", "requester-deadline.png", "reviewer-deadline.png", "deadline.json"),
    "draft_labelled": ("result.json", "draft-in-packet.png", "draft-left-out.png", "draft.json"),
    "suspend": (
        "result.json",
        "suspended.png",
        "new-request-refused.png",
        "reviewer-refused.png",
        "request-on-hold.png",
        "past-run-approved.png",
        ("past-run-approved-rule-receipt.png", "rule"),
        "past-run-returned.png",
        ("past-run-returned-rule-receipt.png", "rule"),
        "suspension.json",
    ),
    "restore": (
        "result.json",
        "restored.png",
        "active-again.png",
        "decided-after-restore.png",
        "approved-after-restore.png",
    ),
    "download": ("result.json", "integration.png", "project.zip"),
    "worker": ("worker.json",),
}


def inventory(key: str, number: int, applies: dict[str, bool], status: Any = "passed") -> list[str]:
    """The files a step must have kept: all of its inventory, or its result file alone when
    the type has no part for the step."""
    names = [
        item if isinstance(item, str) else item[0]
        for item in INVENTORY[key]
        if isinstance(item, str) or applies[item[1]]
    ]
    if status == "not_applicable":
        names = names[:1]
    return [f"step{number:02d}-{name}" for name in names]


def journey_problems(
    steps: list[dict[str, Any]], evidence: Path, applies: dict[str, bool]
) -> list[str]:
    """One line for each way the reported steps fall short of the whole journey.

    Every step must be there, under its own number and name. The files it must have kept
    are the step's inventory, whatever the step itself reports. Each must be on disk and be a
    non-empty file of the kind its name says, and the first must be the step's own result
    file, which carries its number and key and says how it ended. A step the type has no
    part for must say so, and no other step may.
    """
    problems = []
    for number, (key, name, needs) in enumerate(JOURNEY, start=1):
        step = steps[number - 1] if number <= len(steps) else None
        if not isinstance(step, dict) or (
            step.get("number"),
            step.get("key"),
            step.get("name"),
        ) != (number, key, name):
            problems.append(f"Step {number} is missing or out of place: {name}")
            continue
        wanted = "not_applicable" if needs and not applies[needs] else "passed"
        status = step.get("status")
        if status == "failed":
            problems.append(f"Step {number} failed: {name}")
        elif status != wanted:
            problems.append(f"Step {number} was reported as {status}, not {wanted}: {name}")
        files = inventory(key, number, applies, wanted)
        missing = [item for item in files if not _right_kind(evidence / item)]
        if missing:
            problems.append(
                f"Step {number} did not keep {', '.join(missing)} as a file of its kind: {name}"
            )
        elif not _own_result(evidence / files[0], number, key, status):
            problems.append(f"Step {number} has no result file of its own: {name}")
    if len(steps) > len(JOURNEY):
        problems.append("More steps were reported than the journey has.")
    return problems


def with_inventory(steps: list[dict[str, Any]], applies: dict[str, bool]) -> list[dict[str, Any]]:
    """The steps with the files each must have kept, in place of what each says it kept."""
    listed = []
    for step in steps:
        known = step.get("key") in INVENTORY and step.get("status") in ("passed", "not_applicable")
        files = (
            inventory(step["key"], step["number"], applies, step["status"])
            if known and isinstance(step.get("number"), int)
            else step.get("files")
        )
        listed.append({**step, "files": files})
    return listed


_VERDICT = {"passed": "passed", "not_applicable": "not applicable", "failed": "FAILED"}


def step_lines(steps: list[dict[str, Any]]) -> list[str]:
    lines = []
    for step in steps:
        verdict = _VERDICT.get(str(step.get("status")), "FAILED")
        files = ", ".join(step.get("files") or [])
        kept = f" ({files})" if files and verdict != "FAILED" else ""
        lines.append(f"Step {step.get('number')} {verdict}: {step.get('name')}{kept}")
    return lines


def closing_line(steps: list[dict[str, Any]], type_id: str, port: int, evidence: Path) -> str:
    passed = sum(step["status"] == "passed" for step in steps)
    skipped = sum(step["status"] == "not_applicable" for step in steps)
    counted = f"{passed} steps passed"
    if skipped:
        counted += f" and {skipped} did not apply"
    return f"{counted} for the {type_id} type. Loopback port {port} closed. Evidence in {evidence}."


def write_steps(evidence: Path, steps: list[dict[str, Any]]) -> None:
    summary = {
        "passed": sum(step.get("status") == "passed" for step in steps),
        "not_applicable": sum(step.get("status") == "not_applicable" for step in steps),
        "failed": sum(step.get("status") not in ("passed", "not_applicable") for step in steps),
        "steps": steps,
    }
    (evidence / "steps.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def read_summary(output: str) -> dict[str, Any]:
    """The browser part's last line: an object that lists the steps it attempted."""
    try:
        summary = json.loads(output.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RehearsalError("The browser part gave no summary.") from None
    if (
        not isinstance(summary, dict)
        or not isinstance(summary.get("steps"), list)
        or not all(isinstance(step, dict) for step in summary["steps"])
    ):
        raise RehearsalError("The browser part gave no summary.")
    return summary


# One part: (name, command, the roles whose codes it is sent, time limit) -> (exit code,
# output), or None when the rehearsal was stopped.
RunStep = Callable[[str, list[str], tuple[str, ...], float], tuple[int, str] | None]


def _identity(key: str) -> tuple[int, str]:
    return next(
        (number, name) for number, (other, name, _) in enumerate(JOURNEY, start=1) if other == key
    )


def _step(key: str, status: str, files: list[str]) -> dict[str, Any]:
    number, name = _identity(key)
    return {"number": number, "key": key, "name": name, "status": status, "files": files}


def drive(
    run_step: RunStep,
    evidence: Path,
    part: list[str],
    origin: str,
    plan_file: Path,
    *,
    screens: list[str] | None = None,
    starter: bool = True,
) -> list[dict[str, Any]]:
    """Run the three parts in order and return every step that was attempted.

    The journey stops at the first part that fails. Whether what was attempted is the whole
    journey is judged afterwards, by `journey_problems`. `screens` is the command that starts
    the browser part. A caller that needs only the browser part's steps leaves the starter out;
    what it gets back is then never the whole journey.
    """
    steps: list[dict[str, Any]] = []
    if starter:
        report = evidence / "step01-starter.json"
        first = run_step(
            "step01-starter", [*part, "--part", "starter", "--report", str(report)], (), 240
        )
        if first is None:
            return []
        kept = [report.name] if report.is_file() else ["step01-starter.log"]
        steps = [_step("starter", "passed" if first[0] == 0 else "failed", kept)]
        if first[0]:
            return steps
    browser = [
        *(screens or ["node", SCREENS]),
        origin,
        "--plan",
        str(plan_file),
        "--evidence",
        str(evidence),
    ]
    shown = run_step("screens", browser, ROLES, 900)
    if shown is None:
        return steps
    try:
        summary = read_summary(shown[1])
    except RehearsalError as error:
        raise RehearsalError(str(error), steps) from None
    steps += [
        {
            "number": step.get("number"),
            "key": step.get("key"),
            "name": step.get("name"),
            "status": step.get("status"),
            "files": step.get("files"),
        }
        for step in summary["steps"]
    ]
    if shown[0] or summary.get("failedAt"):
        raise RehearsalError(
            f"The browser part stopped at: {summary.get('failedAt')} ({summary.get('failure')})",
            steps,
        )
    number = len(JOURNEY)
    if len(steps) != number - 1 or not summary.get("workflowId") or not summary.get("archive"):
        return steps
    report = evidence / f"step{number:02d}-worker.json"
    last = run_step(
        f"step{number:02d}-worker",
        [
            *part,
            "--part",
            "worker",
            "--origin",
            origin,
            "--workflow",
            str(summary["workflowId"]),
            "--archive",
            str(evidence / str(summary["archive"])),
            "--report",
            str(report),
        ],
        WORKER_ROLES,
        240,
    )
    if last is None:
        return steps
    kept = [report.name] if report.is_file() else [f"step{number:02d}-worker.log"]
    return [*steps, _step("worker", "passed" if last[0] == 0 else "failed", kept)]


@dataclass
class Outcome:
    """What the driver thread leaves for the foreground caller to judge."""

    steps: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    completed: bool = False


def run_driver(work: Callable[[], list[dict[str, Any]]], outcome: Outcome) -> None:
    """Run the journey. Whatever stops it becomes an error the foreground caller reports."""
    try:
        outcome.steps = work()
        outcome.completed = True
    except RehearsalError as error:
        outcome.errors.append(str(error.args[0]))
        if len(error.args) > 1:
            outcome.steps = error.args[1]
    except Exception as error:
        outcome.errors.append(f"The driver stopped on {type(error).__name__}: {error}")


def verdict(outcome: Outcome, evidence: Path, applies: dict[str, bool]) -> list[str]:
    """Every reason the rehearsal did not pass. An empty list is the only success."""
    problems = [*outcome.errors, *journey_problems(outcome.steps, evidence, applies)]
    if not outcome.completed and not problems:
        problems.append("The rehearsal did not run to its end.")
    return problems


def port_open(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


@contextmanager
def owned(
    scratch: Path, port: int, problems: list[str], is_open: Callable[[int], bool] = port_open
) -> Iterator[Path]:
    """A folder for the installed projects, which the rehearsal owns.

    On every way out, an error and an interrupt included, the folder is removed and the
    port is checked. Anything left behind is added to `problems`.
    """
    scratch.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="type-rehearsal-", dir=scratch))
    try:
        yield work
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if work.exists():
            problems.append(f"The rehearsal's own folder could not be removed: {work}")
        if is_open(port):
            problems.append("The rehearsal port is still open")


def child_secrets() -> list[str]:
    """Values that must never reach a kept file, beyond the access codes."""
    return [value for value in (os.environ.get("STUDIO_STORE_MAC_KEY"),) if value]


def scrubbed(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    return text


def run_part(
    name: str,
    command: list[str],
    roles: tuple[str, ...],
    timeout: float,
    *,
    codes: dict[str, str],
    stopped: threading.Event,
    evidence: Path,
) -> tuple[int, str] | None:
    """Run one part, keep its output without any secret, and say how it ended.

    The part is sent the access codes of the roles it signs in as and no others. Its output
    is scrubbed of every code and of the store key before it is kept or handed back.
    """
    payload = json.dumps({role: codes[role] for role in roles}) if roles else ""
    try:
        result = run_command(command, payload, stopped, timeout=timeout)
    except RuntimeError as error:
        result = (1, str(error))
    except (OSError, subprocess.SubprocessError):
        result = (1, f"{name} could not run or stop its subprocess")
    if result is None or stopped.is_set():
        return None
    output = scrubbed(result[1], [*codes.values(), *child_secrets()])
    (evidence / f"{name}.log").write_text(output, encoding="utf-8")
    return result[0], output


# What an installed project legitimately holds much of, and never a secret of this process.
_NOT_SCANNED = {".venv", "env", "uv-cache", "vendor", "__pycache__"}


def holding_a_secret(folders: list[Path], secrets: list[str]) -> list[str]:
    """Every file under the folders that holds an access code or the store key.

    The parent makes this scan, because only the parent holds every code: each part is sent
    only the codes it signs in with.
    """
    wanted = [secret.encode() for secret in secrets if secret]
    found = []
    for folder in folders:
        for directory, names, files in os.walk(folder):
            names[:] = [name for name in names if name not in _NOT_SCANNED]
            for file in files:
                path = Path(directory) / file
                try:
                    held = path.read_bytes()
                except OSError:
                    continue
                if any(secret in held for secret in wanted):
                    found.append(str(path.relative_to(folder)))
    return found


# The starter ------------------------------------------------------------------------------


def starter_commands(type_id: str) -> list[str]:
    """What a developer types to scaffold, check and run a type's starter."""
    return [
        f"workflow-studio init {type_id} --template {type_id}",
        f"cd {type_id}",
        "workflow-studio validate workflow.bundle.json",
        "workflow-studio test",
    ]


def missing_from_quickstart(page: str, commands: list[str]) -> list[str]:
    """The commands a type's quickstart page does not show as written, in this order."""
    shown = iter(line.strip() for line in page.splitlines())
    return [command for command in commands if command not in shown]


def pin_problem(installed: dict[str, Any] | None, wanted: dict[str, Any]) -> str | None:
    """Why the scaffolded bundle is not a workflow of the type that was asked for, or None."""
    if installed != wanted:
        return "The scaffolded bundle is not pinned to the type that was asked for."
    return None


def starter_problems(report: dict[str, Any], suite: dict[str, Any]) -> list[str]:
    """Judge the starter's test report against the review cases the starter itself ships."""
    cases = suite["cases"]
    if {case["exercise"] for case in cases} != {"approve", "reject"}:
        return ["The starter's cases must include an approval and a return."]
    problems = []
    if report.get("passed") is not True:
        problems.append("The starter's own test did not pass.")
    if report.get("forbidden_attempts") != 0:
        problems.append("The starter attempted a forbidden call.")
    names = [case["name"] for case in cases]
    ran = [row["name"] for row in report.get("cases", [])]
    reviewed = [row["name"] for row in report.get("review_cases", [])]
    if len(set(ran)) != len(ran) or len(set(reviewed)) != len(reviewed):
        problems.append("The starter's report repeats a case.")
    requests = {row["name"]: row for row in report.get("cases", [])}
    reviews = {row["name"]: row for row in report.get("review_cases", [])}
    if sorted(ran) != sorted(names) or sorted(reviewed) != sorted(names):
        problems.append("The starter ran other cases than its own.")
    for case in cases:
        name, exercise = case["name"], case["exercise"]
        request, review = requests.get(name), reviews.get(name)
        if request is not None and request.get("status") != "awaiting_review":
            problems.append(f"Request {name} did not pause for review.")
        if request is not None and request.get("passed") is not True:
            problems.append(f"Request {name} did not pass.")
        if review is None:
            continue
        if review.get("exercise") != exercise:
            problems.append(
                f"Case {name} was exercised as {review.get('exercise')}, not {exercise}."
            )
        wanted = "completed" if exercise == "approve" else "rejected"
        if review.get("status") != wanted:
            problems.append(f"Case {name} ended {review.get('status')}, not {wanted}.")
        if review.get("passed") is not True:
            problems.append(f"Case {name} did not pass.")
    return problems


def _single(directory: Path, pattern: str) -> Path:
    matches = sorted(directory.glob(pattern))
    if len(matches) != 1:
        raise SystemExit(f"Expected exactly one {pattern} in the build output.")
    return matches[0]


def _wheels(wheelhouse: Path) -> list[Path]:
    found = sorted(wheelhouse.glob("*.whl"))
    if not found:
        raise SystemExit("The wheelhouse holds no wheels.")
    return found


def _environment(directory: Path) -> dict[str, str]:
    """What an installed project is given: no credentials, no network settings, no tracing."""
    return {
        **_OFFLINE,
        "PATH": os.environ["PATH"],
        "TMPDIR": str(directory),
        "UV_CACHE_DIR": str(directory / "uv-cache"),
        "UV_PYTHON_INSTALL_DIR": os.environ.get("UV_PYTHON_INSTALL_DIR", str(SCRATCH / "python")),
    }


def run_starter(
    type_id: str, artifacts: Path, wheelhouse: Path, report_path: Path, work: Path
) -> None:
    """Scaffold the type's starter in a clean folder from local wheels only, and run it."""
    from workflow_studio_sdk import WorkflowBundle
    from workflow_studio_server import type_packs

    built = [
        _single(artifacts, f"{package}-*-py3-none-any.whl")
        for package in ("workflow_studio_sdk", "workflow_studio_server")
    ]
    commands = starter_commands(type_id)
    page = ROOT / f"docs/reference/quickstart-{type_id}.md"
    problems = []
    if page.is_file():
        problems += [
            f"The quickstart page does not show, in order: {command}"
            for command in missing_from_quickstart(page.read_text(encoding="utf-8"), commands)
        ]
    # The folder is inside the one the rehearsal owns, which removes it on every way out.
    workspace = Path(tempfile.mkdtemp(prefix="starter-", dir=work))
    vendor = workspace / "vendor"
    vendor.mkdir()
    for wheel in [*_wheels(wheelhouse), *built]:
        shutil.copyfile(wheel, vendor / wheel.name)
    environment = _environment(workspace)
    tool = workspace / ".venv/bin/workflow-studio"

    def run(arguments: list[str], cwd: Path) -> str:
        done = subprocess.run(
            arguments, cwd=cwd, env=environment, text=True, capture_output=True, timeout=120
        )
        if done.returncode:
            detail = (done.stdout + done.stderr).strip()
            raise SystemExit(f"{' '.join(arguments[:3])} exited {done.returncode}: {detail}")
        return done.stdout

    run(["uv", "venv", "--offline", "--python", "3.12", ".venv"], workspace)
    install = ["uv", "pip", "install", "--offline", "--no-index", "--find-links", "vendor"]
    run(
        [*install, "--python", ".venv/bin/python", *(str(vendor / w.name) for w in built)],
        workspace,
    )
    # The commands are run as the quickstart writes them, with the installed tool.
    folder = workspace
    answers = []
    for command in commands:
        words = shlex.split(command)
        if words[0] == "cd":
            folder = folder / words[1]
        else:
            answers.append(json.loads(run([str(tool), *words[1:]], folder)))
    initialized, validated, tested = answers
    suite = json.loads((folder / "review-cases.json").read_text(encoding="utf-8"))
    bundle = WorkflowBundle.load((folder / "workflow.bundle.json").read_bytes())
    held = bundle.content.workflow.certified_type
    installed = held.model_dump(mode="json") if held is not None else None
    wanted = type_packs.get(type_id).descriptor.pin().model_dump(mode="json")
    if not initialized.get("created") or initialized.get("template") != type_id:
        problems.append("The installed tool did not scaffold this type's starter.")
    wrong = pin_problem(installed, wanted)
    if wrong:
        problems.append(wrong)
    if validated.get("valid") is not True or validated.get("executed") is not False:
        problems.append("The scaffolded bundle did not validate offline.")
    if validated.get("digest") != bundle.digest:
        problems.append("The bundle that was validated is not the one that was scaffolded.")
    problems += starter_problems(tested, suite)
    number, _ = _identity("starter")
    report = {
        "step": number,
        "key": "starter",
        "type": type_id,
        "commands": commands,
        "quickstart_page": str(page.relative_to(ROOT)) if page.is_file() else None,
        "wheels": [wheel.name for wheel in built],
        "initialized": initialized,
        "validated": validated,
        "bundle_pin": installed,
        "type_pin": wanted,
        "review_cases": suite["cases"],
        "report": tested,
        "problems": problems,
        "passed": not problems,
    }
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if problems:
        raise SystemExit("; ".join(problems))


# The exported worker ----------------------------------------------------------------------

_WORKER_EXPECTED: dict[str, Any] = {
    "paused_for_review": True,
    "intent_rows_before_approval": 1,
    "effect_rows_before_approval": 0,
    "consumed_before_approval": False,
    "independent_reviewer": True,
    "state": "completed",
    "approved": True,
    "studio_run_approved": True,
    "effect_rows_after_approval": 1,
    "effect_keyed_to_approved_run": True,
    "consumed_once": True,
    "repeat_consumed": [False, False, False],
    "effect_rows_after_repeats": 1,
    "same_run": True,
    "local_intents": 1,
    "runs_admitted": 1,
    "result_matches_studio": True,
    "ai_fields_saved": [],
    "files_holding_a_code": [],
    "addresses_not_local": [],
}


def worker_problems(report: dict[str, Any]) -> list[str]:
    """The checks of the exported worker that did not come out as they must."""
    return [key for key, wanted in _WORKER_EXPECTED.items() if report.get(key) != wanted]


def stored_rows(database: Path) -> tuple[int, list[str]]:
    """What the worker's own store holds: its intents, and the run of each recorded effect."""
    with sqlite3.connect(database) as store:
        intents = store.execute("SELECT COUNT(*) FROM intents").fetchone()[0]
        effects = [row[0] for row in store.execute("SELECT run_id FROM effects ORDER BY run_id")]
    return intents, effects


def run_worker(
    origin: str,
    workflow_id: str,
    archive: Path,
    artifacts: Path,
    wheelhouse: Path,
    report_path: Path,
    work: Path,
) -> None:
    """Install the downloaded project in a clean folder and let it receive one approved result."""
    from pricing_export_check import external_hosts, extract_archive
    from workflow_studio_sdk import Client, DecisionRequest

    if not _LOOPBACK.fullmatch(origin):
        raise SystemExit("Use an explicit http://127.0.0.1:PORT origin.")
    sdk = _single(artifacts, "workflow_studio_sdk-*-py3-none-any.whl")
    dependencies = _wheels(wheelhouse)
    try:
        codes = json.loads(sys.stdin.readline(4097))
        developer, reviewer = codes["developer"], codes["reviewer"]
        if not all(type(code) is str and 0 < len(code) <= 512 for code in (developer, reviewer)):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise SystemExit("Supply the access codes as one JSON line on standard input.") from None

    with Client.loopback(origin) as client:
        client.sign_in_fixture(developer)
        call = client._call
        versions = [v for v in call("GET", "/api/releases") if v["workflow_id"] == workflow_id]
        active = [
            version
            for version in sorted(versions, key=lambda item: -item["version"])
            if call("GET", f"/api/releases/{version['id']}/governance")["status"] == "active"
        ]
        if not active:
            raise SystemExit("No version of the rehearsed workflow is active.")
        release_id = str(active[0]["id"])
        served = call("GET", f"/api/releases/{release_id}/integration")
        runs_before = {run["id"] for run in client.history()}
    lock = json.loads(served["files"]["consumer-lock.json"])
    if lock != served["manifest"] or lock["release_id"] != release_id:
        raise SystemExit("The served project does not match the active release.")
    if f"-{lock['generator_version']}-" not in sdk.name:
        raise SystemExit("The built SDK wheel does not match the exported project.")

    # The folder is inside the one the rehearsal owns, which removes it on every way out.
    scratch = Path(tempfile.mkdtemp(prefix="export-", dir=work))
    project = scratch / "project"
    files = extract_archive(archive, project)
    if files != served["files"]:
        raise SystemExit("The downloaded archive differs from the active release's project.")
    vendor = project / "vendor"
    vendor.mkdir()
    for wheel in [*dependencies, sdk]:
        shutil.copyfile(wheel, vendor / wheel.name)
    environment = _environment(scratch)
    python = scratch / "env/bin/python"
    database = project / "worker.sqlite"

    def run(label: str, arguments: list[str], stdin: str = "") -> str:
        # Child output can echo request content, so a failure reports its label only.
        done = subprocess.run(
            arguments,
            cwd=project,
            env=environment,
            input=stdin,
            text=True,
            capture_output=True,
            timeout=120,
        )
        if done.returncode:
            raise SystemExit(f"{label} failed with exit {done.returncode}; output withheld.")
        return done.stdout

    def worker(action: str, *arguments: str) -> dict[str, Any]:
        command = [str(python), "worker.py", "--origin", origin, "--database", database.name]
        answer = run(f"worker.py {action}", [*command, action, *arguments], developer + "\n")
        return dict(json.loads(answer))

    key = f"export-{uuid4().hex}"

    def settled(action: str, expected: str) -> dict[str, Any]:
        deadline = time.monotonic() + 30
        while True:
            result = worker(action, "--key", key)
            if result["state"] == expected or time.monotonic() > deadline:
                return result
            time.sleep(0.5)

    run("create environment", ["uv", "venv", "--python", sys.executable, str(python.parents[1])])
    install = ["uv", "pip", "install", "--no-index", "--python", str(python)]
    run("install local wheels", [*install, "-r", "requirements.txt"])
    run("generated unit tests", [str(python), "-m", "unittest", "test_worker"])

    # The project's own example request, sent by the project's own worker.
    submitted = worker("submit", "--key", key, "--input", "example-input.json")
    if submitted["state"] == "waiting":
        submitted = {**submitted, **settled("inspect", "awaiting_review")}
    if submitted["state"] != "awaiting_review" or not submitted.get("review_id"):
        raise SystemExit(f"The request did not pause for review: {submitted['state']}.")
    early = worker("consume", "--key", key)["effect_recorded"]
    # What the worker says is not taken on trust: its own store is read at each point.
    intents_before, effects_before = stored_rows(database)

    # The decision is made through the SDK: the browser has closed by this step.
    with Client.loopback(origin) as client:
        client.sign_in_fixture(reviewer)
        record = client.get_review(str(submitted["review_id"]))
        drafts = {
            name: record.packet.fields[name]
            for name, source in record.packet.origins.items()
            if source == "ai_draft"
        }
        decided = client.decide_review(
            record.packet.id,
            DecisionRequest(
                packet_digest=record.packet_digest,
                decision="approve",
                reason="Checked the synthetic request.",
                idempotency_key=f"decide-{key[7:]}",
            ),
        )
    assert decided.decision is not None
    independent = decided.decision.reviewer != decided.packet.submitter

    consumed = settled("consume", "completed")
    _, effects_after = stored_rows(database)
    repeats = [
        worker("consume", "--key", key),
        worker("replay", "--key", key),
        worker("submit", "--key", key, "--input", "example-input.json"),
    ]
    intents, effects_repeated = stored_rows(database)
    with sqlite3.connect(database) as store:
        row = store.execute("SELECT fields FROM effects").fetchone()
        saved = json.loads(row[0]) if row else {}
    with Client.loopback(origin) as client:
        client.sign_in_fixture(developer)
        admitted = {run["id"] for run in client.history()} - runs_before
        approved_run = client.get_run(str(consumed["run_id"]))
    result = approved_run.result
    text = json.dumps(saved)
    leaked = [
        path.name
        for path in project.iterdir()
        if path.is_file() and any(code.encode() in path.read_bytes() for code in codes.values())
    ]
    number, _ = _identity("worker")
    report: dict[str, Any] = {
        "step": number,
        "key": "worker",
        "workflow_id": workflow_id,
        "release_id": release_id,
        "version": lock["release_version"],
        "sdk_wheel": sdk.name,
        "source": "archive downloaded in the browser",
        "files": sorted(files),
        "example_input": json.loads(files["example-input.json"]),
        "run_id": consumed["run_id"],
        "paused_for_review": submitted["state"] == "awaiting_review",
        "intent_rows_before_approval": intents_before,
        "effect_rows_before_approval": len(effects_before),
        "consumed_before_approval": early,
        "independent_reviewer": independent,
        "state": consumed["state"],
        "approved": consumed["approved"],
        "studio_run_approved": (
            approved_run.status == "completed"
            and result is not None
            and result.review == "approved"
            and approved_run.release_id == release_id
        ),
        "effect_rows_after_approval": len(effects_after),
        "effect_keyed_to_approved_run": effects_after == [consumed["run_id"]]
        and effects_repeated == [consumed["run_id"]],
        "consumed_once": consumed["effect_recorded"] is True,
        "repeat_consumed": [item["effect_recorded"] for item in repeats],
        "effect_rows_after_repeats": len(effects_repeated),
        "same_run": all(item["run_id"] == consumed["run_id"] for item in repeats),
        "local_intents": intents,
        "runs_admitted": len(admitted),
        "result_matches_studio": result is not None and saved == result.fields,
        "saved_fields": saved,
        "ai_draft_shown_to_reviewer": sorted(drafts),
        "ai_fields_saved": sorted(
            name
            for name, value in drafts.items()
            if name in saved or (isinstance(value, str) and value and value in text)
        ),
        "files_holding_a_code": leaked,
        "addresses_not_local": sorted(external_hosts(files)),
    }
    problems = worker_problems(report)
    if admitted != {consumed["run_id"]} and "runs_admitted" not in problems:
        problems.append("runs_admitted")
    report.update(problems=problems, passed=not problems)
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if problems:
        raise SystemExit("The exported worker check failed: " + ", ".join(problems))


# The rehearsal ----------------------------------------------------------------------------


@dataclass
class Run:
    """One rehearsal on one new workspace, as the foreground caller judges it."""

    steps: list[dict[str, Any]]
    problems: list[str]
    # What the run left behind: an open port, its own folder, a secret in a kept file, or an
    # interrupt. These are problems of the run whatever its steps did.
    unclean: list[str]


def run_once(
    pack: Any,
    port: int,
    evidence: Path,
    artifacts: Path,
    wheelhouse: Path,
    *,
    screens: list[str] | None = None,
    starter: bool = True,
) -> Run:
    """Start one Studio on a new workspace, run the journey against it and shut it down.

    `evidence` must not exist yet. `screens` and `starter` are for a caller that wraps the
    rehearsal; the rehearsal's own command line sets neither.
    """
    from workflow_studio_server.server import run_server

    type_id = pack.descriptor.id
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))
    evidence.mkdir(exist_ok=False, parents=True)
    applies = applicable(pack)
    plan_file = evidence / "plan.json"
    plan_file.write_text(json.dumps(plan(pack), indent=2) + "\n", encoding="utf-8")

    startup = FixtureStartup()
    stopped = threading.Event()
    finished = threading.Event()
    cancelled: int | None = None
    outcome = Outcome()
    left_behind: list[str] = []
    origin = f"http://127.0.0.1:{port}"

    def interrupt(signum: int, _frame: object) -> None:
        nonlocal cancelled
        if stopped.is_set():
            return
        if not finished.is_set():
            cancelled = signum
        stopped.set()
        raise KeyboardInterrupt

    with owned(SCRATCH, port, left_behind) as work:
        part = [sys.executable, str(Path(__file__).resolve()), "--type", type_id]
        part += ["--artifacts", str(artifacts), "--wheelhouse", str(wheelhouse)]
        part += ["--work", str(work)]

        def run_step(
            name: str, command: list[str], roles: tuple[str, ...], timeout: float
        ) -> tuple[int, str] | None:
            return run_part(
                name,
                command,
                roles,
                timeout,
                codes=startup.codes,
                stopped=stopped,
                evidence=evidence,
            )

        def journey() -> list[dict[str, Any]]:
            if not startup.ready.wait(timeout=30):
                raise RehearsalError("Studio did not finish fixture startup")
            return drive(
                run_step, evidence, part, origin, plan_file, screens=screens, starter=starter
            )

        def exercise() -> None:
            try:
                run_driver(journey, outcome)
            finally:
                finished.set()
                if not stopped.is_set():
                    os.kill(os.getpid(), signal.SIGINT)

        driver = threading.Thread(target=exercise, name="type-rehearsal-driver")
        previous = {s: signal.signal(s, interrupt) for s in (signal.SIGINT, signal.SIGTERM)}
        try:
            driver.start()
            # The access codes stay in memory: the Studio's start-up lines are not printed.
            with redirect_stdout(startup):
                run_server(port, ROOT / "studio-ui/dist", None, demo=True, new_database=True)
        except KeyboardInterrupt:
            pass
        except Exception as error:
            outcome.errors.append(f"The Studio stopped on {type(error).__name__}: {error}")
        finally:
            stopped.set()
            startup.ready.set()
            if driver.ident is not None:
                driver.join()
            for signum, handler in previous.items():
                signal.signal(signum, handler)
        # Only this process holds every access code, so it looks for them in what was kept.
        outcome.steps = with_inventory(outcome.steps, applies)
        write_steps(evidence, outcome.steps)
        leaked = holding_a_secret([evidence, work], [*startup.codes.values(), *child_secrets()])
    unclean = [
        *left_behind,
        *(f"A kept file holds an access code or the store key: {name}" for name in leaked),
    ]
    if cancelled is not None:
        unclean.append(f"Interrupted by signal {cancelled} before the rehearsal finished")
    return Run(outcome.steps, [*verdict(outcome, evidence, applies), *unclean], unclean)


def checked_arguments(args: argparse.Namespace, parser: argparse.ArgumentParser) -> list[Any]:
    """Validate every selected type before starting any Studio."""
    import workflow_studio_server

    if ROOT not in Path(workflow_studio_server.__file__).resolve().parents:
        raise SystemExit(
            "workflow_studio_server was imported from another checkout. Set PYTHONPATH to this checkout's "
            "packages/workflow-studio-sdk/src, packages/workflow-studio-server/src and root."
        )
    from workflow_studio_server import type_packs

    try:
        # Before the type is looked up: a faulty pack stops every start, whichever was asked for.
        type_packs.validate()
    except type_packs.PackFault as fault:
        raise SystemExit(f"type_pack_invalid: {type_packs.format_pack_fault(fault)}") from None
    selected = args.type or [DEFAULT_TYPE]
    if len(set(selected)) != len(selected):
        parser.error("Choose each type only once.")
    try:
        packs = [fitting_pack(type_id) for type_id in selected]
    except RehearsalError as error:
        parser.error(str(error))
    if args.evidence is None or args.artifacts is None or args.wheelhouse is None:
        parser.error("Give --evidence, --artifacts and --wheelhouse.")
    problem = evidence_problem(args.evidence.resolve())
    if problem:
        parser.error(problem)
    if not (ROOT / "studio-ui/dist/index.html").is_file():
        parser.error("Build the screens first: (cd studio-ui && npm run build).")
    return packs


def rehearse(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    packs = checked_arguments(args, parser)
    evidence: Path = args.evidence.resolve()
    multiple = len(packs) > 1
    if multiple:
        evidence.mkdir(parents=True, exist_ok=False)
    problems = []
    for pack in packs:
        type_id = pack.descriptor.id
        folder = evidence / type_id if multiple else evidence
        if multiple:
            print(f"Rehearsing {type_id}", flush=True)
        run = run_once(pack, args.port, folder, args.artifacts.resolve(), args.wheelhouse.resolve())
        print("\n".join(step_lines(run.steps)))
        if run.problems:
            problems.append(f"{type_id}: {', '.join(run.problems)}")
        else:
            print(closing_line(run.steps, type_id, args.port, folder))
        if run.unclean:
            break
    if problems:
        raise SystemExit("\n".join(problems))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").splitlines()[0],
        epilog=SUPPORTED_SHAPE,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--type", action="append", help=f"Certified type ID, repeatable (default: {DEFAULT_TYPE})"
    )
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--evidence", type=Path, help="A new directory under .demo-tmp")
    parser.add_argument("--artifacts", type=Path, help="Output of scripts/build_sdk.py")
    parser.add_argument("--wheelhouse", type=Path, help="Folder of locked third-party wheels")
    # The rehearsal runs its two installed-project parts as steps of its own.
    for name in ("--part", "--origin", "--workflow"):
        parser.add_argument(name, help=argparse.SUPPRESS)
    for name in ("--archive", "--report", "--work"):
        parser.add_argument(name, type=Path, help=argparse.SUPPRESS)
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.part and args.work is None:
        parser.error("The parts are run by the rehearsal itself.")
    if args.part == "starter":
        if not args.type or len(args.type) != 1:
            parser.error("The starter part needs exactly one type.")
        run_starter(
            args.type[0],
            args.artifacts.resolve(),
            args.wheelhouse.resolve(),
            args.report,
            args.work,
        )
    elif args.part == "worker":
        run_worker(
            args.origin,
            args.workflow,
            args.archive,
            args.artifacts.resolve(),
            args.wheelhouse.resolve(),
            args.report,
            args.work,
        )
    else:
        rehearse(args, parser)


if __name__ == "__main__":
    main()
