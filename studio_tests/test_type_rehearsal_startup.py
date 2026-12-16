"""The rehearsal for a certified type starts with its roles, refuses a type it cannot rehearse,
gives its steps no secret, and passes only when the whole journey is reported with evidence."""

import io
import json
import os
import struct
import subprocess
import threading
import zipfile
import zlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from workflow_studio_server import type_packs
from workflow_studio_server.demo_identities import PERMISSIONS

from scripts import pricing_demo_rehearsal as pricing_rehearsal
from scripts import type_demo_rehearsal as rehearsal
from scripts import type_rehearsal_breakage_check as breakage_check

NEEDED = ("developer", "analyst", "release-owner", "requester", "reviewer", "rule-owner")
BOTH = {"draft": True, "rule": True}
# The journey, written out: the test does not take the list it checks from the script.
KEYS = [
    "starter",
    "build",
    "draft_refused",
    "review_required",
    "uncertified",
    "rehearse",
    "rule",
    "activate",
    "approved",
    "returned",
    "deadline",
    "draft_labelled",
    "suspend",
    "restore",
    "download",
    "worker",
]
SUITE = {
    "version": 1,
    "cases": [
        {"name": "small", "inputs": {}, "exercise": "approve", "expected_fields": {"lane": "a"}},
        {"name": "large", "inputs": {}, "exercise": "approve", "expected_fields": {"lane": "b"}},
        {"name": "incomplete", "inputs": {}, "exercise": "reject", "expected_fields": {}},
    ],
}
# What must never reach a step: the store key, and every switch that makes a child talk.
FORBIDDEN = {
    "STUDIO_STORE_MAC_KEY": "store-key-marker",
    "STUDIO_STORE_MAC_KEY_FILE": "/synthetic/key-file-marker",
    "NODE_DEBUG": "child_process",
    "DEBUG": "pw:api",
    "PWDEBUG": "1",
    "NODE_OPTIONS": "--trace-warnings",
}


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


# A real picture, one white dot: a header with its size, picture data and an end.
PNG = (
    b"\x89PNG\r\n\x1a\n"
    + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
    + _chunk(b"IDAT", zlib.compress(b"\x00\xff"))
    + _chunk(b"IEND", b"")
)


def _archive() -> bytes:
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as bundle:
        bundle.writestr("worker.py", "print('synthetic')")
    return held.getvalue()


def _line(role: str) -> str:
    return f"Synthetic {role} access code (this process only): synthetic-code-for-{role}\n"


def _report() -> dict:
    return {
        "passed": True,
        "forbidden_attempts": 0,
        "cases": [
            {"name": case["name"], "passed": True, "status": "awaiting_review"}
            for case in SUITE["cases"]
        ],
        "review_cases": [
            {
                "name": case["name"],
                "exercise": case["exercise"],
                "passed": True,
                "status": "completed" if case["exercise"] == "approve" else "rejected",
            }
            for case in SUITE["cases"]
        ],
    }


def _pack():
    return type_packs.get("supplier-onboarding")


def _starters():
    from workflow_studio_sdk import starter

    return starter.TEMPLATES


# Every file each step keeps, written out: the test does not take the inventory it checks
# from the script. A name in brackets is kept only by a type that has a rule block.
RUN_FILES = [
    "result.json",
    "request-awaiting-review.png",
    "review-packet.png",
    "decision-recorded.png",
    "request-outcome.png",
    "run-details.png",
    "[run-rule-receipt.png]",
    "run.json",
]
FILES = {
    "starter": ["starter.json"],
    "build": ["result.json", "builder.png", "draft.json"],
    "draft_refused": ["result.json", "draft-saved.png", "refused-draft.json"],
    "review_required": ["result.json", "no-review.png", "refused-draft.json"],
    "uncertified": ["result.json", "new-workflow-dialog.png", "read-only.png"],
    "rehearse": [
        "result.json",
        "cases-failing.png",
        "cases-passed.png",
        "submitted.png",
        "gate.json",
        "submitted-version.json",
    ],
    "rule": [
        "result.json",
        "author-cannot-approve.png",
        "second-person-approves.png",
        "rule-approval.json",
    ],
    "activate": ["result.json", "evidence.png", "active.png", "activated-version.json"],
    "approved": RUN_FILES,
    "returned": RUN_FILES,
    "deadline": ["result.json", "requester-deadline.png", "reviewer-deadline.png", "deadline.json"],
    "draft_labelled": ["result.json", "draft-in-packet.png", "draft-left-out.png", "draft.json"],
    "suspend": [
        "result.json",
        "suspended.png",
        "new-request-refused.png",
        "reviewer-refused.png",
        "request-on-hold.png",
        "past-run-approved.png",
        "[past-run-approved-rule-receipt.png]",
        "past-run-returned.png",
        "[past-run-returned-rule-receipt.png]",
        "suspension.json",
    ],
    "restore": [
        "result.json",
        "restored.png",
        "active-again.png",
        "decided-after-restore.png",
        "approved-after-restore.png",
    ],
    "download": ["result.json", "integration.png", "project.zip"],
    "worker": ["worker.json"],
}


def _files(key: str, number: int, applies: dict[str, bool], status: str) -> list[str]:
    names = [name.strip("[]") for name in FILES[key] if applies["rule"] or "[" not in name]
    if status == "not_applicable":
        names = names[:1]
    return [f"step{number:02d}-{name}" for name in names]


def _journey(evidence: Path, applies: dict[str, bool] = BOTH) -> list[dict]:
    """The whole journey as a rehearsal that passed reports it, with its files on disk."""
    evidence.mkdir(exist_ok=True)
    needs = {"draft_refused": "draft", "rule": "rule", "draft_labelled": "draft"}
    names = {key: name for key, name, _ in rehearsal.JOURNEY}
    steps = []
    for number, key in enumerate(KEYS, start=1):
        status = "not_applicable" if key in needs and not applies[needs[key]] else "passed"
        files = _files(key, number, applies, status)
        for file in files:
            if file.endswith(".png"):
                (evidence / file).write_bytes(PNG)
            elif file.endswith(".zip"):
                (evidence / file).write_bytes(_archive())
            else:
                (evidence / file).write_text('{"kept": "by this step"}', encoding="utf-8")
        held = {"step": number, "key": key}
        held.update(
            {"passed": True, "problems": []} if key in ("starter", "worker") else {"status": status}
        )
        (evidence / files[0]).write_text(json.dumps(held), encoding="utf-8")
        # The step itself reports one file only: what must be on disk is not taken from it.
        steps.append(
            {"number": number, "key": key, "name": names[key], "status": status, "files": files[:1]}
        )
    return steps


# Start-up ------------------------------------------------------------------------------------


def test_the_rehearsal_waits_for_its_roles_and_accepts_every_role_the_studio_offers():
    assert set(NEEDED) <= set(PERMISSIONS)
    startup = rehearsal.FixtureStartup()
    for role in PERMISSIONS:
        startup.write(_line(role))
    assert startup.ready.is_set()
    assert set(startup.codes) == set(PERMISSIONS)
    assert set(rehearsal.ROLES) == set(NEEDED)
    assert rehearsal.WORKER_ROLES == ("developer", "reviewer")
    # The rule owner the journey signs in is a real demo role: it writes rules and may not
    # approve them, so the approval it is refused is the second person's to give.
    assert "author_rule" in PERMISSIONS["rule-owner"]
    assert "approve_tool" not in PERMISSIONS["rule-owner"]
    assert "approve_tool" in PERMISSIONS["release-owner"]


