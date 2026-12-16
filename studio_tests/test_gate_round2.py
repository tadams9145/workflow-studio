"""Regressions for the gate's second review: breakage selection, value boundary, clearance,
image closure, bounded probes and trusted baselines. Every fixture is synthetic and harmless;
no test reads the real inventory.
"""

import hashlib
import io
import json
import re
import tarfile
from pathlib import Path

import pytest

from scripts import gate_support as gate

ROOT = Path(__file__).resolve().parents[1]
RESTRICTED = "source-of-truth/AZURE_INVENTORY.md"
GATE = (ROOT / "scripts/gate.sh").read_text(encoding="utf-8")
LINUX = (ROOT / "scripts/gate_linux.sh").read_text(encoding="utf-8")
IMAGE = (ROOT / "scripts/gate_image_check.sh").read_text(encoding="utf-8")
PIPELINE = (ROOT / "azure-pipelines.yml").read_text(encoding="utf-8")

# A synthetic inventory: realistic shapes, fictional values, standard terms and constants.
GUID = "3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f"
CIDR = "10.42.7.0/24"
HOST = "fabrikamacr42.azurecr.io"
GROUP = "rg-fabrikam-nonprod-01"
EMAIL = "pat.lane@fabrikam-synthetic.net"
INVENTORY = f"""# Network

| Field | Value |
| --- | --- |
| Subscription | {GUID} |
| Address space | {CIDR} |
| Registry | {HOST} |
| Resource group | {GROUP} |
| Owner | {EMAIL} |
| Platform DNS | 168.63.129.16 |
| Region | eastus2 |
| Private zone | privatelink.azurecr.io |
| Placeholder | 00000000-0000-0000-0000-000000000000 |
| Supernet | 10.0.0.0/8 |
| Provider | Microsoft.ContainerRegistry |
"""


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "source-of-truth").mkdir(parents=True)
    (root / RESTRICTED).write_text(INVENTORY, "utf-8")
    (root / "docs").mkdir()
    return root


# --- 1. Breakage selection ------------------------------------------------------------------


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_breakage_follows_indirect_rehearsal_sources(tmp_path):
    root = tmp_path / "repo"
    _write(root, "studio-ui/tests/type-rehearsal.browser.mjs", 'import "./journey-a.mjs";\n')
    _write(root, "studio-ui/tests/journey-a.mjs", 'export * from "./journey-b.mjs";\n')
    _write(root, "studio-ui/tests/journey-b.mjs", 'const run = "scripts/step_helper.py";\n')
    _write(root, "scripts/step_helper.py", "from scripts import shared_part\n")
    _write(root, "scripts/shared_part.py", "VALUE = 1\n")
    _write(root, "scripts/type_demo_rehearsal.py", "from scripts.walk_part import go\n")
    _write(root, "scripts/walk_part.py", "def go(): pass\n")
    _write(root, "studio-ui/tests/demo-walkthrough.browser.mjs", 'import "./walk-steps.mjs";\n')
    _write(root, "studio-ui/tests/walk-steps.mjs", "export const steps = [];\n")
    _write(root, "scripts/unrelated.py", "VALUE = 2\n")

    sources = gate.breakage_sources(root)

    for name in (
        "studio-ui/tests/journey-a.mjs",
        "studio-ui/tests/journey-b.mjs",
        "scripts/step_helper.py",
        "scripts/shared_part.py",
        "scripts/walk_part.py",
        "studio-ui/tests/walk-steps.mjs",
    ):
        assert name in sources, name
    assert "scripts/unrelated.py" not in sources
    assert gate.needs_breakage(["scripts/shared_part.py"], root) == ["scripts/shared_part.py"]
    assert gate.needs_breakage(["scripts/unrelated.py"], root) == []


@pytest.mark.parametrize(
    "path",
    [
        "studio-ui/src/App.tsx",
        "studio-ui/index.html",
        "studio-ui/vite.config.ts",
        "studio-ui/package-lock.json",
        "packages/workflow-studio-client/src/client.ts",
        "scripts/demo_walkthrough.py",
        "scripts/seed_demo_workspace.py",
        "studio-ui/tests/demo-walkthrough.browser.mjs",
        "studio-ui/tests/type-rehearsal-journey.mjs",
    ],
)
def test_screens_and_the_walk_through_need_the_breakage_check(path):
    assert gate.needs_breakage([path]) == [path]


