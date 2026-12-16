"""Unit regressions for the gate's third review. Every fixture is synthetic: fictional names,
reserved or invented values. No test reads the real inventory or starts a process; the
executable paths are exercised by scripts/gate_selftest.py, a suite of its own.
"""

import json
from pathlib import Path

import pytest

from scripts import gate_support as gate

RESTRICTED = "source-of-truth/AZURE_INVENTORY.md"


# --- 1. Tree names are checked before any blob is read -------------------------------------


def _entry(path: str, mode: str = "100644", kind: str = "blob") -> str:
    return f"{mode} {kind} {'0' * 40}\t{path}"


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        (_entry("config/credentials.json"), "credential file name"),
        (_entry("app/.env"), "credential file name"),
        (_entry("deploy/tls.pem", "120000"), "credential file name"),
        (_entry("../escape.md"), "path outside the tree"),
        (_entry("vendor/lib", "160000", "commit"), "submodule"),
        (_entry("docs/inventory-copy.md", "120000"), None),
    ],
)
def test_tree_entries_are_judged_by_name_and_mode(entry, reason):
    problems = gate.tree_problems([entry])

    if reason is None:
        assert problems == []
    else:
        assert problems and reason in problems[0]


def test_the_inventory_may_appear_only_where_it_is_and_is_never_read():
    assert gate.tree_problems([_entry(RESTRICTED)]) == []
    assert gate.tree_selection([_entry(RESTRICTED), _entry("docs/a.md")]) == ["docs/a.md"]


def test_tree_values_read_blobs_in_memory_and_skip_the_inventory():
    reference = {"3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f": "guid"}
    read: list[str] = []
    blobs = {
        "docs/copied.md": "| Subscription | 3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f |\n",
        "docs/plain.md": "# Network\n",
        RESTRICTED: "must not be read",
    }

    def reader(path: str) -> bytes:
        read.append(path)
        return blobs[path].encode()

    found = gate.tree_value_leaks(list(blobs), reader, reference)

    assert found == [("docs/copied.md", "guid")]
    assert RESTRICTED not in read


# --- 3. Breakage selection on both ends of a range ---------------------------------------------


def _reader(files: dict[str, str]):
    return lambda path: files.get(path)


BASE = {
    "scripts/pricing_demo_rehearsal.py": "from workflow_studio_server.server import run_server\n",
    "packages/workflow-studio-server/src/workflow_studio_server/__init__.py": "",
    "packages/workflow-studio-server/src/workflow_studio_server/server.py": "from workflow_studio_server import api\nfrom . import helpers\n",
    "packages/workflow-studio-server/src/workflow_studio_server/api.py": "X = 1\n",
    "packages/workflow-studio-server/src/workflow_studio_server/helpers.py": "Y = 1\n",
    "packages/workflow-studio-server/src/workflow_studio_server/unused.py": "Z = 1\n",
    "studio-ui/tests/type-rehearsal.browser.mjs": 'import "./journey.mjs";\n',
    "studio-ui/tests/journey.mjs": 'import "../src/screens/view.ts";\n',
}


def test_the_python_closure_follows_direct_and_relative_imports():
    sources = gate.breakage_sources_from(_reader(BASE))

    for name in (
        "packages/workflow-studio-server/src/workflow_studio_server/server.py",
        "packages/workflow-studio-server/src/workflow_studio_server/api.py",
        "packages/workflow-studio-server/src/workflow_studio_server/helpers.py",
    ):
        assert name in sources, name
    assert "packages/workflow-studio-server/src/workflow_studio_server/unused.py" not in sources