@pytest.mark.parametrize("withheld", NEEDED)
def test_the_rehearsal_does_not_start_while_any_one_of_its_roles_is_missing(withheld):
    startup = rehearsal.FixtureStartup()
    # A role the rehearsal does not need, here one no demo identity has, never makes it ready.
    assert "auditor" not in NEEDED
    for role in (*(role for role in NEEDED if role != withheld), "auditor"):
        startup.write(_line(role))
    assert not startup.ready.is_set()
    startup.write(_line(withheld))
    assert startup.ready.is_set()


# The supported shape ---------------------------------------------------------------------------


def test_the_default_type_fits_the_shape_and_its_plan_is_what_its_pack_says():
    pack = _pack()
    assert rehearsal.DEFAULT_TYPE == "supplier-onboarding"
    assert rehearsal.shape_problems(pack, _starters()) == []
    assert rehearsal.fitting_pack("supplier-onboarding") is pack
    assert rehearsal.applicable(pack) == BOTH
    plan = rehearsal.plan(pack)
    assert plan["type"] == "supplier-onboarding"
    assert (plan["pin"]["id"], plan["pin"]["version"]) == ("supplier-onboarding", 1)
    assert plan["applicable"] == BOTH
    assert plan["workflow_ids"] == {
        "main": "rehearsal-supplier-onboarding",
        "draft_saved": "rehearsal-supplier-onboarding-draft-saved",
        "no_review": "rehearsal-supplier-onboarding-no-review",
        "new_rule": "rehearsal-supplier-onboarding-new-rule",
        "plain": "rehearsal-supplier-onboarding-plain",
        "plain_analyst": "rehearsal-supplier-onboarding-plain-analyst",
    }
    assert plan["approval"] == {
        "name": "standard-below-threshold",
        "form": {"supplier_id": "SUP-DEMO-01", "annual_spend": "24999"},
        "inputs": {"supplier_id": "SUP-DEMO-01", "annual_spend": 24999},
        "expected": {"route": "standard_review"},
    }
    assert plan["returned"] == {
        "name": "return-missing-documents",
        "form": {"supplier_id": "SUP-DEMO-03", "annual_spend": "30000"},
        "inputs": {"supplier_id": "SUP-DEMO-03", "annual_spend": 30000},
        "expected": {"route": "return_missing_documents"},
    }
    assert plan["waiting"] == {
        "name": "enhanced-by-region",
        "form": {"supplier_id": "SUP-DEMO-04", "annual_spend": "1000"},
        "inputs": {"supplier_id": "SUP-DEMO-04", "annual_spend": 1000},
        "expected": {"route": "enhanced_review"},
    }
    # The browser part is told every step between the starter and the worker, in order.
    assert [(step["number"], step["key"]) for step in plan["steps"]] == list(
        enumerate(KEYS[1:-1], start=2)
    )
    assert all(step["name"] for step in plan["steps"])


def test_the_journey_is_the_sixteen_steps_and_three_of_them_need_a_part_of_the_type():
    assert [key for key, _, _ in rehearsal.JOURNEY] == KEYS
    assert {key: needs for key, _, needs in rehearsal.JOURNEY if needs} == {
        "draft_refused": "draft",
        "rule": "rule",
        "draft_labelled": "draft",
    }
    names = [name for _, name, _ in rehearsal.JOURNEY]
    assert len(set(names)) == 16 and all(names)


def test_a_type_that_reserves_its_workflow_id_is_refused():
    problems = rehearsal.shape_problems(type_packs.get("pricing-review"), _starters())
    assert len(problems) == 1 and "reserves one workflow ID" in problems[0]
    with pytest.raises(rehearsal.RehearsalError, match="reserves one workflow ID"):
        rehearsal.fitting_pack("pricing-review")
    with pytest.raises(rehearsal.RehearsalError, match="offers no such type"):
        rehearsal.fitting_pack("no-such-type")


def test_a_type_with_no_starter_is_refused():
    from studio_tests import sample_type

    problems = rehearsal.shape_problems(sample_type.PACK, _starters())
    assert "The SDK ships no starter with the same name as the type's ID." in problems


def _stand_in(pack, **changes):
    """A pack with one thing about its type changed, for shapes a real type could have."""
    kind = pack.descriptor
    described = {
        "id": kind.id,
        "workflow_id": None,
        "roles": kind.roles,
        "templates": kind.templates,
    }
    described.update({key: changes.pop(key) for key in list(changes) if key in described})
    held = {
        "descriptor": SimpleNamespace(**described),
        "cases": pack.cases,
        "observed": pack.observed,
        "rules": pack.rules,
        "form": pack.form,
        "build_input": pack.build_input,
        "refresh_input": pack.refresh_input,
    }
    held.update(changes)
    return SimpleNamespace(**held)


@pytest.mark.parametrize(
    ("length", "first_invalid"),
    [(40, None), (41, "rehearsal-{name}-plain-analyst"), (64, "rehearsal-{name}")],
)
def test_every_workflow_id_the_rehearsal_would_derive_must_be_valid(length, first_invalid):
    name = "t" * length
    assert rehearsal.derived_ids(name)["plain_analyst"] == f"rehearsal-{name}-plain-analyst"
    problems = rehearsal.shape_problems(_stand_in(_pack(), id=name), {name: object()})
    assert [line for line in problems if "is not a valid workflow ID" in line] == (
        []
        if first_invalid is None
        else [
            "The type's ID is too long: the rehearsal would need the workflow ID "
            f"{first_invalid.format(name=name)}, which is not a valid workflow ID."
        ]
    )


def _without_draft(pack):
    kind = pack.descriptor
    roles = tuple(role for role in kind.roles if not role.ai_draft)
    graphs = tuple(
        graph
        for graph in kind.variants
        if {node.id for node in graph.nodes} == {role.node for role in roles}
    )
    assert len(graphs) == 1
    return replace(pack, descriptor=kind.model_copy(update={"roles": roles, "variants": graphs}))


def test_a_type_with_no_ai_draft_fits_and_its_draft_steps_do_not_apply():
    pack = _without_draft(_pack())
    assert rehearsal.shape_problems(pack, _starters()) == []
    assert rehearsal.applicable(pack) == {"draft": False, "rule": True}