def test_the_real_rehearsal_closure_includes_the_journey_and_its_drivers():
    sources = gate.breakage_sources(ROOT)

    assert "studio-ui/tests/type-rehearsal-journey.mjs" in sources
    assert "scripts/type_demo_rehearsal.py" in sources
    assert "scripts/demo_walkthrough.py" in sources


def test_the_breakage_detector_has_three_answers(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("studio-ui/src/App.tsx\n"))
    assert gate.main(["needs-breakage"]) == gate.BREAKAGE_NEEDED
    monkeypatch.setattr("sys.stdin", io.StringIO("docs/reference/tester-guide.md\n"))
    assert gate.main(["needs-breakage"]) == gate.BREAKAGE_NOT_NEEDED
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    # An empty range is not evidence of no change.
    assert gate.main(["needs-breakage"]) not in (gate.BREAKAGE_NOT_NEEDED,)
    assert gate.BREAKAGE_NOT_NEEDED not in (0, 1, 2)


def test_the_launcher_fails_closed_on_an_unknown_range():
    assert '"$SINCE" == unknown' in LINUX
    assert "the range is unknown, so the breakage check runs" in LINUX
    assert "needs-breakage --base" in LINUX  # run for real in scripts/gate_selftest.py
    assert "the change range could not be read" in LINUX
    assert "BREAKAGE_NOT_NEEDED=3" in LINUX


def test_the_pipeline_covers_every_trigger_and_states_the_pull_request_policy():
    assert "System.PullRequest.TargetBranch" in PIPELINE
    assert "Build.SourceBranch" in PIPELINE
    assert "refs/heads/main" in PIPELINE and "since=unknown" in PIPELINE
    assert "git merge-base" in PIPELINE
    assert "build validation" in PIPELINE.lower()
    assert "fetchDepth: 0" in PIPELINE


# --- 2. Paths, values and clearance -------------------------------------------------------------


def _archive(members: list[tarfile.TarInfo], data: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for info in members:
            payload = data.get(info.name)
            if payload is not None:
                info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload) if payload is not None else None)
    return buffer.getvalue()


