"""The rehearsal for a certified type starts with its roles, refuses a type it cannot rehearse,
gives its steps no secret, and passes only when the whole journey is reported with evidence."""

import json
import os
import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import pricing_demo_rehearsal as pricing_rehearsal
from scripts import type_demo_rehearsal as rehearsal
from scripts import type_rehearsal_breakage_check as breakage_check
from studio_lab import type_packs
from studio_lab.demo_identities import PERMISSIONS

NEEDED = ("developer", "analyst", "release-owner", "requester", "reviewer")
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
    "EVA_STORE_MAC_KEY": "store-key-marker",
    "EVA_STORE_MAC_KEY_FILE": "/synthetic/key-file-marker",
    "NODE_DEBUG": "child_process",
    "DEBUG": "pw:api",
    "PWDEBUG": "1",
    "NODE_OPTIONS": "--trace-warnings",
}
PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic picture"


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
    from eva_workflow_sdk import starter

    return starter.TEMPLATES


def _journey(evidence: Path, applies: dict[str, bool] = BOTH) -> list[dict]:
    """The whole journey as a rehearsal that passed reports it, with its files on disk."""
    evidence.mkdir(exist_ok=True)
    needs = {"draft_refused": "draft", "rule": "rule", "draft_labelled": "draft"}
    names = {key: name for key, name, _ in rehearsal.JOURNEY}
    steps = []
    for number, key in enumerate(KEYS, start=1):
        status = "not_applicable" if key in needs and not applies[needs[key]] else "passed"
        if key in ("starter", "worker"):
            result = f"step{number:02d}-{key}.json"
            held = {"step": number, "key": key, "passed": True, "problems": []}
        else:
            result = f"step{number:02d}-result.json"
            held = {"step": number, "key": key, "status": status}
        (evidence / result).write_text(json.dumps(held), encoding="utf-8")
        picture = f"step{number:02d}-screen.png"
        (evidence / picture).write_bytes(PNG)
        steps.append(
            {
                "number": number,
                "key": key,
                "name": names[key],
                "status": status,
                "files": [result, picture],
            }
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


@pytest.mark.parametrize("withheld", NEEDED)
def test_the_rehearsal_does_not_start_while_any_one_of_its_roles_is_missing(withheld):
    startup = rehearsal.FixtureStartup()
    for role in (*(role for role in NEEDED if role != withheld), "rule-owner"):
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


def test_a_type_with_no_rule_block_has_no_rule_step():
    roles = [
        SimpleNamespace(kind="operation", ai_draft=False),
        SimpleNamespace(kind="review", ai_draft=False),
        SimpleNamespace(kind="publish", ai_draft=False),
    ]
    pack = SimpleNamespace(descriptor=SimpleNamespace(roles=roles))
    assert rehearsal.applicable(pack) == {"draft": False, "rule": False}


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
    assert "not a proof that the request never depends on the time" in " ".join(
        rehearsal.SUPPORTED_SHAPE.split()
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


def test_the_help_states_the_supported_shape_and_claims_one_type():
    shown = " ".join(rehearsal.build_parser().format_help().split())
    for line in (
        "Supported shape. The type must fit all of this, or the rehearsal refuses to start:",
        "3. Every workflow ID the rehearsal derives from the type's ID is a valid workflow ID.",
        "That is a sample of five moments over six years",
        "The cases need not state what the rule recommends",
        "are then reported as not applicable and are never counted as passed.",
        "The rehearsal has been run for one type only, the default.",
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
    codes = {role: f"synthetic-access-code-of-{role}" for role in PERMISSIONS}
    monkeypatch.setenv("EVA_STORE_MAC_KEY", "store-key-marker")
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
        "eva-workflow init ticket-desk --template ticket-desk",
        "cd ticket-desk",
        "eva-workflow validate workflow.bundle.json",
        "eva-workflow test",
    ]
    page = "Intro.\n\n```sh\n" + "\n".join(commands) + "\n```\n"
    assert rehearsal.missing_from_quickstart(page, commands) == []
    assert rehearsal.missing_from_quickstart(page.replace("validate", "check"), commands) == [
        "eva-workflow validate workflow.bundle.json",
        "eva-workflow test",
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


def test_the_whole_journey_with_its_evidence_on_disk_passes(tmp_path):
    steps = _journey(tmp_path)
    assert rehearsal.journey_problems(steps, tmp_path, BOTH) == []
    outcome = rehearsal.Outcome(steps=steps, completed=True)
    assert rehearsal.verdict(outcome, tmp_path, BOTH) == []
    assert rehearsal.closing_line(steps, "ticket-desk", 8791, tmp_path) == (
        f"16 steps passed for the ticket-desk type. Loopback port 8791 closed. "
        f"Evidence in {tmp_path}."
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


def test_one_result_file_copied_for_every_step_does_not_pass(tmp_path):
    steps = _journey(tmp_path)
    (tmp_path / "copied.json").write_text('{"passed": true}', encoding="utf-8")
    for step in steps:
        step["files"] = ["copied.json"]
    problems = rehearsal.journey_problems(steps, tmp_path, BOTH)
    assert len(problems) == 16
    assert all("kept no evidence of its own that is on disk" in line for line in problems)
    # Copied under each step's own name, it is still not that step's result.
    for step in steps:
        own = f"step{step['number']:02d}-result.json"
        (tmp_path / own).write_text('{"passed": true}', encoding="utf-8")
        step["files"] = [own]
    problems = rehearsal.journey_problems(steps, tmp_path, BOTH)
    assert len(problems) == 16
    assert all("has no result file of its own" in line for line in problems)


def _write(text):
    return lambda steps, evidence, file: (evidence / file).write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda s, e: s[4].update(name="Something else"), "Step 5 is missing or out of place:"),
        (lambda s, e: s[4].update(key="other"), "Step 5 is missing or out of place:"),
        (
            lambda s, e: (
                s[4].update(status="failed"),
                (e / s[4]["files"][0]).write_text(
                    '{"step": 5, "key": "uncertified", "status": "failed"}'
                ),
            ),
            "Step 5 failed:",
        ),
        (lambda s, e: s[4].update(files=[]), "Step 5 kept no evidence of its own"),
        (lambda s, e: (e / s[4]["files"][0]).unlink(), "Step 5 kept no evidence of its own"),
        (
            lambda s, e: (e / s[4]["files"][1]).write_bytes(b""),
            "Step 5 kept no evidence of its own",
        ),
        (
            lambda s, e: (e / s[4]["files"][1]).write_bytes(b"not a picture"),
            "Step 5 kept no evidence of its own",
        ),
        (
            lambda s, e: (e / s[4]["files"][0]).write_text("not json"),
            "Step 5 kept no evidence of its own",
        ),
        (
            lambda s, e: s[4].update(files=["../elsewhere.json"]),
            "Step 5 kept no evidence of its own",
        ),
        (
            # Another step's files, each real and well formed.
            lambda s, e: s[4].update(files=list(s[3]["files"])),
            "Step 5 kept no evidence of its own",
        ),
        (
            # Another step's result under this step's name.
            lambda s, e: (e / s[4]["files"][0]).write_text((e / s[3]["files"][0]).read_text()),
            "Step 5 has no result file of its own:",
        ),
        (
            lambda s, e: (e / s[4]["files"][0]).write_text(
                '{"step": 5, "key": "uncertified", "status": "failed"}'
            ),
            "Step 5 has no result file of its own:",
        ),
        (
            # The picture is listed first, so there is no result file where one must be.
            lambda s, e: s[4].update(files=list(reversed(s[4]["files"]))),
            "Step 5 has no result file of its own:",
        ),
        (
            lambda s, e: (e / s[-1]["files"][0]).write_text(
                '{"step": 16, "key": "worker", "passed": false, "problems": []}'
            ),
            "Step 16 has no result file of its own:",
        ),
        (
            lambda s, e: (e / s[0]["files"][0]).write_text(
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
    problems = rehearsal.journey_problems(steps, tmp_path, BOTH)
    assert len(problems) == 3 and "was reported as not_applicable, not passed" in problems[0]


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
            ("developer", "analyst", "release-owner", "requester", "reviewer"),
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
    "reason": "the review packet shown to the reviewer",
}


def _stopped_at(number: int, key: str) -> SimpleNamespace:
    steps = [{"number": n, "key": k, "status": "passed"} for n, k in enumerate(KEYS[1:], start=2)][
        : number - 2
    ]
    return SimpleNamespace(steps=[*steps, {"number": number, "key": key, "status": "failed"}])


def test_a_breakage_must_fail_the_named_step_for_the_named_reason():
    said = "the review packet shown to the reviewer: every field on the screen is not what"
    row = breakage_check.judged(BROKEN, _stopped_at(9, "approved"), said)
    assert row["ok"] is True
    assert (row["must_fail_at_step"], row["failed_at_step"]) == (9, 9)
    assert breakage_check.table([row]) == [
        "breakage | must fail at | failed at | result",
        "packet-field-removed | step 9 | step 9 | as it must",
    ]


@pytest.mark.parametrize(
    ("run", "said"),
    [
        # It failed, but at another step.
        (_stopped_at(8, "activate"), "the review packet shown to the reviewer: differs"),
        # It failed at the step, for another reason.
        (_stopped_at(9, "approved"), "the run summary: the outcome is not what the Studio holds"),
        # It failed at the step and gave no reason.
        (_stopped_at(9, "approved"), None),
        # It did not fail: the step did not notice.
        (
            SimpleNamespace(
                steps=[
                    {"number": n, "key": k, "status": "passed"}
                    for n, k in enumerate(KEYS[1:-1], start=2)
                ]
            ),
            None,
        ),
        (SimpleNamespace(steps=[]), None),
    ],
)
def test_a_breakage_the_rehearsal_does_not_catch_as_named_is_not_as_it_must(run, said):
    row = breakage_check.judged(BROKEN, run, said)
    assert row["ok"] is False
    assert breakage_check.table([row])[1].endswith("| NOT AS IT MUST")


def test_a_breakage_is_not_caught_if_an_earlier_step_failed_too():
    run = _stopped_at(9, "approved")
    run.steps[2]["status"] = "failed"
    said = "the review packet shown to the reviewer: differs"
    assert breakage_check.judged(BROKEN, run, said)["ok"] is False


def test_the_unbroken_run_must_pass_whole(tmp_path):
    steps = _journey(tmp_path)
    whole = SimpleNamespace(steps=steps, problems=[])
    assert breakage_check.unbroken_row(whole)["ok"] is True
    assert breakage_check.table([breakage_check.unbroken_row(whole)])[1] == (
        "none | no step | no step | as it must"
    )
    short = SimpleNamespace(steps=steps[:-1], problems=[])
    assert breakage_check.unbroken_row(short)["ok"] is False
    failed = SimpleNamespace(steps=steps, problems=["Step 9 failed: A request is approved"])
    assert breakage_check.unbroken_row(failed)["ok"] is False
