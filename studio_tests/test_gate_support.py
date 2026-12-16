"""The gate's helpers: kept findings by file and rule, counts, rehearsal types and wheels."""

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest
from packaging.tags import Tag

from scripts import gate_support as gate

ROOT = Path(__file__).resolve().parents[1]


def _ruff_row(root: Path, name: str, code: str) -> dict[str, object]:
    return {"filename": str(root / name), "code": code, "message": "m", "location": {"row": 1}}


def test_lint_findings_are_kept_by_relative_file_and_rule(tmp_path):
    rows = [
        _ruff_row(tmp_path, "a/one.py", "E402"),
        _ruff_row(tmp_path, "a/one.py", "E402"),
        _ruff_row(tmp_path, "b.py", "I001"),
    ]

    found = gate.lint_findings(json.dumps(rows), tmp_path)

    assert found == Counter({("a/one.py", "E402"): 2, ("b.py", "I001"): 1})


def test_format_findings_read_both_ruff_output_shapes():
    concise = (
        "SDK_HANDOFF.md:199:19: unformatted: File would be reformatted\n"
        "pkg/mod.py:2:1: unformatted: File would be reformatted\n"
        "2 files would be reformatted, 9 files already formatted\n"
    )
    older = "Would reformat: pkg/mod.py\n1 file would be reformatted\n"

    assert gate.format_findings(concise) == Counter(
        {("SDK_HANDOFF.md", "format"): 1, ("pkg/mod.py", "format"): 1}
    )
    assert gate.format_findings(older) == Counter({("pkg/mod.py", "format"): 1})


def test_mypy_findings_count_errors_by_file_and_code_and_ignore_notes():
    text = (
        "packages/workflow-studio-server/src/workflow_studio_server/api.py:958: error: Function is missing a return type annotation  "
        "[no-untyped-def]\n"
        "packages/workflow-studio-server/src/workflow_studio_server/api.py:964: error: Function is missing a return type annotation  "
        "[no-untyped-def]\n"
        "packages/workflow-studio-server/src/workflow_studio_server/hosted.py:236: error: Cannot find implementation  [import-not-found]\n"
        "packages/workflow-studio-server/src/workflow_studio_server/hosted.py:236: note: See https://mypy.readthedocs.io/\n"
        "Found 3 errors in 2 files (checked 165 source files)\n"
    )

    assert gate.mypy_findings(text) == Counter(
        {
            (
                "packages/workflow-studio-server/src/workflow_studio_server/api.py",
                "no-untyped-def",
            ): 2,
            (
                "packages/workflow-studio-server/src/workflow_studio_server/hosted.py",
                "import-not-found",
            ): 1,
        }
    )


def test_an_unparsed_mypy_error_line_is_refused_not_dropped():
    with pytest.raises(ValueError, match="unrecognised"):
        gate.mypy_findings(
            "packages/workflow-studio-server/src/workflow_studio_server/api.py:9: error: no code here\n"
        )


def test_comparison_fails_on_growth_and_on_unrecorded_shrinkage():
    baseline = Counter({("a.py", "E402"): 2, ("b.py", "I001"): 1})

    same = gate.compare(Counter(baseline), baseline)
    grown = gate.compare(Counter({("a.py", "E402"): 3, ("b.py", "I001"): 1}), baseline)
    new = gate.compare(baseline + Counter({("c.py", "F401"): 1}), baseline)
    shrunk = gate.compare(Counter({("a.py", "E402"): 1}), baseline)

    assert same.passed and not same.grown and not same.shrunk
    assert not grown.passed and grown.grown == [("a.py", "E402", 2, 3)]
    assert not new.passed and new.grown == [("c.py", "F401", 0, 1)]
    assert not shrunk.passed and not shrunk.grown
    assert shrunk.shrunk == [("a.py", "E402", 2, 1), ("b.py", "I001", 1, 0)]


def test_update_writes_a_shrunk_baseline_and_refuses_a_grown_one(tmp_path):
    path = tmp_path / "baseline.json"
    path.write_text(
        json.dumps({"ruff-lint": [{"file": "a.py", "rule": "E402", "count": 2}]}),
        encoding="utf-8",
    )

    gate.update_baseline(path, "ruff-lint", Counter({("a.py", "E402"): 1}))
    assert gate.load_baseline(path, "ruff-lint") == Counter({("a.py", "E402"): 1})

    with pytest.raises(ValueError, match="only shrink"):
        gate.update_baseline(path, "ruff-lint", Counter({("a.py", "E402"): 2}))
    assert gate.load_baseline(path, "ruff-lint") == Counter({("a.py", "E402"): 1})


