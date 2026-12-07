"""The rehearsal for a certified type starts with its roles, refuses a type it cannot rehearse,
gives its steps no secret, and passes only when the whole journey is reported with evidence."""

import json
import os
import re
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import pricing_demo_rehearsal as pricing_rehearsal
from scripts import type_demo_rehearsal as rehearsal
from studio_lab import type_packs
from studio_lab.demo_identities import PERMISSIONS

ROOT = Path(__file__).resolve().parents[1]
NEEDED = ("developer", "analyst", "release-owner", "requester", "reviewer")
BOTH = {"draft": True, "rule": True}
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
    return type_packs.get(rehearsal.DEFAULT_TYPE)


def _starters():
    from eva_workflow_sdk import starter

    return starter.TEMPLATES


def _journey(evidence: Path, applies: dict[str, bool] = BOTH) -> list[dict]:
    """The whole journey as a rehearsal that passed reports it, with its files on disk."""
    evidence.mkdir(exist_ok=True)
    steps = []
    for number, (key, name, needs) in enumerate(rehearsal.JOURNEY, start=1):
        file = f"step{number:02d}-{key}.json"
        (evidence / file).write_text('{"passed": true, "problems": []}', encoding="utf-8")
        status = "not_applicable" if needs and not applies[needs] else "passed"
        steps.append(
            {"number": number, "key": key, "name": name, "status": status, "files": [file]}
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


@pytest.mark.parametrize("withheld", NEEDED)
def test_the_rehearsal_does_not_start_while_any_one_of_its_roles_is_missing(withheld):
    startup = rehearsal.FixtureStartup()
    for role in (*(role for role in NEEDED if role != withheld), "rule-owner"):
        startup.write(_line(role))
    assert not startup.ready.is_set()
    startup.write(_line(withheld))
    assert startup.ready.is_set()


# The supported shape ---------------------------------------------------------------------------


def test_the_default_type_fits_the_supported_shape_and_has_both_optional_parts():
    pack = _pack()
    assert rehearsal.shape_problems(pack, _starters()) == []
    assert rehearsal.applicable(pack) == BOTH
    plan = rehearsal.plan(pack, "2026-12-07T00:00:00+00:00")
    assert plan["type"] == rehearsal.DEFAULT_TYPE
    assert plan["pin"] == pack.descriptor.pin().model_dump(mode="json")
    for request in (plan["approval"], plan["returned"], plan["waiting"]):
        case = next(case for case in pack.cases if case.name == request["name"])
        assert request["form"] == type_packs.form_values(pack, case.form)
        assert request["inputs"] == type_packs.build(pack, case, "2026-01-01T00:00:00+00:00")
        assert request["expected"] and set(request["expected"]) <= set(plan["rule_fields"])
    assert plan["approval"]["name"] != plan["returned"]["name"]
    # The browser part is told every step between the starter and the worker, by name.
    assert [(step["number"], step["key"], step["name"]) for step in plan["steps"]] == [
        (number, key, name)
        for number, (key, name, _) in enumerate(rehearsal.JOURNEY, start=1)
        if key not in ("starter", "worker")
    ]


def test_a_type_that_reserves_its_workflow_id_is_refused():
    problems = rehearsal.shape_problems(type_packs.get("pricing-review"), _starters())
    assert len(problems) == 1 and "reserves one workflow ID" in problems[0]


def test_a_type_with_no_starter_is_refused():
    from studio_tests import sample_type

    problems = rehearsal.shape_problems(sample_type.PACK, _starters())
    assert "The SDK ships no starter with the same name as the type's ID." in problems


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
    # A type may spread its optional blocks over several graphs. This one's only graph
    # leaves its optional block out.
    pack = _pack()
    kind = pack.descriptor
    short = tuple(graph for graph in kind.variants if len(graph.nodes) < len(kind.roles))
    assert len(short) == 1
    spread = SimpleNamespace(
        descriptor=SimpleNamespace(
            id=kind.id, workflow_id=None, roles=kind.roles, templates=lambda: short
        ),
        cases=pack.cases,
    )
    assert rehearsal.shape_problems(spread, _starters()) == [
        "None of the type's accepted graphs holds every optional block."
    ]


def test_a_case_that_states_no_expected_value_is_refused():
    def silent(pack):
        cases = tuple(case.model_copy(update={"expected": {}}) for case in pack.cases)
        return replace(pack, cases=cases)

    problems = _unfit(silent)
    assert problems and all("states no expected value" in line for line in problems)


def test_a_request_that_depends_on_the_time_it_is_built_is_refused():
    def timed(pack):
        return replace(pack, build_input=lambda form, now: {"supplier_id": now})

    problems = _unfit(timed)
    assert problems and all("depends on the time it is built" in line for line in problems)


def test_an_expected_value_below_the_top_level_of_the_packet_is_refused():
    def nested(pack):
        observed = tuple(
            item.model_copy(update={"path": [*item.path, "inner"]}) for item in pack.observed
        )
        return replace(pack, observed=observed)

    problems = _unfit(nested)
    assert problems and all("is not a top-level field" in line for line in problems)


def test_a_rule_block_that_does_not_pin_the_newest_shipped_version_is_refused():
    def newer(pack):
        return replace(pack, rules=(*pack.rules, pack.rules[0].model_copy(update={"version": 2})))

    assert _unfit(newer) == [
        "A rule block does not pin the newest version of its rule that the type ships."
    ]


def test_the_supported_shape_is_stated_in_the_script_and_its_help_and_claims_one_type():
    shape = rehearsal.SUPPORTED_SHAPE
    assert shape.startswith("Supported shape.") and shape in (rehearsal.__doc__ or "")
    assert "has been run for one type only" in shape
    assert "any certified type" not in (rehearsal.__doc__ or "").lower()
    source = (ROOT / "scripts/type_demo_rehearsal.py").read_text(encoding="utf-8")
    assert "epilog=SUPPORTED_SHAPE" in source


def test_the_two_files_name_the_default_type_once():
    """This shows only that the default is not written in elsewhere. It is not proof that
    another type can be rehearsed: the shape check above is what decides that."""
    script = (ROOT / "scripts/type_demo_rehearsal.py").read_text(encoding="utf-8")
    screens = (ROOT / "studio-ui/tests/type-rehearsal.browser.mjs").read_text(encoding="utf-8")
    assert rehearsal.DEFAULT_TYPE == "supplier-onboarding"
    assert script.count(rehearsal.DEFAULT_TYPE) == 1
    for word in re.findall(r"[a-z]+", rehearsal.DEFAULT_TYPE):
        assert len(re.findall(word, script, re.IGNORECASE)) == 1, word
        assert not re.search(word, screens, re.IGNORECASE), word


def test_the_browser_part_has_a_step_for_every_step_it_is_told_to_run():
    screens = (ROOT / "studio-ui/tests/type-rehearsal.browser.mjs").read_text(encoding="utf-8")
    for key, _, _ in rehearsal.JOURNEY:
        if key not in ("starter", "worker"):
            assert len(re.findall(rf'step\(\s*"{key}"', screens)) == 1, key


# No secret reaches a step ----------------------------------------------------------------------


class _Child:
    """Stands in for a started step, so the test starts no process."""

    started: list[dict] = []
    stdin = stdout = None
    returncode = 0

    def __init__(self, command, **settings):
        _Child.started.append(settings)

    def communicate(self, payload=None, timeout=None):
        return "", None


def test_a_step_is_given_neither_the_store_key_nor_a_diagnostic_switch(monkeypatch):
    import subprocess

    for name, value in FORBIDDEN.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SOME_OTHER_CREDENTIAL", "credential-marker")
    monkeypatch.setattr(subprocess, "Popen", _Child)
    for module in (rehearsal, pricing_rehearsal):
        _Child.started.clear()
        assert module.run_command(["node", "part"], "", threading.Event()) == (0, "")
        (settings,) = _Child.started
        given = settings["env"]
        assert not set(given) & {*FORBIDDEN, "SOME_OTHER_CREDENTIAL"}
        assert not {"store-key-marker", "credential-marker"} & set(given.values())
        assert given["LANGSMITH_TRACING"] == "false" and given["LANGCHAIN_TRACING_V2"] == "false"
        assert given["PATH"] == os.environ["PATH"]
        assert set(given) <= {
            *pricing_rehearsal.CHILD_ENVIRONMENT,
            "LANGSMITH_TRACING",
            "LANGCHAIN_TRACING_V2",
        }


def test_an_installed_project_is_given_neither_the_store_key_nor_a_diagnostic_switch(
    monkeypatch, tmp_path
):
    for name, value in FORBIDDEN.items():
        monkeypatch.setenv(name, value)
    given = rehearsal._environment(tmp_path)
    assert not set(given) & set(FORBIDDEN)
    assert "store-key-marker" not in given.values()


def test_the_store_key_is_among_the_values_scrubbed_from_a_kept_log(monkeypatch):
    monkeypatch.setenv("EVA_STORE_MAC_KEY", "store-key-marker")
    assert rehearsal.child_secrets() == ["store-key-marker"]
    monkeypatch.delenv("EVA_STORE_MAC_KEY")
    assert rehearsal.child_secrets() == []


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


def test_the_worker_report_passes_only_when_every_check_came_out_as_it_must():
    good = dict(rehearsal._WORKER_EXPECTED)
    assert rehearsal.worker_problems(good) == []
    assert {"paused_for_review", "effect_rows_before_approval", "effect_rows_after_repeats"} <= set(
        good
    )

    def wrong(value):
        if isinstance(value, bool):
            return not value
        if isinstance(value, int):
            return value + 1
        return ["unexpected"] if isinstance(value, list) else "awaiting_review"

    for key, value in good.items():
        other = wrong(value)
        assert rehearsal.worker_problems({**good, key: other}) == [key], key
        missing = {name: held for name, held in good.items() if name != key}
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
        f"{len(steps)} steps passed for the ticket-desk type. Loopback port 8791 closed. "
        f"Evidence in {tmp_path}."
    )