def _rule_free_pack():
    """A type with a registry read, a review and a save, and neither a rule nor an AI draft."""
    from workflow_studio_sdk.certified_types import CertifiedType, TypeRole
    from workflow_studio_sdk.contracts import (
        Binding,
        Edge,
        FieldSpec,
        Node,
        Position,
        ReviewPolicy,
        Workflow,
    )
    from workflow_studio_server.packs import supplier_onboarding as source
    from workflow_studio_server.type_packs import Choice, ExampleCase, ObservedField, TypePack

    registry = source.REGISTRY
    fields = {
        "supplier_id": Binding(source="input", field="supplier_id"),
        "annual_spend": Binding(source="input", field="annual_spend"),
        **{item.name: Binding(source="registry", field=item.name) for item in registry.outputs},
    }
    graph = Workflow(
        schema_version=3,
        id="registry-check",
        name="Registry check",
        description="A check with no rule.",
        inputs=[
            FieldSpec(name="supplier_id", enum=["SUP-DEMO-01", "SUP-DEMO-02", "SUP-DEMO-03"]),
            FieldSpec(name="annual_spend", type="integer"),
        ],
        example_input={"supplier_id": "SUP-DEMO-01", "annual_spend": 1000},
        nodes=[
            Node(
                id="registry",
                kind="operation",
                label=registry.label,
                operation=registry.id,
                bindings={"supplier_id": fields["supplier_id"]},
                position=Position(x=60, y=150),
            ),
            Node(
                id="review",
                kind="review",
                label="Review the record",
                bindings=fields,
                review=ReviewPolicy(),
                position=Position(x=350, y=150),
            ),
            Node(
                id="save",
                kind="publish",
                label="Save the record",
                bindings=fields,
                position=Position(x=640, y=150),
            ),
        ],
        edges=[
            Edge(source="registry", target="review"),
            Edge(source="review", target="save", port="approved"),
        ],
    )

    def role(name, kind, label, **more):
        return TypeRole(
            role=name,
            node=name,
            label=label,
            detail=f"The {label} block.",
            kind=kind,
            connect="Connect it to the next block.",
            draft_use="be used",
            **more,
        )

    def case(name, record, spend, tier, action="approve"):
        return ExampleCase(
            name=name,
            form={"supplier_id": record, "annual_spend": spend},
            action=action,
            expected_outcome="approved" if action == "approve" else "returned",
            expected={"risk": tier},
        )

    return TypePack(
        descriptor=CertifiedType(
            id="registry-check",
            version=1,
            label="Registry check",
            noun="registry check",
            description="A check with no rule.",
            code_prefix="registry",
            roles=(
                role("registry", "operation", registry.label, operation=registry.id),
                role("review", "review", "Review the record"),
                role("save", "publish", "Save the record"),
            ),
            variants=(graph,),
        ),
        operations=(registry,),
        cases=(
            case("standard-record", "SUP-DEMO-01", "500", "standard"),
            case("elevated-record", "SUP-DEMO-02", "1000", "elevated"),
            case("incomplete-record", "SUP-DEMO-03", "2000", "elevated", "reject"),
        ),
        form=source.PACK.form,
        observed=(
            ObservedField(
                name="risk",
                label="Risk tier",
                path=["risk_tier"],
                choices=[
                    Choice(value="standard", label="Standard"),
                    Choice(value="elevated", label="Elevated"),
                ],
            ),
        ),
        build_input=source.PACK.build_input,
    )


def test_a_type_with_no_rule_block_has_no_rule_step():
    pack = _rule_free_pack()
    # The registry accepts it as a type, and the real preflight accepts it for a rehearsal.
    type_packs.check(pack)
    assert rehearsal.shape_problems(pack, {"registry-check": object()}) == []
    assert rehearsal.applicable(pack) == {"draft": False, "rule": False}
    plan = rehearsal.plan(pack)
    assert plan["applicable"] == {"draft": False, "rule": False}
    assert plan["approval"] == {
        "name": "standard-record",
        "form": {"supplier_id": "SUP-DEMO-01", "annual_spend": "500"},
        "inputs": {"supplier_id": "SUP-DEMO-01", "annual_spend": 500},
        "expected": {"risk_tier": "standard"},
    }
    assert plan["returned"]["name"] == "incomplete-record"
    assert plan["waiting"]["name"] == "elevated-record"
    # No step that needs a rule or a draft may be called passed for it.
    neither = plan["applicable"]
    assert rehearsal.inventory("rule", 7, neither, "not_applicable") == ["step07-result.json"]
    assert "step09-run-rule-receipt.png" not in rehearsal.inventory("approved", 9, neither)


def test_a_type_whose_request_form_has_no_fields_is_refused():
    assert _unfit(lambda pack: replace(pack, form=())) == ["The type's request form has no fields."]


DEFAULTS = {"supplier_id": "SUP-DEMO-01", "annual_spend": "1000"}


def test_the_examples_used_each_change_a_form_field_from_its_default():
    pack = _pack()
    assert {item.name: item.default for item in pack.form} == DEFAULTS
    used = rehearsal.examples(pack)
    assert {key: case.name for key, case in used.items()} == {
        "approval": "standard-below-threshold",
        "returned": "return-missing-documents",
        "waiting": "enhanced-by-region",
    }

    # With the first approval and the first return asking only for the defaults, the next
    # ones that change a field are used.
    def first_ones_default(pack):
        changed = {"standard-below-threshold", "return-missing-documents"}
        cases = tuple(
            case.model_copy(update={"form": dict(DEFAULTS)}) if case.name in changed else case
            for case in pack.cases
        )
        return replace(pack, cases=cases)

    later = rehearsal.examples(first_ones_default(pack))
    assert {key: case.name for key, case in later.items()} == {
        "approval": "enhanced-by-spend",
        "returned": "return-missing-documents-standard",
        "waiting": "enhanced-by-region",
    }


def test_a_type_whose_examples_all_ask_for_the_form_s_defaults_is_refused():
    def all_default(pack):
        cases = tuple(case.model_copy(update={"form": dict(DEFAULTS)}) for case in pack.cases)
        return replace(pack, cases=cases)

    assert rehearsal.examples(all_default(_pack())) is None
    assert _unfit(all_default) == [
        "The type's example cases must include an approval and a return that change at "
        "least one form field from the form's default."
    ]

    # An approval that changes a field is not enough without such a return.
    def returns_default(pack):
        cases = tuple(
            case.model_copy(update={"form": dict(DEFAULTS)}) if case.action == "reject" else case
            for case in pack.cases
        )
        return replace(pack, cases=cases)

    assert len(_unfit(returns_default)) == 1


def test_an_optional_rule_block_missing_from_one_accepted_graph_is_handled():
    pack = _pack()
    whole = pack.descriptor.templates()[0]
    rule = next(role for role in pack.descriptor.roles if role.kind == "logic")
    without = SimpleNamespace(nodes=[node for node in whole.nodes if node.id != rule.node])
    assert len(without.nodes) == len(whole.nodes) - 1
    fits = _stand_in(pack, templates=lambda: (whole, without))
    assert rehearsal.shape_problems(fits, _starters()) == []


def _unfit(change) -> list[str]:
    return rehearsal.shape_problems(change(_pack()), _starters())


def test_cases_that_keep_whole_requests_are_refused_and_never_selected_as_nothing():
    def whole_requests(pack):
        cases = tuple(
            case.model_copy(update={"form": None, "inputs": {"supplier_id": "x"}})
            for case in pack.cases
        )
        return replace(pack, cases=cases)

    assert _unfit(whole_requests) == [
        "The type's example cases must include an approval and a return that keep form values."
    ]


def test_a_type_with_no_graph_that_holds_every_optional_block_is_refused():
    pack = _pack()
    kind = pack.descriptor
    short = tuple(graph for graph in kind.variants if len(graph.nodes) < len(kind.roles))
    assert len(short) == 1
    assert rehearsal.shape_problems(_stand_in(pack, templates=lambda: short), _starters()) == [
        "None of the type's accepted graphs holds every optional block."
    ]


def test_a_case_that_states_no_expected_value_is_refused():
    def silent(pack):
        cases = tuple(case.model_copy(update={"expected": {}}) for case in pack.cases)
        return replace(pack, cases=cases)

    assert _unfit(silent) == [
        f"The example case {name} states no expected value."
        for name in ("standard-below-threshold", "return-missing-documents", "enhanced-by-region")
    ]