def test_a_removed_import_and_its_removed_dependency_still_need_breakage():
    head = dict(BASE)
    head["packages/workflow-studio-server/src/workflow_studio_server/server.py"] = (
        "from workflow_studio_server import api\n"
    )
    del head["packages/workflow-studio-server/src/workflow_studio_server/helpers.py"]
    changed = [
        "packages/workflow-studio-server/src/workflow_studio_server/server.py",
        "packages/workflow-studio-server/src/workflow_studio_server/helpers.py",
    ]

    triggers = gate.breakage_triggers(changed, _reader(BASE), _reader(head))

    assert triggers == [
        "packages/workflow-studio-server/src/workflow_studio_server/helpers.py",
        "packages/workflow-studio-server/src/workflow_studio_server/server.py",
    ]


def test_an_added_dependency_needs_breakage_from_the_head_side():
    head = dict(BASE)
    head["packages/workflow-studio-server/src/workflow_studio_server/api.py"] = (
        "from workflow_studio_server import added\n"
    )
    head["packages/workflow-studio-server/src/workflow_studio_server/added.py"] = "W = 1\n"

    assert gate.breakage_triggers(
        ["packages/workflow-studio-server/src/workflow_studio_server/added.py"],
        _reader(BASE),
        _reader(head),
    ) == ["packages/workflow-studio-server/src/workflow_studio_server/added.py"]


def test_an_unparsable_python_source_is_selected_conservatively():
    head = dict(BASE)
    head["packages/workflow-studio-server/src/workflow_studio_server/server.py"] = "def broken(:\n"

    assert gate.breakage_triggers(["docs/readme.md"], _reader(BASE), _reader(head)) == [
        "docs/readme.md"
    ]


def test_a_documentation_only_range_stays_fast():
    assert gate.breakage_triggers(["docs/readme.md"], _reader(BASE), _reader(BASE)) == []


def test_the_real_closure_holds_the_server_and_the_journey():
    sources = gate.breakage_sources()

    for name in (
        "packages/workflow-studio-server/src/workflow_studio_server/server.py",
        "studio-ui/tests/type-rehearsal-journey.mjs",
        "scripts/demo_walkthrough.py",
    ):
        assert name in sources, name


# --- 4. Accepted history -----------------------------------------------------------------------


EXPECTED = {"repository": "studio", "branch": "refs/heads/main", "pipeline": "gate"}


def _record(**changes):
    record = {**EXPECTED, "commit": "a" * 40, "result": "succeeded"}
    record.update(changes)
    return record


def test_a_verified_successful_run_is_accepted_history():
    chosen = gate.choose_accepted(
        "f" * 40, _record(), EXPECTED, is_ancestor=lambda a, b: True, exists=lambda c: True
    )

    assert chosen == ("a" * 40, "record")


@pytest.mark.parametrize(
    "record",
    [
        _record(result="failed"),
        _record(branch="refs/heads/topic"),
        _record(pipeline="other"),
        _record(repository="fork"),
        _record(commit="not-a-sha"),
    ],
)
def test_a_record_that_does_not_match_is_refused(record):
    with pytest.raises(gate.NoAcceptedHistory):
        gate.choose_accepted(
            "f" * 40, record, EXPECTED, is_ancestor=lambda a, b: True, exists=lambda c: True
        )


def test_a_record_that_is_not_an_ancestor_is_refused():
    with pytest.raises(gate.NoAcceptedHistory):
        gate.choose_accepted(
            "f" * 40, _record(), EXPECTED, is_ancestor=lambda a, b: False, exists=lambda c: True
        )


def test_with_no_record_only_the_pinned_bootstrap_is_accepted():
    assert gate.BOOTSTRAP_COMMIT == "f3b6905a9e89abaf72de2c74d5144db444a585f8"
    chosen = gate.choose_accepted(
        "f" * 40, None, EXPECTED, is_ancestor=lambda a, b: True, exists=lambda c: True
    )
    assert chosen == (gate.BOOTSTRAP_COMMIT, "bootstrap")

    with pytest.raises(gate.NoAcceptedHistory):
        gate.choose_accepted(
            "f" * 40, None, EXPECTED, is_ancestor=lambda a, b: False, exists=lambda c: True
        )
    with pytest.raises(gate.NoAcceptedHistory):
        gate.choose_accepted(
            "f" * 40, None, EXPECTED, is_ancestor=lambda a, b: True, exists=lambda c: False
        )


