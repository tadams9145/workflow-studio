"""The rehearsal for any certified type starts with its roles, names no type and judges its steps."""

import json
import re
from pathlib import Path

import pytest

from scripts import type_demo_rehearsal as rehearsal
from studio_lab import type_packs
from studio_lab.demo_identities import PERMISSIONS

ROOT = Path(__file__).resolve().parents[1]
NEEDED = ("developer", "analyst", "release-owner", "requester", "reviewer")
SUITE = {
    "version": 1,
    "cases": [
        {"name": "small", "inputs": {}, "exercise": "approve", "expected_fields": {"lane": "a"}},
        {"name": "large", "inputs": {}, "exercise": "approve", "expected_fields": {"lane": "b"}},
        {"name": "incomplete", "inputs": {}, "exercise": "reject", "expected_fields": {}},
    ],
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


def test_the_rehearsal_waits_for_its_roles_and_accepts_every_role_the_studio_offers():
    assert set(NEEDED) <= set(PERMISSIONS)
    startup = rehearsal.FixtureStartup()
    for role in PERMISSIONS:
        startup.write(_line(role))
    assert startup.ready.is_set()
    assert set(startup.codes) == set(PERMISSIONS)
    assert set(rehearsal.ROLES) == set(NEEDED)


def test_the_rehearsal_does_not_start_while_one_of_its_roles_is_missing():
    startup = rehearsal.FixtureStartup()
    for role in (*NEEDED[:-1], "rule-owner"):
        startup.write(_line(role))
    assert not startup.ready.is_set()
    startup.write(_line(NEEDED[-1]))
    assert startup.ready.is_set()


def test_the_type_is_named_only_as_the_default_value():
    """A third type with a pack and a starter is rehearsed by passing its ID and nothing else."""
    script = (ROOT / "scripts/type_demo_rehearsal.py").read_text(encoding="utf-8")
    screens = (ROOT / "studio-ui/tests/type-rehearsal.browser.mjs").read_text(encoding="utf-8")
    assert rehearsal.DEFAULT_TYPE == "supplier-onboarding"
    assert script.count(rehearsal.DEFAULT_TYPE) == 1
    for word in re.findall(r"[a-z]+", rehearsal.DEFAULT_TYPE):
        assert len(re.findall(word, script, re.IGNORECASE)) == 1, word
        assert not re.search(word, screens, re.IGNORECASE), word


def test_the_default_type_is_offered_and_has_a_starter_of_the_same_name():
    from eva_workflow_sdk import starter

    assert rehearsal.DEFAULT_TYPE in {pack.descriptor.id for pack in type_packs.packs()}
    assert rehearsal.DEFAULT_TYPE in starter.TEMPLATES


def test_the_starter_commands_scaffold_validate_and_test_the_named_type():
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
        "eva-workflow validate workflow.bundle.json"
    ]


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
        (
            lambda r: r["review_cases"][2].update(status="completed"),
            "Case incomplete ended completed, not rejected.",
        ),
        (
            lambda r: r["review_cases"][0].update(exercise="reject"),
            "Case small was exercised as reject, not approve.",
        ),
        (lambda r: r["review_cases"].pop(), "The starter ran other cases than its own."),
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


def test_the_worker_report_passes_only_when_the_result_arrived_once():
    good = {
        "paused_for_review": True,
        "consumed_before_approval": False,
        "independent_reviewer": True,
        "state": "completed",
        "approved": True,
        "consumed_once": True,
        "repeat_consumed": [False, False, False],
        "same_run": True,
        "local_intents": 1,
        "runs_admitted": 1,
        "result_matches_studio": True,
        "ai_fields_saved": [],
        "files_holding_a_code": [],
        "addresses_not_local": [],
    }
    assert rehearsal.worker_problems(good) == []
    for key, value in (
        ("consumed_before_approval", True),
        ("independent_reviewer", False),
        ("state", "awaiting_review"),
        ("approved", False),
        ("consumed_once", False),
        ("repeat_consumed", [False, True, False]),
        ("same_run", False),
        ("local_intents", 2),
        ("runs_admitted", 2),
        ("result_matches_studio", False),
        ("ai_fields_saved", ["ai_summary"]),
        ("files_holding_a_code", ["worker.py"]),
        ("addresses_not_local", ["example.test"]),
    ):
        assert rehearsal.worker_problems({**good, key: value}) == [key], key


def test_steps_are_numbered_in_order_and_one_failure_fails_the_rehearsal(tmp_path):
    screens = {
        "steps": [
            {"number": 2, "name": "An analyst builds", "passed": True, "files": ["step02.png"]},
            {"number": 3, "name": "A reviewer decides", "passed": False, "files": []},
        ],
        "failedAt": "A reviewer decides",
        "diagnostics": [],
    }
    steps = rehearsal.collect_steps(
        {"number": 1, "name": "The starter runs", "passed": True, "files": ["step01.json"]},
        screens,
        None,
    )
    assert [step["number"] for step in steps] == [1, 2, 3]
    assert rehearsal.failed(steps) == ["Step 3 failed: A reviewer decides"]
    assert rehearsal.step_lines(steps) == [
        "Step 1 passed: The starter runs (step01.json)",
        "Step 2 passed: An analyst builds (step02.png)",
        "Step 3 FAILED: A reviewer decides",
    ]
    done = {"number": 4, "name": "The worker receives", "passed": True, "files": ["step04.json"]}
    screens["steps"][1]["passed"] = True
    steps = rehearsal.collect_steps(steps[0], screens, done)
    assert rehearsal.failed(steps) == []
    assert [step["number"] for step in steps] == [1, 2, 3, 4]
    rehearsal.write_steps(tmp_path, steps)
    assert json.loads((tmp_path / "steps.json").read_text(encoding="utf-8")) == steps


def test_a_step_out_of_order_is_reported_as_a_failure():
    screens = {"steps": [{"number": 3, "name": "Skipped ahead", "passed": True, "files": []}]}
    steps = rehearsal.collect_steps(
        {"number": 1, "name": "The starter runs", "passed": True, "files": []}, screens, None
    )
    assert rehearsal.failed(steps) == ["The steps are not numbered 1 to 2 in order."]


def test_evidence_stays_in_a_new_folder_under_the_scratch_directory(tmp_path):
    scratch = tmp_path / ".demo-tmp"
    scratch.mkdir()
    assert rehearsal.evidence_problem(scratch / "run-1", scratch) is None
    assert rehearsal.evidence_problem(tmp_path / "elsewhere", scratch) is not None
    (scratch / "run-2").mkdir()
    assert rehearsal.evidence_problem(scratch / "run-2", scratch) is not None