def test_a_shorter_journey_numbered_in_order_does_not_pass(tmp_path):
    steps = _journey(tmp_path)
    # A starter, no browser steps at all, and a worker numbered 2.
    short = [steps[0], {**steps[-1], "number": 2}]
    problems = rehearsal.journey_problems(short, tmp_path, BOTH)
    assert len(problems) == len(rehearsal.JOURNEY) - 1
    assert problems[0].startswith("Step 2 is missing or out of place:")
    # The first three steps alone, each as it should be.
    assert len(rehearsal.journey_problems(steps[:3], tmp_path, BOTH)) == len(steps) - 3
    assert rehearsal.journey_problems([], tmp_path, BOTH)[0].startswith("Step 1 is missing")


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda s, e: s[4].update(name="Something else"), "Step 5 is missing or out of place:"),
        (lambda s, e: s[4].update(key="other"), "Step 5 is missing or out of place:"),
        (lambda s, e: s[4].update(status="failed"), "Step 5 failed:"),
        (lambda s, e: s[4].update(status=None), "Step 5 was reported as None, not passed:"),
        (lambda s, e: s[4].update(files=[]), "Step 5 kept no evidence that is on disk:"),
        (
            lambda s, e: (e / s[4]["files"][0]).unlink(),
            "Step 5 kept no evidence that is on disk:",
        ),
        (
            lambda s, e: (e / s[4]["files"][0]).write_text(""),
            "Step 5 kept no evidence that is on disk:",
        ),
        (
            lambda s, e: s[4].update(files=["../elsewhere.json"]),
            "Step 5 kept no evidence that is on disk:",
        ),
        (
            lambda s, e: (e / s[-1]["files"][0]).write_text('{"passed": false, "problems": []}'),
            f"Step {len(rehearsal.JOURNEY)} has no passing result on disk:",
        ),
        (
            lambda s, e: (e / s[0]["files"][0]).write_text('{"passed": true, "problems": ["x"]}'),
            "Step 1 has no passing result on disk:",
        ),
        (lambda s, e: s.append(dict(s[-1])), "More steps were reported than the journey has."),
    ],
)
def test_a_step_that_is_not_what_the_journey_requires_is_named(tmp_path, change, problem):
    steps = _journey(tmp_path)
    change(steps, tmp_path)
    problems = rehearsal.journey_problems(steps, tmp_path, BOTH)
    assert len(problems) == 1 and problems[0].startswith(problem), problems