def test_improvements_in_accepted_history_may_not_regrow(tmp_path):
    def baseline(name, count):
        path = tmp_path / name
        path.write_text(
            json.dumps(
                {
                    "ruff-lint": [{"file": "a.py", "rule": "E402", "count": count}]
                    if count
                    else [],
                    "ruff-format": [],
                    "mypy": [],
                }
            ),
            encoding="utf-8",
        )
        return path

    accepted = baseline("accepted.json", 1)  # improved from a bootstrap of 2
    assert gate.trusted_problems(baseline("same.json", 1), accepted) == []
    assert gate.trusted_problems(baseline("regrown.json", 2), accepted) == [
        "ruff-lint: a.py E402 is 2 against 1 in accepted history"
    ]


# --- 2. Certified publication ------------------------------------------------------------------


SYNTHETIC_INVENTORY = "| Field | Value |\n| --- | --- |\n| Registry | fabrikamacr |\n"


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "source-of-truth").mkdir(parents=True)
    (root / RESTRICTED).write_text(SYNTHETIC_INVENTORY, "utf-8")
    return root


def _quarantine(tmp_path: Path, exit_code: str = "0") -> Path:
    quarantine = tmp_path / "quarantine"
    quarantine.mkdir()
    (quarantine / "console.log").write_text("synthetic\n", "utf-8")
    (quarantine / "gate-exit").write_text(f"{exit_code}\n", "utf-8")
    gate.write_receipt(quarantine, quarantine / gate.RECEIPT)
    return quarantine


def test_publication_needs_the_inner_exit_to_match_the_container_exit(repo, tmp_path):
    with pytest.raises(gate.Uncertified, match="exit"):
        gate.publish_cleared(_quarantine(tmp_path, "0"), tmp_path / "out", repo, expect_exit=137)
    assert not (tmp_path / "out").exists()


def test_certified_output_carries_a_marker_that_is_verified(repo, tmp_path):
    out = tmp_path / "out"
    gate.publish_cleared(_quarantine(tmp_path, "1"), out, repo, expect_exit=1)

    assert gate.certified(out)
    (out / "console.log").write_text("changed after certification\n", "utf-8")
    assert not gate.certified(out)
    assert not gate.certified(tmp_path / "missing")


# --- 5. Context-aware inventory extraction ------------------------------------------------------


INVENTORY = """# Environment

Production runs in the customer's network. The platform team names the subnets, and
every private endpoint uses the standard zones. Last reviewed 2026-12-09.

| Field | Value |
| --- | --- |
| Registry | fabrikamacr |
| Database host | pgfabrikam.postgres.internal |
| Workspace name | contosofinance |
| Owner | Pat Lane |
| SKU | Standard |
| Region | eastus2 |
| Created | 2026-11-30 |
| Example zone | example.com |
| Team | Platform team |

| Name | Kind | Location |
| --- | --- | --- |
| ledgerkeeper | Key vault | eastus2 |

Resource: `/subscriptions/3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f/resourceGroups/finops-shared/providers/Microsoft.Web/sites/approvalsite`
"""


def test_identifying_values_are_found_by_their_field_and_column():
    values = gate.environment_values(INVENTORY)

    assert values == {
        "fabrikamacr": "resource",
        "pgfabrikam.postgres.internal": "host",
        "contosofinance": "resource",
        "Pat Lane": "person",
        "ledgerkeeper": "resource",
        "3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f": "guid",
        "finops-shared": "resource",
        "approvalsite": "resource",
    }


def test_generic_prose_headings_terms_examples_and_dates_are_not_values():
    values = gate.environment_values(INVENTORY)

    for generic in (
        "Production",
        "platform team",
        "Platform team",
        "Standard",
        "eastus2",
        "2026-11-30",
        "2026-12-09",
        "example.com",
        "Environment",
        "Key vault",
        "Microsoft.Web",
    ):
        assert generic not in values, generic