def _request(form, extra):
    return {"supplier_id": form["supplier_id"], "annual_spend": int(form["annual_spend"]), **extra}


def test_a_request_that_changes_at_a_sampled_moment_is_refused():
    def at_once(pack):
        return replace(pack, build_input=lambda form, now: _request(form, {"at": now}))

    def in_a_later_year(pack):
        late = lambda form, now: _request(form, {"late": True} if now >= "2030" else {})  # noqa: E731
        return replace(pack, build_input=late)

    for change in (at_once, in_a_later_year):
        assert _unfit(change) == [
            f"The request the example case {name} builds depends on the time it is built."
            for name in (
                "standard-below-threshold",
                "return-missing-documents",
                "enhanced-by-region",
            )
        ]


def test_time_independence_is_sampled_and_the_stated_shape_says_so():
    """A request that changes only after the last moment sampled is not caught."""

    def after_the_sample(pack):
        late = lambda form, now: _request(form, {"late": True} if now >= "2040" else {})  # noqa: E731
        return replace(pack, build_input=late)

    assert rehearsal.MOMENTS[-1] < "2040"
    assert _unfit(after_the_sample) == []
    assert "That is a sample, not a proof that the request never depends on the time." in (
        " ".join(rehearsal.SUPPORTED_SHAPE.split())
    )


def test_an_expected_value_below_the_top_level_of_the_packet_is_refused():
    def nested(pack):
        observed = tuple(
            item.model_copy(update={"path": [*item.path, "inner"]}) for item in pack.observed
        )
        return replace(pack, observed=observed)

    problems = _unfit(nested)
    assert len(problems) == 3 and all("is not a top-level field" in line for line in problems)


def test_a_rule_block_that_does_not_pin_the_newest_shipped_version_is_refused():
    def newer(pack):
        return replace(pack, rules=(*pack.rules, pack.rules[0].model_copy(update={"version": 2})))

    assert _unfit(newer) == [
        "A rule block does not pin the newest version of its rule that the type ships."
    ]


def test_the_help_states_the_supported_shape_and_how_to_select_types():
    shown = " ".join(rehearsal.build_parser().format_help().split())
    for line in (
        "Supported shape. The type must fit all of this, or the rehearsal refuses to start:",
        "3. Every workflow ID the rehearsal derives from the type's ID is a valid workflow ID.",
        "5. Its request form has at least one field.",
        "change at least one form field from its default.",
        "6. The rehearsal uses three of those examples: the first such approval, the first such "
        "return and, for the request it leaves waiting, the last such approval.",
        "Only these three are sampled for time",
        "That is a sample, not a proof that the request never depends on the time.",
        "They need not state what the rule recommends",
        "are then reported as not applicable and are never counted as passed.",
        "Repeat --type to exercise multiple types sequentially on the same port.",
    ):
        assert line in shown, line
    assert len(rehearsal.MOMENTS) == 5
    assert (rehearsal.MOMENTS[0][:4], rehearsal.MOMENTS[-1][:4]) == ("2026", "2031")


# No secret reaches a step ----------------------------------------------------------------------


class _Child:
    """Stands in for a started step, so the test starts no process."""

    started: list[dict] = []
    answer = ""
    stdin = stdout = None
    returncode = 0

    def __init__(self, command, **settings):
        _Child.started.append({"command": command, **settings})

    def communicate(self, payload=None, timeout=None):
        if payload is not None:
            _Child.started[-1]["payload"] = payload
        return _Child.answer, None


@pytest.fixture
def children(monkeypatch):
    _Child.started = []
    _Child.answer = ""
    monkeypatch.setattr(subprocess, "Popen", _Child)
    return _Child


def test_a_step_is_given_neither_the_store_key_nor_a_diagnostic_switch(monkeypatch, children):
    for name, value in FORBIDDEN.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SOME_OTHER_CREDENTIAL", "credential-marker")
    monkeypatch.setenv("XDG_CACHE_HOME", "/synthetic/cache")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/synthetic/lib")
    for module in (rehearsal, pricing_rehearsal):
        children.started.clear()
        assert module.run_command(["node", "part"], "", threading.Event()) == (0, "")
        (settings,) = children.started
        given = settings["env"]
        assert not set(given) & {*FORBIDDEN, "SOME_OTHER_CREDENTIAL"}
        assert not {"store-key-marker", "credential-marker"} & set(given.values())
        assert given["LANGSMITH_TRACING"] == "false" and given["LANGCHAIN_TRACING_V2"] == "false"
        assert given["PATH"] == os.environ["PATH"]
        # What a browser and its tools need to find themselves on Linux is passed on.
        assert given["XDG_CACHE_HOME"] == "/synthetic/cache"
        assert given["LD_LIBRARY_PATH"] == "/synthetic/lib"
    allowed = pricing_rehearsal.CHILD_ENVIRONMENT
    assert not [name for name in allowed if "KEY" in name or "TOKEN" in name or "SECRET" in name]


def test_an_installed_project_is_given_neither_the_store_key_nor_a_diagnostic_switch(
    monkeypatch, tmp_path
):
    for name, value in FORBIDDEN.items():
        monkeypatch.setenv(name, value)
    given = rehearsal._environment(tmp_path)
    assert not set(given) & set(FORBIDDEN)
    assert "store-key-marker" not in given.values()


def test_a_part_is_sent_only_its_own_codes_and_its_kept_output_holds_no_secret(
    monkeypatch, tmp_path, children
):
    """What this proves: `run_part` sends a part only the codes of its own roles, and
    replaces every access code and the store key in the part's output before it writes the
    log or hands the output back. Remove that replacement and this test fails.

    What it does not prove: the test harness forbids starting a process, so the part here
    is a stand-in that returns the text. No real child ran, so this says nothing about what
    a real child is given or prints. The environment a child is given is checked by the
    test above, also with a stand-in; that no kept file of a real run holds a secret is
    checked by the rehearsal itself, when the parent searches what was kept.
    """
    codes = {role: f"synthetic-access-code-of-{role}" for role in PERMISSIONS}
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY", "store-key-marker")
    # The part prints every code and the key, as a child with a diagnostic switch might.
    children.answer = "said " + " ".join(codes.values()) + " and store-key-marker\n"
    done = rehearsal.run_part(
        "step16-worker",
        ["python", "part"],
        ("developer", "reviewer"),
        60,
        codes=codes,
        stopped=threading.Event(),
        evidence=tmp_path,
    )
    assert json.loads(children.started[0]["payload"]) == {
        "developer": "synthetic-access-code-of-developer",
        "reviewer": "synthetic-access-code-of-reviewer",
    }
    kept = (tmp_path / "step16-worker.log").read_text(encoding="utf-8")
    assert done == (0, kept)
    assert kept == "said " + " ".join(["[redacted]"] * 6) + " and [redacted]\n"
    assert rehearsal.holding_a_secret([tmp_path], [*codes.values(), "store-key-marker"]) == []


def test_a_part_with_no_role_is_sent_no_code(tmp_path, children):
    codes = {role: f"synthetic-access-code-of-{role}" for role in PERMISSIONS}
    rehearsal.run_part(
        "step01-starter",
        ["python", "part"],
        (),
        60,
        codes=codes,
        stopped=threading.Event(),
        evidence=tmp_path,
    )
    assert children.started[0]["payload"] == ""