def _member(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = link
    return info


@pytest.mark.parametrize(
    ("member", "reason"),
    [
        (_member("/etc/notes.txt"), "absolute"),
        (_member("../notes.txt"), "outside"),
        (_member("app/.env.local"), "credential"),
        (_member("deploy/server.pem"), "credential"),
        (_member("docs/link.md", tarfile.SYMTYPE, "../../outside.md"), "outside"),
        (_member("docs/link.md", tarfile.SYMTYPE, "/etc/hosts"), "outside"),
        (_member("docs/inv.md", tarfile.SYMTYPE, f"../{RESTRICTED}"), "restricted"),
        (_member("docs/hard.md", tarfile.LNKTYPE, RESTRICTED), "restricted"),
        (_member("dev/null", tarfile.CHRTYPE), "type"),
    ],
)
def test_an_archive_member_is_refused_before_its_data_is_read(member, reason):
    data = {member.name: b"synthetic"} if member.type == tarfile.REGTYPE else {}
    source = _archive([member], data)

    with pytest.raises(ValueError, match=reason):
        gate.filter_archive(io.BytesIO(source), io.BytesIO())


def test_environment_values_are_classified_and_constants_are_not(repo):
    values = gate.environment_values(INVENTORY)

    assert values == {
        GUID: "guid",
        CIDR: "address",
        HOST: "host",
        GROUP: "resource",
        EMAIL: "email",
    }


def test_only_addresses_wholly_inside_documentation_networks_are_exempt():
    examples = "192.0.2.177 198.51.100.233/32 203.0.113.128/25"
    wider_network = "192.0.2.0/23"
    internal_host = "10.42.7.23/32"

    assert gate.environment_values(f"{examples} {wider_network} {internal_host}") == {
        wider_network: "address",
        internal_host: "address",
    }


def test_release_files_are_checked_by_value_not_by_line(repo):
    _write(repo, "docs/copied-row.md", f"| Subscription | {GUID} |\n")
    _write(repo, "docs/isolated.md", f"The group is {GROUP}, see the plan.\n")
    _write(
        repo,
        "docs/standard.md",
        "# Network\n\n| Field | Value |\n| --- | --- |\n"
        "Private endpoints use privatelink.azurecr.io and 168.63.129.16 in eastus2.\n"
        "The supernet 10.0.0.0/8 and Microsoft.ContainerRegistry are public terms.\n",
    )
    manifest = [RESTRICTED, "docs/copied-row.md", "docs/isolated.md", "docs/standard.md"]

    found = gate.release_value_leaks(repo, manifest)

    assert found == [("docs/copied-row.md", "guid"), ("docs/isolated.md", "resource")]
    assert not any(value in json.dumps(found) for value in (GUID, GROUP))


def test_evidence_is_checked_by_value_and_reports_only_path_and_class(repo, tmp_path):
    evidence = tmp_path / "evidence"
    _write(evidence, "run.log", f"connected to {HOST}\n")
    _write(evidence, "standard.log", "| Field | Value |\n# Network\n")
    _write(evidence, "store-mac.key", f"{GUID}\n")  # credential name: never opened

    found = gate.evidence_value_leaks(evidence, repo)

    assert found == [("run.log", "host")]
    assert HOST not in json.dumps(found)


def test_evidence_cannot_be_cleared_without_the_reference(tmp_path):
    (tmp_path / "evidence").mkdir()
    with pytest.raises(gate.Uncertified):
        gate.evidence_value_leaks(tmp_path / "evidence", tmp_path / "no-repo")


def test_the_gitleaks_scan_and_the_value_check_are_separate_steps():
    # Each stops the gate; scripts/gate_selftest.py runs both failures for real.
    assert "need secret-scan secret_scan" in GATE
    assert "need environment-values environment_values" in GATE
    assert "gate_support.py release-values" in GATE


def _receipt(directory: Path) -> None:
    gate.write_receipt(directory, directory / gate.RECEIPT)


def test_cleared_evidence_is_published_and_the_quarantine_is_gone(repo, tmp_path):
    quarantine = tmp_path / "quarantine"
    _write(quarantine, "summary.tsv", "part\texit\n")
    _receipt(quarantine)
    out = tmp_path / "out"

    gate.publish_cleared(quarantine, out, repo)

    assert (out / "summary.tsv").is_file()
    assert not quarantine.exists()


@pytest.mark.parametrize("fault", ["leak", "missing", "changed", "no-receipt"])
def test_uncleared_or_incomplete_evidence_is_discarded_unpublished(repo, tmp_path, fault):
    quarantine = tmp_path / "quarantine"
    _write(quarantine, "summary.tsv", "part\texit\n")
    _write(quarantine, "walk/step.log", "synthetic\n")
    _receipt(quarantine)
    if fault == "leak":
        _write(quarantine, "walk/step.log", f"{EMAIL}\n")
        _receipt(quarantine)
    elif fault == "missing":
        (quarantine / "walk/step.log").unlink()
    elif fault == "changed":
        _write(quarantine, "summary.tsv", "part\texit\nother\t1\n")
    else:
        (quarantine / gate.RECEIPT).unlink()
    out = tmp_path / "out"

    with pytest.raises(gate.Uncertified) as error:
        gate.publish_cleared(quarantine, out, repo)

    assert not quarantine.exists()
    assert not out.exists()
    assert EMAIL not in str(error.value)


def test_console_output_is_quarantined_until_cleared():
    assert "| tee" not in LINUX
    assert "gate_support.py publish-cleared" in LINUX
    assert "GATE_QUARANTINED" in LINUX and "GATE_QUARANTINED" in GATE
    assert "withheld until cleared" in GATE
    assert "gate_support.py publish-cleared" in IMAGE
    assert "tail -n 40" not in IMAGE


# --- 3. Image closure ---------------------------------------------------------------------------


def _dist(root: Path) -> Path:
    dist = root / "dist"
    _write(
        dist,
        "index.html",
        '<script src="/assets/index-a1.js"></script>'
        '<link href="/assets/index-b2.css" rel="stylesheet">',
    )
    _write(dist, "assets/index-a1.js", 'import("./flow-c3.js");import "./controls-d4.js";')
    _write(dist, "assets/flow-c3.js", "export const flow = 1;")
    _write(dist, "assets/controls-d4.js", "export const controls = 1;")
    _write(dist, "assets/index-b2.css", "body{}")
    for name, text in {
        "index.html": '<link href="reference.css"><script src="reference.js"></script>',
        "reference.css": "body{}",
        "reference.js": "1;",
        "openapi.json": json.dumps({"openapi": "3.1.0", "paths": {"/api/session": {}}}),
        "audit.json": json.dumps({"routes": []}),
    }.items():
        _write(dist, f"api-docs/{name}", text)
    return dist


def test_a_complete_ui_and_api_reference_pass(tmp_path):
    assert gate.ui_problems(_dist(tmp_path)) == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ("assets/flow-c3.js", "assets/flow-c3.js is referenced and missing"),
        ("assets/index-b2.css", "assets/index-b2.css is referenced and missing"),
        ("api-docs/reference.js", "api-docs/reference.js is missing"),
        ("api-docs/audit.json", "api-docs/audit.json is missing"),
    ],
)
def test_a_missing_ui_or_reference_file_is_named(tmp_path, change, problem):
    dist = _dist(tmp_path)
    (dist / change).unlink()

    assert problem in gate.ui_problems(dist)