def test_release_prose_is_not_flagged_but_copied_names_are(tmp_path):
    root = tmp_path / "repo"
    (root / "source-of-truth").mkdir(parents=True)
    (root / RESTRICTED).write_text(INVENTORY, "utf-8")
    docs = root / "docs"
    docs.mkdir()
    (docs / "prose.md").write_text(
        "Production uses the standard zones. The platform team owns the network.\n", "utf-8"
    )
    (docs / "registry.md").write_text("Push to fabrikamacr.azurecr.io first.\n", "utf-8")
    (docs / "owner.md").write_text("Ask pat lane before the change.\n", "utf-8")
    (docs / "host.md").write_text("Connect to pgfabrikam.postgres.internal.\n", "utf-8")

    found = gate.release_value_leaks(
        root, [RESTRICTED, "docs/prose.md", "docs/registry.md", "docs/owner.md", "docs/host.md"]
    )

    assert found == [
        ("docs/host.md", "host"),
        ("docs/owner.md", "person"),
        ("docs/registry.md", "resource"),
    ]


def test_words_in_person_and_id_columns_are_not_names():
    text = (
        "| Person | Tenant ID | Name |\n| --- | --- | --- |\n"
        "| Reader | Primary | Finance |\n"
        "| Pat Lane | 3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f | contosoledger |\n"
    )

    values = gate.environment_values(text)

    assert values == {
        "Pat Lane": "person",
        "3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f": "guid",
        "contosoledger": "resource",
    }


# --- 4. The previous successful protected build, as the service reports it --------------------


def _build(commit: str = "b" * 40, **changes):
    build = {
        "sourceVersion": commit,
        "sourceBranch": "refs/heads/main",
        "result": "succeeded",
        "repository": {"name": "studio"},
        "definition": {"name": "gate"},
    }
    build.update(changes)
    return build


def test_the_latest_successful_build_becomes_the_record():
    record = gate.accepted_from_builds({"count": 1, "value": [_build()]}, EXPECTED)

    assert record == {**EXPECTED, "commit": "b" * 40, "result": "succeeded"}


def test_a_verified_empty_history_is_marked_as_such():
    record = gate.accepted_from_builds({"count": 0, "value": []}, EXPECTED)

    assert record == {**EXPECTED, "history": "empty"}
    chosen = gate.choose_accepted(
        "f" * 40, record, EXPECTED, is_ancestor=lambda a, b: True, exists=lambda c: True
    )
    assert chosen == (gate.BOOTSTRAP_COMMIT, "bootstrap")


@pytest.mark.parametrize(
    "response",
    [
        {},
        {"count": 2, "value": [_build()]},
        {"count": 1, "value": [{"sourceVersion": "b" * 40}]},
        {"count": "1", "value": [_build()]},
    ],
)
def test_an_unreadable_answer_is_not_an_empty_history(response):
    with pytest.raises(gate.NoAcceptedHistory):
        gate.accepted_from_builds(response, EXPECTED)


def test_an_empty_history_for_another_pipeline_is_refused():
    record = {**EXPECTED, "pipeline": "other", "history": "empty"}

    with pytest.raises(gate.NoAcceptedHistory):
        gate.choose_accepted(
            "f" * 40, record, EXPECTED, is_ancestor=lambda a, b: True, exists=lambda c: True
        )


def test_a_short_name_and_its_host_name_are_both_kept():
    text = (
        "| Field | Value |\n| --- | --- |\n"
        "| Registry name | fabrikamacr |\n"
        "| Login server | fabrikamacr.azurecr.io |\n"
    )

    values = gate.environment_values(text)

    assert values == {"fabrikamacr": "resource", "fabrikamacr.azurecr.io": "host"}