def test_the_parent_finds_a_code_left_in_a_kept_file_and_skips_installed_packages(tmp_path):
    evidence, work = tmp_path / "evidence", tmp_path / "work"
    (evidence).mkdir()
    (work / "export-abc" / "project" / "vendor").mkdir(parents=True)
    (evidence / "screens.log").write_text("nothing here")
    (evidence / "step09-run.json").write_text('{"note": "code-of-the-analyst"}')
    (work / "export-abc" / "project" / "worker.sqlite").write_bytes(b"\x00store-key-marker\x00")
    (work / "export-abc" / "project" / "vendor" / "wheel.whl").write_text("code-of-the-analyst")
    found = rehearsal.holding_a_secret(
        [evidence, work], ["code-of-the-analyst", "store-key-marker", ""]
    )
    assert sorted(found) == ["export-abc/project/worker.sqlite", "step09-run.json"]


# The starter -----------------------------------------------------------------------------------


def test_the_starter_commands_scaffold_validate_and_test_the_named_type_in_order():
    commands = rehearsal.starter_commands("ticket-desk")
    assert commands == [
        "workflow-studio init ticket-desk --template ticket-desk",
        "cd ticket-desk",
        "workflow-studio validate workflow.bundle.json",
        "workflow-studio test",
    ]
    page = "Intro.\n\n```sh\n" + "\n".join(commands) + "\n```\n"
    assert rehearsal.missing_from_quickstart(page, commands) == []
    assert rehearsal.missing_from_quickstart(page.replace("validate", "check"), commands) == [
        "workflow-studio validate workflow.bundle.json",
        "workflow-studio test",
    ]
    # Every command is there, but the folder is entered before it exists.
    swapped = "```sh\n" + "\n".join([commands[1], commands[0], *commands[2:]]) + "\n```\n"
    assert rehearsal.missing_from_quickstart(swapped, commands) == commands[1:]


def test_a_scaffolded_bundle_must_be_pinned_to_the_type_that_was_asked_for():
    wanted = {"id": "ticket-desk", "version": 1, "digest": "a" * 64}
    assert rehearsal.pin_problem(dict(wanted), wanted) is None
    for installed in (None, {**wanted, "id": "other-type"}, {**wanted, "digest": "b" * 64}):
        assert rehearsal.pin_problem(installed, wanted) == (
            "The scaffolded bundle is not pinned to the type that was asked for."
        )


def test_a_starter_report_that_matches_its_own_review_cases_passes():
    assert rehearsal.starter_problems(_report(), SUITE) == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda r: r.update(passed=False), "The starter's own test did not pass."),
        (lambda r: r.update(forbidden_attempts=1), "The starter attempted a forbidden call."),
        (
            lambda r: r["cases"][0].update(status="completed"),
            "Request small did not pause for review.",
        ),
        (lambda r: r["cases"][1].update(passed=False), "Request large did not pass."),
        (
            lambda r: r["review_cases"][2].update(status="completed"),
            "Case incomplete ended completed, not rejected.",
        ),
        (
            lambda r: r["review_cases"][0].update(exercise="reject"),
            "Case small was exercised as reject, not approve.",
        ),
        (lambda r: r["review_cases"][1].update(passed=False), "Case large did not pass."),
        (lambda r: r["review_cases"].pop(), "The starter ran other cases than its own."),
        (
            lambda r: r["cases"].append(dict(r["cases"][0])),
            "The starter's report repeats a case.",
        ),
        (
            lambda r: r["review_cases"].append(dict(r["review_cases"][2])),
            "The starter's report repeats a case.",
        ),
    ],
)
def test_a_starter_report_that_departs_from_its_review_cases_is_named(change, problem):
    report = _report()
    change(report)
    assert problem in rehearsal.starter_problems(report, SUITE)


def test_a_starter_without_an_approval_and_a_return_does_not_prove_both_decisions():
    suite = {"version": 1, "cases": SUITE["cases"][:2]}
    report = _report()
    report["cases"].pop()
    report["review_cases"].pop()
    assert rehearsal.starter_problems(report, suite) == [
        "The starter's cases must include an approval and a return."
    ]


# The worker ------------------------------------------------------------------------------------