def test_an_unreadable_api_document_is_named(tmp_path):
    dist = _dist(tmp_path)
    (dist / "api-docs/openapi.json").write_text("{not json", "utf-8")

    assert "api-docs/openapi.json is not a JSON document" in gate.ui_problems(dist)


def test_every_sdk_file_including_template_python_must_match(tmp_path):
    source = tmp_path / "source/workflow_studio_sdk"
    _write(source, "__init__.py", "VERSION = 1\n")
    _write(source, "templates/integration/python/consumer.py", "print('consumer')\n")
    _write(source, "certified_types.json", "{}\n")
    _write(source, "__pycache__/x.cpython-312.pyc", "ignored")
    installed = tmp_path / "installed/workflow_studio_sdk"
    _write(installed, "__init__.py", "VERSION = 1\n")
    _write(installed, "certified_types.json", "{}\n")

    assert gate.sdk_problems(source, installed) == [
        "templates/integration/python/consumer.py is missing from the image"
    ]
    _write(installed, "templates/integration/python/consumer.py", "print('changed')\n")
    assert gate.sdk_problems(source, installed) == [
        "templates/integration/python/consumer.py differs from the source"
    ]


def test_the_image_check_compares_copied_contents_and_propagates_search_errors():
    assert "gate_support.py image-contents" in IMAGE
    assert "docker cp" in IMAGE
    assert "|| true; done" not in IMAGE
    assert "the restricted-path search could not run" in IMAGE


# --- 4. Bounded probes and cleanup ---------------------------------------------------------------


def test_probes_are_bounded_and_cleanup_is_verified():
    for text in (IMAGE, LINUX):
        assert "bounded " in text
        assert "docker ps -a -q --filter" in text
        assert "could not be removed" in text
    assert "--max-time" in IMAGE and "--connect-timeout" in IMAGE
    assert "receipt" in LINUX


def test_a_receipt_names_every_file_with_its_size_and_digest(tmp_path):
    _write(tmp_path, "a/b.txt", "synthetic\n")
    gate.write_receipt(tmp_path, tmp_path / gate.RECEIPT)

    rows = json.loads((tmp_path / gate.RECEIPT).read_text("utf-8"))

    # Folders are bound to the receipt as well (studio_tests/test_gate_round4.py).
    assert rows == [
        {"path": "a", "kind": "folder"},
        {
            "path": "a/b.txt",
            "size": 10,
            "sha256": hashlib.sha256(b"synthetic\n").hexdigest(),
        },
    ]


# --- 5. Trusted baselines and the recorded removal ------------------------------------------------


