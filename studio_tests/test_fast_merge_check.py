"""Coverage and refusal checks for the local merge check runner."""

import errno

import pytest

from scripts import gate_support
from scripts.fast_merge_check import STARTUP_LOG_BYTES, JunitCounts, Run, plan_shards, read_junit
from scripts.fast_merge_reference import classify
from scripts.fast_merge_scan import check_tree, first_parent_trees


def test_shards_keep_every_file_and_collection_skip_exactly_once():
    collection = {
        "items": [
            "test_large.py::test_one",
            "test_large.py::test_two",
            "test_small.py::test_x[a::b]",
        ],
        "skipped": ["test_skipped.py"],
    }

    shards = plan_shards(collection, 14)

    assert len(shards) == 3
    assert sorted(path for shard in shards for path in shard) == [
        "test_large.py",
        "test_skipped.py",
        "test_small.py",
    ]


def test_junit_distinguishes_collection_skips_and_setup_errors(tmp_path):
    xml = tmp_path / "report.xml"
    xml.write_text(
        '<testsuites><testsuite tests="4" errors="1" failures="1" skipped="1">'
        '<testcase name="passed"/><testcase name="collection"><skipped/></testcase>'
        '<testcase name="failed"><failure/></testcase>'
        '<testcase name="broken"><error/></testcase></testsuite></testsuites>'
    )

    assert read_junit(xml) == JunitCounts(4, 1, 1, 1)


def test_reference_receipt_keeps_only_status_and_match_classes():
    diagnostics = (
        "Stop for the owner (10-RULES.md section 4; rule 17): an environment value is\n"
        "outside source-of-truth/AZURE_INVENTORY.md. Only the path and class are shown.\n"
        "Environment value (host) in a release file: some/diagnostic.md\n"
        "Environment value (guid) in a release file: another/path.md\n"
    )
    assert classify(1, diagnostics, "a" * 40) == {"result": "match", "classes": ["guid", "host"]}
    assert classify(0, "unexpected", "a" * 40) == {"result": "error", "classes": []}
    assert classify(4, "reference unavailable", "a" * 40) == {"result": "error", "classes": []}


def test_first_parent_range_includes_merge_and_linear_results():
    history = "tip linear\nlinear merge\nmerge base branch\n"
    assert first_parent_trees(history, "base") == [
        ("merge", "base"),
        ("linear", "merge"),
        ("tip", "linear"),
    ]
    with pytest.raises(ValueError, match="first-parent"):
        first_parent_trees(history, "branch")


def test_credential_file_is_refused_from_tree_metadata():
    entry = f"100644 blob {'0' * 40}\tconfig/.env.local"

    with pytest.raises(ValueError, match="no blobs read"):
        check_tree(gate_support, [entry])


def test_failed_startup_keeps_only_a_bounded_redacted_log(tmp_path, monkeypatch):
    key = "synthetic-store-key-for-test"
    run = Run(tmp_path, {"STUDIO_STORE_MAC_KEY": key}, {}, [])

    def failed_launch(command, cwd, env, stream, timeout):
        stream.write(b"earlier output\n" + b"partial-line " * STARTUP_LOG_BYTES + b"\n")
        stream.write(f"Store key {key}\nSynthetic analyst access code: one-use\n".encode())
        stream.write(b"Authorization: Bearer model-token\n")
        raise FileNotFoundError(errno.ENOENT, "private child input")

    monkeypatch.setattr(run, "execute", failed_launch)
    assert run.step("supplier", ["fake-supplier"], startup_log=True) == 127
    saved = (tmp_path / "supplier.log").read_bytes()
    assert len(saved) <= STARTUP_LOG_BYTES
    assert b"earlier output omitted" in saved
    assert b"Store key [redacted]" in saved
    assert b"access code: [redacted]" in saved
    assert b"Bearer [redacted]" in saved
    assert b"FileNotFoundError (errno 2)" in saved
    assert all(
        text not in saved
        for text in (key.encode(), b"one-use", b"model-token", b"private child input")
    )