# A worker report in which every check came out as it must, written out here.
GOOD_WORKER = {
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
# For each check, a way it can come out wrong.
BAD_WORKER = {
    "paused_for_review": False,
    "intent_rows_before_approval": 0,
    "effect_rows_before_approval": 1,
    "consumed_before_approval": True,
    "independent_reviewer": False,
    "state": "awaiting_review",
    "approved": False,
    "studio_run_approved": False,
    "effect_rows_after_approval": 0,
    "effect_keyed_to_approved_run": False,
    "consumed_once": False,
    "repeat_consumed": [False, True, False],
    "effect_rows_after_repeats": 2,
    "same_run": False,
    "local_intents": 2,
    "runs_admitted": 2,
    "result_matches_studio": False,
    "ai_fields_saved": ["ai_summary"],
    "files_holding_a_code": ["worker.py"],
    "addresses_not_local": ["example.test"],
}


def test_the_worker_report_passes_only_when_every_check_came_out_as_it_must():
    assert rehearsal.worker_problems(GOOD_WORKER) == []
    assert set(BAD_WORKER) == set(GOOD_WORKER) and len(GOOD_WORKER) == 20
    for key, wrong in BAD_WORKER.items():
        assert rehearsal.worker_problems({**GOOD_WORKER, key: wrong}) == [key], key
        missing = {name: held for name, held in GOOD_WORKER.items() if name != key}
        assert rehearsal.worker_problems(missing) == [key], key


def test_the_worker_s_store_is_read_for_itself(tmp_path):
    import sqlite3

    database = tmp_path / "worker.sqlite"
    with sqlite3.connect(database) as store:
        store.executescript(
            "CREATE TABLE intents (request_key TEXT, run_id TEXT);"
            "CREATE TABLE effects (run_id TEXT, fields TEXT);"
            "INSERT INTO intents VALUES ('key-one', 'run_a');"
        )
    assert rehearsal.stored_rows(database) == (1, [])
    with sqlite3.connect(database) as store:
        store.execute("INSERT INTO effects VALUES ('run_a', '{}')")
    assert rehearsal.stored_rows(database) == (1, ["run_a"])


# The whole journey, or no pass -----------------------------------------------------------------


def test_the_inventory_of_every_step_is_the_one_written_out_here():
    for applies in (BOTH, {"draft": True, "rule": False}):
        for number, key in enumerate(KEYS, start=1):
            assert rehearsal.inventory(key, number, applies) == _files(
                key, number, applies, "passed"
            )
    assert set(rehearsal.INVENTORY) == set(KEYS)
    assert rehearsal.inventory("rule", 7, BOTH, "not_applicable") == ["step07-result.json"]


def test_the_whole_journey_with_its_evidence_on_disk_passes(tmp_path):
    steps = _journey(tmp_path)
    assert rehearsal.journey_problems(steps, tmp_path, BOTH) == []
    outcome = rehearsal.Outcome(steps=steps, completed=True)
    assert rehearsal.verdict(outcome, tmp_path, BOTH) == []
    assert rehearsal.closing_line(steps, "ticket-desk", 8791, tmp_path) == (
        f"16 steps passed for the ticket-desk type. Loopback port 8791 closed. "
        f"Evidence in {tmp_path}."
    )
    # What is listed for each step is its inventory, not the one file the step reported.
    listed = rehearsal.with_inventory(steps, BOTH)
    assert listed[1]["files"] == ["step02-result.json", "step02-builder.png", "step02-draft.json"]
    assert rehearsal.step_lines(listed)[1].endswith(
        "(step02-result.json, step02-builder.png, step02-draft.json)"
    )


def test_a_shorter_journey_numbered_in_order_does_not_pass(tmp_path):
    steps = _journey(tmp_path)
    # A starter, no browser steps at all, and a worker numbered 2.
    short = [steps[0], {**steps[-1], "number": 2}]
    problems = rehearsal.journey_problems(short, tmp_path, BOTH)
    assert len(problems) == 15
    assert problems[0].startswith("Step 2 is missing or out of place:")
    # The first three steps alone, each as it should be.
    assert len(rehearsal.journey_problems(steps[:3], tmp_path, BOTH)) == 13
    assert rehearsal.journey_problems([], tmp_path, BOTH)[0].startswith("Step 1 is missing")


def test_the_files_a_step_must_keep_are_not_taken_from_what_it_reports(tmp_path):
    steps = _journey(tmp_path)
    # Every step says it kept one copied file. Nothing it says changes what must be on disk.
    (tmp_path / "copied.json").write_text('{"passed": true}', encoding="utf-8")
    for step in steps:
        step["files"] = ["copied.json"]
    assert rehearsal.journey_problems(steps, tmp_path, BOTH) == []
    # With every result file replaced by that copy, no step has a result of its own.
    for number in range(1, 17):
        own = rehearsal.inventory(KEYS[number - 1], number, BOTH)[0]
        (tmp_path / own).write_text('{"passed": true}', encoding="utf-8")
    problems = rehearsal.journey_problems(steps, tmp_path, BOTH)
    assert len(problems) == 16
    assert all("has no result file of its own" in line for line in problems)


@pytest.mark.parametrize(
    "written",
    [
        b"",
        b"\x89PNG\r\n\x1a\n",
        b"\x89PNG\r\n\x1a\n" + b"synthetic picture, and more of it, but no header",
        # A header with no width.
        PNG[:16] + struct.pack(">II", 0, 1) + PNG[24:],
        # A header and nothing drawn.
        PNG[:33] + _chunk(b"IEND", b""),
        # A place for picture data that holds none.
        PNG[:33] + _chunk(b"IDAT", b"") + _chunk(b"IEND", b""),
        # Picture data that cannot be read.
        PNG[:33] + _chunk(b"IDAT", b"not compressed picture data") + _chunk(b"IEND", b""),
        # Picture data for fewer rows than the header says.
        PNG[:16] + struct.pack(">II", 1, 5) + PNG[24:],
        # Cut off before its end.
        PNG[:-12],
        b"not a picture at all",
    ],
)
def test_a_picture_must_have_a_size_picture_data_and_an_end(tmp_path, written):
    steps = _journey(tmp_path)
    (tmp_path / "step02-builder.png").write_bytes(written)
    assert rehearsal.journey_problems(steps, tmp_path, BOTH) == [
        "Step 2 did not keep step02-builder.png as a file of its kind: "
        "An analyst builds a separately named workflow of the type in the browser"
    ]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda s, e: s[4].update(name="Something else"), "Step 5 is missing or out of place:"),
        (lambda s, e: s[4].update(key="other"), "Step 5 is missing or out of place:"),
        (
            lambda s, e: (
                s[4].update(status="failed"),
                (e / "step05-result.json").write_text(
                    '{"step": 5, "key": "uncertified", "status": "failed"}'
                ),
            ),
            "Step 5 failed:",
        ),
        (
            lambda s, e: (e / "step05-read-only.png").unlink(),
            "Step 5 did not keep step05-read-only.png as a file of its kind:",
        ),
        (
            lambda s, e: (e / "step05-result.json").unlink(),
            "Step 5 did not keep step05-result.json as a file of its kind:",
        ),
        (
            lambda s, e: (e / "step05-result.json").write_text("not json"),
            "Step 5 did not keep step05-result.json as a file of its kind:",
        ),
        (
            lambda s, e: (e / "step06-gate.json").write_text(""),
            "Step 6 did not keep step06-gate.json as a file of its kind:",
        ),
        (
            lambda s, e: (e / "step15-project.zip").write_bytes(b"not an archive"),
            "Step 15 did not keep step15-project.zip as a file of its kind:",
        ),
        (
            # Another step's result under this step's name.
            lambda s, e: (e / "step05-result.json").write_text(
                (e / "step04-result.json").read_text()
            ),
            "Step 5 has no result file of its own:",
        ),
        (
            lambda s, e: (e / "step05-result.json").write_text(
                '{"step": 5, "key": "uncertified", "status": "failed"}'
            ),
            "Step 5 has no result file of its own:",
        ),
        (
            lambda s, e: (e / "step16-worker.json").write_text(
                '{"step": 16, "key": "worker", "passed": false, "problems": []}'
            ),
            "Step 16 has no result file of its own:",
        ),
        (
            lambda s, e: (e / "step01-starter.json").write_text(
                '{"step": 1, "key": "starter", "passed": true, "problems": ["x"]}'
            ),
            "Step 1 has no result file of its own:",
        ),
        (lambda s, e: s.append(dict(s[-1])), "More steps were reported than the journey has."),
    ],
)
def test_a_step_that_is_not_what_the_journey_requires_is_named(tmp_path, change, problem):
    steps = _journey(tmp_path)
    change(steps, tmp_path)
    problems = rehearsal.journey_problems(steps, tmp_path, BOTH)
    assert len(problems) == 1 and problems[0].startswith(problem), problems


def test_a_step_reported_with_no_status_is_named_twice(tmp_path):
    steps = _journey(tmp_path)
    steps[4]["status"] = None
    problems = rehearsal.journey_problems(steps, tmp_path, BOTH)
    assert [line[:42] for line in problems] == [
        "Step 5 was reported as None, not passed: A",
        "Step 5 has no result file of its own: An a",
    ]


def test_a_step_that_does_not_apply_is_never_counted_as_passed(tmp_path):
    neither = {"draft": False, "rule": False}
    steps = _journey(tmp_path, neither)
    skipped = [step for step in steps if step["status"] == "not_applicable"]
    assert [step["key"] for step in skipped] == ["draft_refused", "rule", "draft_labelled"]
    assert rehearsal.journey_problems(steps, tmp_path, neither) == []
    assert rehearsal.closing_line(steps, "ticket-desk", 8791, tmp_path).startswith(
        "13 steps passed and 3 did not apply for the ticket-desk type."
    )
    assert rehearsal.step_lines(steps)[2].startswith("Step 3 not applicable: AI text wired")
    rehearsal.write_steps(tmp_path, steps)
    kept = json.loads((tmp_path / "steps.json").read_text(encoding="utf-8"))
    assert (kept["passed"], kept["not_applicable"], kept["failed"]) == (13, 3, 0)
    assert kept["steps"] == steps
    # Called passed for a type that has no such part, or skipped for a type that has it.
    claimed = [dict(step, status="passed") for step in steps]
    assert len(rehearsal.journey_problems(claimed, tmp_path, neither)) == 6
    # Skipped for a type that has the part: it is not passed, and its files are not there.
    # Nor are the rule receipts that three other steps keep for a type with a rule.
    problems = rehearsal.journey_problems(steps, tmp_path, BOTH)
    assert len(problems) == 9 and "was reported as not_applicable, not passed" in problems[0]
    assert problems[1].startswith("Step 3 did not keep step03-draft-saved.png")