def test_the_recorded_baseline_holds_the_first_runs_findings_by_file_and_rule():
    baseline = ROOT / "scripts/gate_baseline.json"

    lint = gate.load_baseline(baseline, "ruff-lint")
    formatting = gate.load_baseline(baseline, "ruff-format")
    typing = gate.load_baseline(baseline, "mypy")

    # Lane 7A removed the unused code, formatted what the tag left unformatted and fixed the
    # type findings its renamed files could not carry; one untouched record keeps its finding.
    assert sum(lint.values()) == 0
    assert sum(formatting.values()) == 1
    assert sum(typing.values()) == 0
    assert all(rule != "format" for _, rule in lint)
    assert all(
        path.startswith(
            (
                "packages/workflow-studio-server/src/workflow_studio_server/",
                "packages/workflow-studio-sdk/src/",
            )
        )
        for path, _ in typing
    )


def test_tap_and_junit_counts_are_read_exactly(tmp_path):
    tap = "TAP version 13\n# tests 213\n# suites 0\n# pass 212\n# fail 1\n# cancelled 0\n"
    tap += "# skipped 0\n# todo 0\n# duration_ms 520\n"
    junit = tmp_path / "pytest.xml"
    junit.write_text(
        '<?xml version="1.0"?><testsuites><testsuite name="pytest" errors="1" failures="2" '
        'skipped="3" tests="40"></testsuite></testsuites>',
        encoding="utf-8",
    )

    assert gate.tap_counts(tap) == {
        "tests": 213,
        "pass": 212,
        "fail": 1,
        "cancelled": 0,
        "skipped": 0,
        "todo": 0,
    }
    assert gate.junit_counts(junit) == {
        "tests": 40,
        "passed": 34,
        "failed": 2,
        "errors": 1,
        "skipped": 3,
    }


def test_count_check_fails_below_the_floor_or_on_any_failure_or_skip():
    floors = {"pytest": {"passed": 10, "skipped": 0}}

    assert (
        gate.check_counts("pytest", {"passed": 11, "failed": 0, "errors": 0, "skipped": 0}, floors)
        == []
    )
    assert gate.check_counts(
        "pytest", {"passed": 9, "failed": 0, "errors": 0, "skipped": 0}, floors
    ) == ["pytest: 9 passed, below the recorded 10"]
    assert gate.check_counts(
        "pytest", {"passed": 10, "failed": 1, "errors": 0, "skipped": 1}, floors
    ) == ["pytest: 1 failed", "pytest: 1 skipped, above the recorded 0"]


def test_rehearsal_types_are_every_offered_type_that_reserves_no_workflow_id():
    from workflow_studio_server import type_packs

    offered = sorted({pack.descriptor.id for pack in type_packs.packs()})
    assert {"invoice-discrepancy", "sales-movers-review", "supplier-onboarding"} <= set(
        gate.rehearsal_types()
    )
    # A type is rehearsed by ID, which names its default version.
    assert gate.rehearsal_types() == [
        kind for kind in offered if type_packs.get(kind).descriptor.workflow_id is None
    ]
    # The pricing review's default version reserves its workflow ID, so it keeps a rehearsal
    # of its own, whatever its later versions are.
    assert type_packs.get("pricing-review").descriptor.workflow_id is not None


def test_browser_files_must_each_be_named_once_with_what_they_are(tmp_path):
    for name in ("a", "b", "rehearsal", "walk"):
        (tmp_path / f"{name}.browser.mjs").write_text("", encoding="utf-8")
    manifest = {"check": ["a", "b"], "rehearsal": ["rehearsal"], "walk-through": ["walk"]}

    assert gate.browser_problems(tmp_path, manifest) == []

    (tmp_path / "c.browser.mjs").write_text("", encoding="utf-8")
    manifest["check"].append("gone")
    manifest["rehearsal"].append("a")
    assert gate.browser_problems(tmp_path, manifest) == [
        "studio-ui/tests/c.browser.mjs is not named in the gate",
        "the gate names gone, which has no browser file",
        "the gate names a more than once",
    ]


EXPORT = """\
# This file was autogenerated by uv
anyio==4.16.0 \\
    --hash=sha256:{anyio}
colorama==0.4.6 ; sys_platform == 'win32' \\
    --hash=sha256:{colorama}
orjson==3.13.0 \\
    --hash=sha256:{orjson_linux} \\
    --hash=sha256:{orjson_mac}
"""


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _lock(names: dict[str, bytes]) -> dict[str, object]:
    def wheel(filename: str) -> dict[str, str]:
        return {
            "url": f"https://files.example.invalid/{filename}",
            "hash": "sha256:" + _digest(names[filename]),
        }

    return {
        "package": [
            {
                "name": "anyio",
                "version": "4.16.0",
                "wheels": [wheel("anyio-4.16.0-py3-none-any.whl")],
            },
            {
                "name": "colorama",
                "version": "0.4.6",
                "wheels": [wheel("colorama-0.4.6-py2.py3-none-any.whl")],
            },
            {
                "name": "orjson",
                "version": "3.13.0",
                "sdist": {"url": "https://files.example.invalid/orjson-3.13.0.tar.gz"},
                "wheels": [
                    wheel("orjson-3.13.0-cp312-cp312-manylinux_2_17_aarch64.whl"),
                    wheel("orjson-3.13.0-cp312-cp312-macosx_15_0_arm64.whl"),
                ],
            },
        ]
    }