def test_a_step_that_does_not_apply_is_never_counted_as_passed(tmp_path):
    neither = {"draft": False, "rule": False}
    steps = _journey(tmp_path, neither)
    skipped = [step for step in steps if step["status"] == "not_applicable"]
    assert [step["key"] for step in skipped] == ["draft_refused", "rule", "draft_labelled"]
    assert rehearsal.journey_problems(steps, tmp_path, neither) == []
    assert rehearsal.closing_line(steps, "ticket-desk", 8791, tmp_path).startswith(
        f"{len(steps) - 3} steps passed and 3 did not apply for the ticket-desk type."
    )
    assert "Step 3 not applicable: " in rehearsal.step_lines(steps)[2]
    rehearsal.write_steps(tmp_path, steps)
    kept = json.loads((tmp_path / "steps.json").read_text(encoding="utf-8"))
    assert (kept["passed"], kept["not_applicable"], kept["failed"]) == (len(steps) - 3, 3, 0)
    assert kept["steps"] == steps
    # Called passed for a type that has no such part, or skipped for a type that has it.
    claimed = [dict(step, status="passed") for step in steps]
    assert len(rehearsal.journey_problems(claimed, tmp_path, neither)) == 3
    problems = rehearsal.journey_problems(steps, tmp_path, BOTH)
    assert len(problems) == 3 and "was reported as not_applicable, not passed" in problems[0]