def _parts(evidence: Path, screens: str | None = None, worker: int = 0, sent: list | None = None):
    """Stand in for the three parts: each keeps its files and answers as a real one would."""
    steps = _journey(evidence)

    def run_step(name, command, roles, timeout):
        if sent is not None:
            sent.append((name, roles, command[:2]))
        if name == "step01-starter":
            return 0, ""
        if name == "screens":
            summary = {
                "steps": steps[1:-1],
                "failedAt": None,
                "workflowId": "rehearsal-ticket-desk",
                "archive": "project.zip",
            }
            return 0, "noise\n" + (screens if screens is not None else json.dumps(summary))
        assert "--workflow" in command
        return worker, ""

    return run_step


def _driven(evidence: Path, run_step, **options) -> rehearsal.Outcome:
    outcome = rehearsal.Outcome()
    rehearsal.run_driver(
        lambda: rehearsal.drive(
            run_step, evidence, ["part"], "http://127.0.0.1:8791", evidence, **options
        ),
        outcome,
    )
    return outcome


def test_the_three_parts_in_order_make_the_whole_journey_each_with_its_own_roles(tmp_path):
    sent: list = []
    outcome = _driven(tmp_path, _parts(tmp_path, sent=sent))
    assert outcome.completed and outcome.errors == []
    assert [step["number"] for step in outcome.steps] == list(range(1, 17))
    assert rehearsal.verdict(outcome, tmp_path, BOTH) == []
    assert sent == [
        ("step01-starter", (), ["part", "--part"]),
        (
            "screens",
            ("developer", "analyst", "release-owner", "requester", "reviewer", "rule-owner"),
            ["node", "studio-ui/tests/type-rehearsal.browser.mjs"],
        ),
        ("step16-worker", ("developer", "reviewer"), ["part", "--part"]),
    ]


def test_a_caller_that_wraps_the_browser_part_gets_its_steps_and_never_the_whole_journey(
    tmp_path,
):
    sent: list = []
    outcome = _driven(
        tmp_path,
        _parts(tmp_path, sent=sent),
        screens=["node", "other-entry.mjs", "--breakage", "x"],
        starter=False,
    )
    assert [name for name, _, _ in sent] == ["screens"]
    assert sent[0][2] == ["node", "other-entry.mjs"]
    assert [step["number"] for step in outcome.steps] == list(range(2, 16))
    assert rehearsal.verdict(outcome, tmp_path, BOTH)


@pytest.mark.parametrize(
    "summary", ["null", "[]", "not json", "", '{"steps": null}', '{"steps": [1]}']
)
def test_a_browser_part_that_gives_no_summary_fails_the_rehearsal(tmp_path, summary):
    outcome = _driven(tmp_path, _parts(tmp_path, screens=summary))
    assert not outcome.completed
    assert outcome.errors == ["The browser part gave no summary."]
    assert [step["key"] for step in outcome.steps] == ["starter"]
    assert rehearsal.verdict(outcome, tmp_path, BOTH)


def test_a_browser_part_that_reports_fewer_steps_fails_and_no_worker_is_run(tmp_path):
    steps = _journey(tmp_path)
    short = json.dumps({"steps": steps[1:3], "failedAt": None, "workflowId": "w", "archive": "a"})
    sent: list = []
    outcome = _driven(tmp_path, _parts(tmp_path, screens=short, sent=sent))
    assert [name for name, _, _ in sent] == ["step01-starter", "screens"]
    problems = rehearsal.verdict(outcome, tmp_path, BOTH)
    assert len(problems) == 13 and problems[0].startswith("Step 4 is missing or out of place:")


def test_a_failed_worker_fails_the_rehearsal(tmp_path):
    outcome = _driven(tmp_path, _parts(tmp_path, worker=1))
    problems = rehearsal.verdict(outcome, tmp_path, BOTH)
    assert [line[:38] for line in problems] == [
        "Step 16 failed: The exported worker re",
        "Step 16 has no result file of its own:",
    ]


@pytest.mark.parametrize(
    "error", [AttributeError("no such field"), KeyError("steps"), ValueError()]
)
def test_whatever_stops_the_driver_reaches_the_foreground_caller(tmp_path, error):
    def broken(name, command, roles, timeout):
        raise error

    outcome = _driven(tmp_path, broken)
    assert not outcome.completed
    assert outcome.errors and type(error).__name__ in outcome.errors[0]
    assert rehearsal.verdict(outcome, tmp_path, BOTH)


def test_a_driver_that_ends_early_without_an_error_is_not_a_pass(tmp_path):
    outcome = rehearsal.Outcome(steps=_journey(tmp_path), completed=False)
    assert rehearsal.verdict(outcome, tmp_path, BOTH) == ["The rehearsal did not run to its end."]


# Shutdown --------------------------------------------------------------------------------------


@pytest.mark.parametrize("stop", [RuntimeError("the server failed"), KeyboardInterrupt()])
def test_the_folder_is_removed_and_the_port_checked_on_an_error_and_on_an_interrupt(tmp_path, stop):
    problems: list[str] = []
    kept, checked = [], []

    def still_open(port):
        checked.append(port)
        return True

    with pytest.raises(type(stop)):
        with rehearsal.owned(tmp_path, 8791, problems, still_open) as work:
            kept.append(work)
            (work / "starter-abc").mkdir()
            (work / "starter-abc" / "file").write_text("left by an interrupted part")
            raise stop
    assert kept[0].parent == tmp_path and not kept[0].exists()
    assert list(tmp_path.iterdir()) == []
    assert checked == [8791]
    assert problems == ["The rehearsal port is still open"]


def test_a_closed_port_and_a_removed_folder_leave_nothing_to_report(tmp_path):
    problems: list[str] = []
    with rehearsal.owned(tmp_path, 8791, problems, lambda port: False) as work:
        assert work.is_dir()
    assert problems == [] and list(tmp_path.iterdir()) == []


def test_evidence_stays_in_a_new_folder_under_the_scratch_directory(tmp_path):
    scratch = tmp_path / ".demo-tmp"
    scratch.mkdir()
    assert rehearsal.evidence_problem(scratch / "run-1", scratch) is None
    assert rehearsal.evidence_problem(tmp_path / "elsewhere", scratch) is not None
    (scratch / "run-2").mkdir()
    assert rehearsal.evidence_problem(scratch / "run-2", scratch) is not None


# The breakage check ----------------------------------------------------------------------------

BROKEN = {
    "name": "packet-field-removed",
    "what": "One field is missing from the reviewer's packet",
    "step": "approved",
    "must": {
        "region": "the review packet shown to the reviewer",
        "kind": "row missing",
        "row": "@row",
    },
}
# What the browser part prints when that breakage was caught as declared.
CAUGHT = {
    "applied": [{"row": "supplier_name"}],
    "difference": {
        "region": "the review packet shown to the reviewer",
        "part": "every field, where it came from and its value",
        "kind": "row missing",
        "row": "supplier_name",
    },
}