@pytest.fixture
def wheel_inputs():
    blobs = {
        "anyio-4.16.0-py3-none-any.whl": b"anyio",
        "colorama-0.4.6-py2.py3-none-any.whl": b"colorama",
        "orjson-3.13.0-cp312-cp312-manylinux_2_17_aarch64.whl": b"orjson linux",
        "orjson-3.13.0-cp312-cp312-macosx_15_0_arm64.whl": b"orjson mac",
    }
    export = EXPORT.format(
        anyio=_digest(blobs["anyio-4.16.0-py3-none-any.whl"]),
        colorama=_digest(blobs["colorama-0.4.6-py2.py3-none-any.whl"]),
        orjson_linux=_digest(blobs["orjson-3.13.0-cp312-cp312-manylinux_2_17_aarch64.whl"]),
        orjson_mac=_digest(blobs["orjson-3.13.0-cp312-cp312-macosx_15_0_arm64.whl"]),
    )
    tags = [
        Tag("cp312", "cp312", "manylinux_2_17_aarch64"),
        Tag("py3", "none", "any"),
    ]
    environment = {"sys_platform": "linux", "platform_machine": "aarch64"}
    return blobs, export, _lock(blobs), tags, environment


def test_wheel_plan_takes_the_platforms_locked_wheel_and_honours_markers(wheel_inputs):
    blobs, export, lock, tags, environment = wheel_inputs

    plan = gate.plan_wheelhouse(export, lock, tags, environment)

    assert [entry.filename for entry in plan] == [
        "anyio-4.16.0-py3-none-any.whl",
        "orjson-3.13.0-cp312-cp312-manylinux_2_17_aarch64.whl",
    ]
    assert all(entry.sha256 == _digest(blobs[entry.filename]) for entry in plan)


def test_wheel_plan_names_a_package_with_no_wheel_for_this_platform(wheel_inputs):
    _, export, lock, _, environment = wheel_inputs
    mac_only = [Tag("cp312", "cp312", "win_amd64"), Tag("py3", "none", "any")]

    with pytest.raises(ValueError, match=r"orjson==3\.13\.0 has no locked wheel for this platform"):
        gate.plan_wheelhouse(export, lock, mac_only, environment)


def test_wheelhouse_reuses_verified_files_fetches_the_rest_and_refuses_a_bad_hash(
    wheel_inputs, tmp_path
):
    blobs, export, lock, tags, environment = wheel_inputs
    plan = gate.plan_wheelhouse(export, lock, tags, environment)
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "anyio-4.16.0-py3-none-any.whl").write_bytes(blobs["anyio-4.16.0-py3-none-any.whl"])
    fetched: list[str] = []

    def fetch(url: str) -> bytes:
        fetched.append(url)
        return blobs[url.rsplit("/", 1)[1]]

    out = tmp_path / "wheels"
    gate.build_wheelhouse(plan, out, cache, fetch)

    assert fetched == [
        "https://files.example.invalid/orjson-3.13.0-cp312-cp312-manylinux_2_17_aarch64.whl"
    ]
    assert sorted(path.name for path in out.iterdir()) == [entry.filename for entry in plan]

    def tampered(url: str) -> bytes:
        return b"not the locked wheel"

    with pytest.raises(ValueError, match="does not match the lock"):
        gate.build_wheelhouse(plan, tmp_path / "again", tmp_path / "empty-cache", tampered)


@pytest.mark.parametrize(
    "path",
    [
        "studio-ui/src/App.tsx",
        "studio-ui/src/styles.css",
        "studio-ui/index.html",
        "studio-ui/tests/type-rehearsal-journey.mjs",
        "studio-ui/tests/pricing-rehearsal.browser.mjs",
        "scripts/type_demo_rehearsal.py",
        "scripts/pricing_demo_rehearsal.py",
        "scripts/type_rehearsal_breakage_check.py",
        "packages/workflow-studio-server/src/workflow_studio_server/packs/supplier_onboarding.py",
        "packages/workflow-studio-server/src/workflow_studio_server/type_packs.py",
    ],
)
def test_a_screen_or_rehearsal_change_needs_the_breakage_check(path):
    assert gate.needs_breakage(["README.md", path]) == [path]


def test_other_changes_do_not_need_the_breakage_check():
    # packages/workflow-studio-server/src/workflow_studio_server/api.py now counts: the seed script imports it (studio_tests/test_gate_round3.py).
    assert (
        gate.needs_breakage(
            ["docs/reference/tester-guide.md", "studio_tests/test_foundation.py", "uv.lock"]
        )
        == []
    )