def _parts(evidence: Path, screens: str | None = None, worker: int = 0):
    """Stand in for the three parts: each keeps its files and answers as a real one would."""
    steps = _journey(evidence)

    def run_step(name, command, with_codes, timeout):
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
        assert with_codes and "--workflow" in command
        return worker, ""

    (evidence / "step01-starter.json").write_text('{"passed": true, "problems": []}')
    last = evidence / f"step{len(steps):02d}-worker.json"
    last.write_text('{"passed": true, "problems": []}')
    return run_step


def _driven(evidence: Path, run_step) -> rehearsal.Outcome:
    outcome = rehearsal.Outcome()
    rehearsal.run_driver(
        lambda: rehearsal.drive(run_step, evidence, ["part"], "http://127.0.0.1:8791", evidence),
        outcome,
    )
    return outcome


def test_the_three_parts_in_order_make_the_whole_journey(tmp_path):
    outcome = _driven(tmp_path, _parts(tmp_path))
    assert outcome.completed and outcome.errors == []
    assert [step["number"] for step in outcome.steps] == list(range(1, len(rehearsal.JOURNEY) + 1))
    assert rehearsal.verdict(outcome, tmp_path, BOTH) == []


@pytest.mark.parametrize(
    "summary", ["null", "[]", "not json", "", '{"steps": null}', '{"steps": [1]}']
)
def test_a_browser_part_that_gives_no_summary_fails_the_rehearsal(tmp_path, summary):
    outcome = _driven(tmp_path, _parts(tmp_path, screens=summary))
    assert not outcome.completed
    assert outcome.errors == ["The browser part gave no summary."]
    assert rehearsal.verdict(outcome, tmp_path, BOTH)


def test_a_browser_part_that_reports_fewer_steps_fails_and_no_worker_is_run(tmp_path):
    steps = _journey(tmp_path)
    short = json.dumps({"steps": steps[1:3], "failedAt": None, "workflowId": "w", "archive": "a"})
    ran = []
    parts = _parts(tmp_path, screens=short)

    def run_step(name, command, with_codes, timeout):
        ran.append(name)
        return parts(name, command, with_codes, timeout)

    outcome = _driven(tmp_path, run_step)
    assert ran == ["step01-starter", "screens"]
    problems = rehearsal.verdict(outcome, tmp_path, BOTH)
    assert problems and problems[0].startswith("Step 4 is missing or out of place:")


def test_a_failed_worker_fails_the_rehearsal(tmp_path):
    outcome = _driven(tmp_path, _parts(tmp_path, worker=1))
    problems = rehearsal.verdict(outcome, tmp_path, BOTH)
    assert problems == [
        f"Step {len(rehearsal.JOURNEY)} failed: {rehearsal.JOURNEY[-1][1]}",
    ]


@pytest.mark.parametrize(
    "error", [AttributeError("no such field"), KeyError("steps"), ValueError()]
)
def test_whatever_stops_the_driver_reaches_the_foreground_caller(tmp_path, error):
    def broken(name, command, with_codes, timeout):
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