def _stopped_at(number: int, key: str, unclean: tuple[str, ...] = ()) -> SimpleNamespace:
    steps = [{"number": n, "key": k, "status": "passed"} for n, k in enumerate(KEYS[1:], start=2)][
        : number - 2
    ]
    return SimpleNamespace(
        steps=[*steps, {"number": number, "key": key, "status": "failed"}], unclean=list(unclean)
    )


def test_a_breakage_is_caught_when_it_applied_and_the_declared_difference_was_reported():
    row = breakage_check.judged(BROKEN, _stopped_at(9, "approved"), CAUGHT)
    assert row["ok"] is True and row["wrong"] == []
    assert (row["must_fail_at_step"], row["failed_at_step"]) == (9, 9)
    assert row["must_differ"] == {
        "region": "the review packet shown to the reviewer",
        "kind": "row missing",
        "row": "supplier_name",
    }
    assert breakage_check.table([row]) == [
        "breakage | must fail at | failed at | result",
        "packet-field-removed | step 9 | step 9 | as it must",
    ]


def test_a_wrong_fault_in_the_right_region_is_not_credited():
    """The breakage keeps its name and leaves every field in place: only the draft's label
    is changed. The step fails in the same region, and that is not the declared difference."""
    other = {
        "applied": [{"row": "supplier_name"}],
        "difference": {
            "region": "the review packet shown to the reviewer",
            "part": "every field, where it came from and its value",
            "kind": "cell differs",
            "row": "ai_summary",
            "cell": 1,
            "shown": "derived",
            "held": "AI draft",
        },
    }
    row = breakage_check.judged(BROKEN, _stopped_at(9, "approved"), other)
    assert row["ok"] is False
    assert row["wrong"] == ["the rehearsal reported another difference"]
    assert breakage_check.table([row])[1] == (
        "packet-field-removed | step 9 | step 9 | NOT AS IT MUST: "
        "the rehearsal reported another difference"
    )
    # The right kind of difference on another row is not credited either.
    another_row = {**CAUGHT, "difference": {**CAUGHT["difference"], "row": "region"}}
    assert breakage_check.judged(BROKEN, _stopped_at(9, "approved"), another_row)["wrong"] == [
        "the rehearsal reported another difference"
    ]


def test_a_breakage_that_changed_nothing_did_not_apply():
    nothing = {**CAUGHT, "applied": []}
    row = breakage_check.judged(BROKEN, _stopped_at(9, "approved"), nothing)
    assert row["ok"] is False and row["wrong"] == ["did not apply"]
    # A report that holds nothing does not say that anything changed.
    for empty in ([{}], [{"row": ""}], [{"row": None}], ["changed"]):
        row = breakage_check.judged(
            BROKEN, _stopped_at(9, "approved"), {**CAUGHT, "applied": empty}
        )
        assert row["ok"] is False and row["wrong"] == ["did not apply"], empty
    # A report that does not say which field it removed cannot be matched.
    vague = {**CAUGHT, "applied": [{"changed": True}]}
    assert breakage_check.judged(BROKEN, _stopped_at(9, "approved"), vague)["wrong"] == [
        "its report does not say what it changed"
    ]
    assert breakage_check.judged(BROKEN, _stopped_at(9, "approved"), None)["ok"] is False


@pytest.mark.parametrize(
    "left",
    [
        "The rehearsal port is still open",
        "The rehearsal's own folder could not be removed: /synthetic/type-rehearsal-x",
        "A kept file holds an access code or the store key: screens.log",
        "Interrupted by signal 2 before the rehearsal finished",
    ],
)
def test_a_run_that_left_something_behind_is_never_as_it_must(left):
    row = breakage_check.judged(BROKEN, _stopped_at(9, "approved", (left,)), CAUGHT)
    assert row["ok"] is False and row["wrong"] == [f"left behind: {left}"]


@pytest.mark.parametrize(
    ("run", "wrong"),
    [
        (_stopped_at(8, "activate"), ["failed at step 8"]),
        (
            SimpleNamespace(
                steps=[
                    {"number": n, "key": k, "status": "passed"}
                    for n, k in enumerate(KEYS[1:-1], start=2)
                ],
                unclean=[],
            ),
            ["no step failed"],
        ),
    ],
)
def test_a_breakage_that_fails_another_step_or_none_is_not_credited(run, wrong):
    assert breakage_check.judged(BROKEN, run, CAUGHT)["wrong"] == wrong


def test_a_breakage_is_not_caught_if_an_earlier_step_failed_too():
    run = _stopped_at(9, "approved")
    run.steps[2]["status"] = "failed"
    assert breakage_check.judged(BROKEN, run, CAUGHT)["wrong"] == [
        "failed at step 4",
        "another step failed too",
    ]


def test_a_declared_difference_is_matched_key_by_key():
    seen = {
        "region": "the request status shown to the requester",
        "kind": "cell differs",
        "row": "Awaiting review",
        "cell": 2,
        "shown": "A reviewer must decide by 19:10 UTC on Jan 1, 1900.",
        "held": "A reviewer must decide by 19:10 UTC.",
    }
    region = {"region": "the request status shown to the requester", "kind": "cell differs"}
    assert breakage_check.differs_as({**region, "cell": 2, "shown_has": "on Jan 1, 1900"}, seen)
    assert breakage_check.differs_as({**region, "held_starts": "A reviewer must decide by"}, seen)
    assert not breakage_check.differs_as({**region, "cell": 3}, seen)
    assert not breakage_check.differs_as({**region, "shown_has": "on Jan 2"}, seen)
    assert not breakage_check.differs_as({**region, "shown": None}, seen)
    assert not breakage_check.differs_as({**region, "kind": "row missing"}, seen)
    assert not breakage_check.differs_as(
        {"region": "the run summary", "kind": "cell differs"}, seen
    )
    # A declaration that names no region or control, or no kind, matches nothing.
    assert not breakage_check.differs_as({"kind": "cell differs"}, seen)
    assert not breakage_check.differs_as({"region": seen["region"]}, seen)
    assert not breakage_check.differs_as(region, None)
    # A value that must be missing from the screen is matched as missing.
    missing = {**seen, "shown": None}
    assert breakage_check.differs_as({**region, "shown": None}, missing)
    # A caption is matched by its control.
    caption = {"control": "Approve packet", "kind": "caption differs", "shown": "Reject packet"}
    assert breakage_check.differs_as(dict(caption), {**caption, "held": "Approve packet"})
    assert not breakage_check.differs_as({**caption, "control": "Reject packet"}, caption)


def test_the_unbroken_run_must_pass_whole(tmp_path):
    steps = _journey(tmp_path)
    whole = SimpleNamespace(steps=steps, problems=[], unclean=[])
    assert breakage_check.unbroken_row(whole)["ok"] is True
    assert breakage_check.table([breakage_check.unbroken_row(whole)])[1] == (
        "none | no step | no step | as it must"
    )
    short = SimpleNamespace(steps=steps[:-1], problems=[], unclean=[])
    assert breakage_check.unbroken_row(short)["ok"] is False
    failed = SimpleNamespace(
        steps=steps, problems=["Step 9 failed: A request is approved"], unclean=[]
    )
    assert breakage_check.unbroken_row(failed)["ok"] is False
    unclean = SimpleNamespace(
        steps=steps,
        problems=["The rehearsal port is still open"],
        unclean=["The rehearsal port is still open"],
    )
    assert breakage_check.unbroken_row(unclean)["ok"] is False