def _baseline(path: Path, lint: dict[tuple[str, str], int]) -> Path:
    path.write_text(
        json.dumps(
            {
                "ruff-lint": [
                    {"file": f, "rule": r, "count": c} for (f, r), c in sorted(lint.items())
                ],
                "ruff-format": [],
                "mypy": [],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_a_candidate_baseline_may_not_grow_against_accepted_history(tmp_path):
    trusted = _baseline(tmp_path / "trusted.json", {("a.py", "E402"): 2})
    same = _baseline(tmp_path / "same.json", {("a.py", "E402"): 2})
    fewer = _baseline(tmp_path / "fewer.json", {("a.py", "E402"): 1})
    grown = _baseline(tmp_path / "grown.json", {("a.py", "E402"): 3})
    moved = _baseline(tmp_path / "moved.json", {("a.py", "E402"): 1, ("b.py", "E402"): 1})

    assert gate.trusted_problems(same, trusted) == []
    assert gate.trusted_problems(fewer, trusted) == []
    assert gate.trusted_problems(grown, trusted) == [
        "ruff-lint: a.py E402 is 3 against 2 in accepted history"
    ]
    assert gate.trusted_problems(moved, trusted) == [
        "ruff-lint: b.py E402 is 1 against 0 in accepted history"
    ]


def test_the_first_baseline_is_bounded_by_findings_measured_on_accepted_history(tmp_path):
    candidate = _baseline(tmp_path / "candidate.json", {("a.py", "E402"): 2})
    measured = {"ruff-lint": {("a.py", "E402"): 2}, "ruff-format": {}, "mypy": {}}
    assert gate.bootstrap_problems(candidate, measured) == []

    measured["ruff-lint"] = {("a.py", "E402"): 1}
    assert gate.bootstrap_problems(candidate, measured) == [
        "ruff-lint: a.py E402 is 2 against 1 measured on accepted history"
    ]


def test_the_gate_checks_trust_on_every_run():
    assert "--trusted" in GATE and "--trusted-ref" in LINUX
    assert "step baseline-trust baseline_trust" in GATE
    assert "gate_support.py baseline-trust" in GATE
    assert "Give --trusted" in GATE


def test_the_removed_audit_tests_are_recorded_apart_from_added_tests():
    counts = json.loads((ROOT / "scripts/gate_baseline.json").read_text("utf-8"))["counts"]
    pytest_counts = counts["pytest"]

    assert pytest_counts["recorded"] == {"passed": 3746, "skipped": 2}
    assert pytest_counts["removed"] == [
        {
            "lane": "6B",
            "file": "studio_tests/test_frontend_audit.py",
            "passed": 3,
            "skipped": 2,
        },
        {
            "lane": "7A",
            "file": "tests/ (28 files), six studio_tests files and the cases of removed code "
            "in kept files (06-SPECS section 12, steps 2 and 3)",
            "passed": 698,
            "skipped": 0,
        },
    ]
    assert gate.count_floors(counts)["pytest"] == {"passed": 3045, "skipped": 0}
    assert not (ROOT / "studio_tests/test_frontend_audit.py").exists()


# --- Generated files ------------------------------------------------------------------------------


def test_example_bundles_and_all_offered_starter_files_are_regenerated():
    from workflow_studio_server import type_packs

    names = gate.regenerated_files()
    scoped = {
        pack.descriptor.id
        for pack in type_packs.packs()
        if pack.policy.record is not None and pack.descriptor.workflow_id is None
    }
    assert "invoice-discrepancy" in scoped

    assert sorted(names) == sorted(
        [
            "examples/finance_review/workflow.bundle.json",
            "examples/finance_review/workflow.business.bundle.json",
            "examples/finance_review/workflow.v2.bundle.json",
            "examples/finance_review/workflow.breaking.bundle.json",
            "examples/human_approval/workflow.bundle.json",
            "examples/supplier_approval/workflow.bundle.json",
            "examples/supplier_review/workflow.bundle.json",
            *(
                f"packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/{kind}/{file}"
                for kind in scoped
                for file in ("workflow.bundle.json", "review-cases.json")
            ),
            "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/pricing-review/"
            "workflow.bundle.json",
            "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/pricing-review/"
            "review-cases.json",
            "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/supplier-onboarding/"
            "workflow.bundle.json",
            "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/supplier-onboarding/"
            "review-cases.json",
            "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/sales-movers-review/"
            "workflow.bundle.json",
            "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/sales-movers-review/"
            "review-cases.json",
        ]
    )


def test_a_drifted_generated_file_is_named_and_left_as_it_was(tmp_path):
    _write(tmp_path, "examples/a/workflow.bundle.json", "old\n")
    builders = {"examples/a/workflow.bundle.json": lambda: "new\n"}

    assert gate.generated_drift(tmp_path, builders) == ["examples/a/workflow.bundle.json"]
    assert (tmp_path / "examples/a/workflow.bundle.json").read_text("utf-8") == "old\n"
    assert (
        gate.generated_drift(tmp_path, {"examples/a/workflow.bundle.json": lambda: "old\n"}) == []
    )


def test_the_gate_regenerates_every_generated_file():
    assert "step generated-files limited 600" in GATE
    assert "gate_support.py generated" in GATE
    assert re.search(r"step pricing-starter", GATE) is None
