"""Clearance inspects archive members while the signed bytes stay in quarantine."""

import gzip
import io
import stat
import tarfile
import zipfile

import pytest

from scripts import gate_support as gate

MARKER = "syntheticrestrictedmarker"


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    # No reference files or outside services are needed for these checks.
    monkeypatch.setattr(gate, "_reference_values", lambda root: {MARKER: "resource"})
    directory = tmp_path / "quarantine" / "packages"
    directory.mkdir(parents=True)
    return directory


def _pack(path, entries, *, link=False):
    if path.suffix == ".whl":
        with zipfile.ZipFile(path, "w") as package:
            for name, data in entries:
                item = zipfile.ZipInfo(name)
                item.external_attr = ((stat.S_IFLNK if link else stat.S_IFREG) | 0o644) << 16
                package.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED)
    else:
        with tarfile.open(path, "w:gz") as package:
            for name, data in entries:
                item = tarfile.TarInfo(name)
                if link:
                    item.type = tarfile.SYMTYPE
                    item.linkname = "other"
                item.size = len(data)
                package.addfile(item, io.BytesIO(data))


@pytest.mark.parametrize("suffix", [".whl", ".tgz"])
@pytest.mark.parametrize("in_name", [False, True])
def test_clearance_reports_only_the_outer_package_and_class(evidence, suffix, in_name):
    package = evidence / ("studio" + suffix)
    name = f"pkg/{MARKER}/app.js" if in_name else "pkg/app.js"
    data = b"clean" if in_name else f"source = '{MARKER}'".encode()
    _pack(package, [(name, data)])
    before = package.read_bytes()
    if not in_name:
        assert MARKER.encode() not in before
    root = evidence.parent
    assert gate.evidence_value_leaks(root, root) == [(f"packages/{package.name}", "resource")]
    assert package.read_bytes() == before
    gate.write_receipt(root, root / gate.RECEIPT)
    output = root.parent / "published"
    with pytest.raises(gate.Uncertified) as error:
        gate.publish_cleared(root, output, root)
    assert MARKER not in str(error.value)
    assert not root.exists() and not output.exists()


@pytest.mark.parametrize("suffix", [".whl", ".tgz"])
def test_publish_cleared_preserves_package_bytes(evidence, suffix):
    package = evidence / ("studio" + suffix)
    _pack(package, [("pkg/app.js", b"clean"), ("pkg/other.js", b"ok")])
    before = package.read_bytes()
    root = evidence.parent
    gate.write_receipt(root, root / gate.RECEIPT)
    output = root.parent / "published"
    gate.publish_cleared(root, output, root)
    assert gate.certified(output)
    assert (output / "packages" / package.name).read_bytes() == before
    assert sorted(p.name for p in (output / "packages").iterdir()) == [package.name]


@pytest.mark.parametrize("suffix", [".whl", ".tgz"])
@pytest.mark.parametrize(
    "fault",
    ["truncated", "link", "dotdot", "credential", "nested", "size", "count", "total", "compressed"],
)
def test_invalid_or_excessive_members_are_never_certified(evidence, suffix, fault, monkeypatch):
    package = evidence / ("studio" + suffix)
    member = {"dotdot": "pkg/../x", "credential": "pkg/.env.test"}.get(fault, "pkg/data")
    content = gzip.compress(MARKER.encode()) if fault == "nested" else b"12345"
    _pack(package, [(member, content), ("pkg/second", b"56789")], link=fault == "link")
    if fault == "truncated":
        package.write_bytes(package.read_bytes()[:-4])
    elif fault == "size":
        monkeypatch.setattr(gate, "_MAX_PACKAGE_MEMBER", 4)
    elif fault == "count":
        monkeypatch.setattr(gate, "_MAX_PACKAGE_ENTRIES", 1)
    elif fault == "total":
        monkeypatch.setattr(gate, "_MAX_PACKAGE_CONTENT", 9)
    elif fault == "compressed":
        monkeypatch.setattr(gate, "_MAX_PACKAGE_ARCHIVE", 32)
    root = evidence.parent
    gate.write_receipt(root, root / gate.RECEIPT)
    output = root.parent / "published"
    with pytest.raises(gate.Uncertified) as error:
        gate.publish_cleared(root, output, root)
    assert MARKER not in str(error.value)
    assert not root.exists() and not output.exists()


@pytest.mark.parametrize("suffix", [".whl", ".tgz"])
def test_local_cleanup_removes_only_the_affected_archive(evidence, suffix):
    package = evidence / ("studio" + suffix)
    _pack(package, [("pkg/item.js", MARKER.encode())])
    kept = evidence / "qualification.json"
    kept.write_text("{}")
    report = gate.remove_rejected_evidence(evidence.parent, evidence.parent)
    assert report.removed == 1 and report.failed == 0
    assert not package.exists() and kept.exists()
    assert MARKER not in str(report.lines)


def test_an_input_lock_entry_does_not_exempt_a_staged_wheel(evidence):
    import hashlib

    package = evidence / "studio.whl"
    _pack(package, [("pkg/value", MARKER.encode())])
    digest = hashlib.sha256(package.read_bytes()).hexdigest()
    root = evidence.parent
    (root / "uv.lock").write_text(
        f'{{ url = "https://example.test/{package.name}", hash = "sha256:{digest}" }}'
    )
    assert gate.evidence_value_leaks(root, root) == [("packages/studio.whl", "resource")]


@pytest.mark.parametrize("suffix", [".whl", ".tgz"])
def test_member_budget_allows_exact_limit(evidence, monkeypatch, suffix):
    package = evidence / ("studio" + suffix)
    _pack(package, [("pkg/one", b"12345"), ("pkg/two", b"67890")])
    monkeypatch.setattr(gate, "_MAX_PACKAGE_ENTRIES", 2)
    monkeypatch.setattr(gate, "_MAX_PACKAGE_MEMBER", 5)
    monkeypatch.setattr(gate, "_MAX_PACKAGE_CONTENT", 10)
    monkeypatch.setattr(gate, "_MAX_PACKAGE_ARCHIVE", len(package.read_bytes()))
    assert not gate.evidence_value_leaks(evidence.parent, evidence.parent)
