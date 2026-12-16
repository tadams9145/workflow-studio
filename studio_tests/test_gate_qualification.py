"""The gate must bind the installed exercises to the candidate and the upgrade to UAT-3."""

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from scripts import qualify_seeded_guide as guide
from scripts import release_packages as release

ROOT = Path(__file__).resolve().parents[1]


def test_all_four_qualifications_are_required_after_build_for_normal_and_release_gates():
    script = (ROOT / "scripts/gate.sh").read_text().replace("\\\n  ", " ")
    requirements = script.split("need wheelhouse wheelhouse", 1)[1].split("step pytest ", 1)[0]
    direct = requirements.rsplit("fi\n", 1)[-1]
    assert 'PACKAGES=(--artifacts "$SDK" --wheelhouse "$WHEELS")' in direct
    for step, command in (
        ("q01", "scripts/q01_acceptance.py"),
        ("invoice-workers", "scripts/qualify_invoice_workers.py"),
        ("seeded-guide", "-m scripts.qualify_seeded_guide"),
        ("studio-upgrade", "scripts/qualify_studio_upgrade.py"),
    ):
        line = next(line for line in direct.splitlines() if line.startswith(f"step {step} "))
        assert f'"$PY" {command}' in line and "limited " in line and "--cell" not in line
        if step != "studio-upgrade":
            assert '"${PACKAGES[@]}"' in line and f'--output "$OUT/{step}.json"' in line
        if step == "seeded-guide":
            assert '--port "$PORT"' in line


@pytest.mark.parametrize("change", ["changed", "removed", "added", "linked", "partial"])
def test_guide_accepts_exact_normal_build_and_verifies_all_three_source_archives(tmp_path, change):
    version = release.version()
    hashes = {}
    sources = []
    for name in release.archive_names(version):
        if name.endswith(".whl"):
            sources.append(name.removesuffix("-py3-none-any.whl") + ".tar.gz")
    for name in (*release.archive_names(version), *sources):
        (tmp_path / name).write_bytes(name.encode())
        hashes[name] = hashlib.sha256(name.encode()).hexdigest()

    def manifest():
        record = {"version": version, "network": "offline", "artifacts": hashes}
        (tmp_path / "build-manifest.json").write_text(json.dumps(record))
        (tmp_path / "SHA256SUMS").write_text(release.checksums(hashes))

    manifest()
    assert guide.archive_hashes(tmp_path, version) == hashes
    first = tmp_path / sources[0]
    if change == "changed":
        first.write_bytes(b"changed")
    elif change == "linked":
        first.rename(tmp_path / "actual")
        first.symlink_to(tmp_path / "actual")
    elif change == "added":
        (tmp_path / "unexpected.tar.gz").write_bytes(b"extra")
    else:
        first.unlink()
        if change == "partial":
            hashes.pop(first.name)
            manifest()
    with pytest.raises(guide.Failure):
        guide.archive_hashes(tmp_path, version)


@pytest.mark.parametrize("change", ["changed", "added", "removed", "mode", "link", "proof"])
def test_extracted_tree_matches_the_committed_git_blobs_before_and_after_build(tmp_path, change):
    from scripts import gate_sources as source

    root = tmp_path / "candidate"
    root.mkdir()
    data = b"from sdk import application\n"
    app = root / "app.py"
    app.write_bytes(data)
    blob = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()
    rows = [
        f"100644 blob {blob}\tapp.py",
        "100644 blob " + "c" * 40 + "\t" + source.gate.RESTRICTED_PATHS[0],
    ]
    proof = source.receipt("a" * 40, "b" * 40, rows)
    assert source.gate.RESTRICTED_PATHS[0] not in json.dumps(proof)
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    record = inputs / "source.json"
    record.write_text(json.dumps(proof))
    (inputs / "toolchain.iid").write_text("sha256:" + "d" * 64)
    for name in (
        ".demo-tmp/gate/wheelhouse/library.whl",
        ".venv/bin/python",
        "studio-ui/node_modules/package/index.js",
        "studio-ui/tsconfig.tsbuildinfo",
        "studio-ui/dist/index.html",
        "__pycache__/app.pyc",
    ):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"generated")
    evidence = source.archive_evidence(root, inputs)
    assert evidence["source_tree"] == "b" * 40
    assert evidence["source_commit"] == "a" * 40
    assert evidence["image"] == "sha256:" + "d" * 64
    assert evidence["image_role"] == "gate_toolchain"
    assert len(evidence["source_index_sha256"]) == 64
    if change == "changed":
        app.write_bytes(b"new content")
    elif change == "added":
        (root / "extra.py").write_bytes(b"new")
    elif change == "removed":
        app.unlink()
    elif change == "mode":
        app.chmod(0o755)
    elif change == "link":
        app.rename(tmp_path / "original")
        app.symlink_to(tmp_path / "original")
    else:
        record.write_text(json.dumps({**proof, "source_tree": None}))
    with pytest.raises(ValueError):
        source.archive_evidence(root, inputs)


def test_qualified_source_can_never_replace_a_dirty_local_checkout(tmp_path, monkeypatch):
    from scripts import q01_acceptance as q01

    root = tmp_path / "checkout"
    root.mkdir()
    (root / ".git").write_text("gitdir: independent-worktree")
    monkeypatch.setenv("GATE_INPUTS", str(tmp_path / "unverified"))
    monkeypatch.setattr(
        q01.subprocess,
        "check_output",
        lambda command, **kwargs: "b" * 40 if "rev-parse" in command else b" M dirty.py",
    )
    assert q01.source_evidence(root)["source_tree"] is None
    assert q01.source_evidence(root)["image"] is None
    (root / ".git").unlink()
    with pytest.raises(FileNotFoundError):
        q01.source_evidence(root)


@pytest.mark.parametrize(
    "bad", ["", "mutable:local", "sha256:" + "a" * 63, "sha256:" + "a" * 64 + "\nextra"]
)
def test_gate_requires_a_complete_immutable_toolchain_id(tmp_path, bad):
    from scripts import gate_sources as source

    (tmp_path / "toolchain.iid").write_text(bad)
    with pytest.raises(ValueError):
        source.toolchain_image(tmp_path)


def test_linux_q01_and_invoice_identify_the_toolchain_but_native_runs_have_no_image(
    tmp_path, monkeypatch
):
    from scripts import gate_sources as source
    from scripts import q01_acceptance as q01
    from scripts import qualify_invoice_workers as invoice

    inputs = tmp_path / "inputs"
    inputs.mkdir()
    image = "sha256:" + "f" * 64
    (inputs / "toolchain.iid").write_text(image + "\n")
    rows = ["100644 blob " + "a" * 40 + "\tsynthetic.py"]
    (inputs / "source.json").write_text(json.dumps(source.receipt("c" * 40, "b" * 40, rows)))
    (tmp_path / "build-manifest.json").write_text("{}")
    monkeypatch.setattr(source, "_files", lambda *_: rows)
    monkeypatch.setattr(q01, "packages", lambda _: ("1.0.0", {}))
    monkeypatch.setattr(q01, "check_sources", lambda *_: None)
    monkeypatch.setattr(
        q01.subprocess,
        "check_output",
        lambda command, **kwargs: "v24" if command[0] == "node" else "",
    )
    native = q01.source_evidence
    root = tmp_path / "export"
    root.mkdir()
    monkeypatch.setenv("GATE_INPUTS", str(inputs))
    monkeypatch.setattr(q01, "source_evidence", lambda _: native(root))
    for exercise in (q01, invoice):
        result = exercise.inputs(tmp_path)
        assert (result["image"], result["image_role"]) == (image, "gate_toolchain")
    (root / ".git").mkdir()
    for exercise in (q01, invoice):
        result = exercise.inputs(tmp_path)
        assert (result["image"], result["image_role"]) == (None, None)


def _tar(name, data, *, link=False):
    result = io.BytesIO()
    with tarfile.open(fileobj=result, mode="w") as archive:
        member = tarfile.TarInfo(name)
        if link:
            member.type = tarfile.SYMTYPE
            member.linkname = "elsewhere"
        else:
            member.size = len(data)
        archive.addfile(member, io.BytesIO(data))
    return result.getvalue()


def test_upgrade_only_accepts_the_attested_files_even_when_git_history_is_absent(
    tmp_path, monkeypatch
):
    from scripts import gate_sources as source
    from scripts import qualify_studio_upgrade as upgrade

    inputs = tmp_path / "inputs"
    inputs.mkdir()
    monkeypatch.setenv("GATE_INPUTS", str(inputs))
    monkeypatch.setattr(upgrade, "ROOT", tmp_path / "candidate")
    target = tmp_path / "extracted"
    name = source.SOURCES[0] + "/demo.py"
    archive = inputs / "uat-3.tar"
    with pytest.raises((FileNotFoundError, RuntimeError)):
        upgrade._archive(target)
    archive.write_bytes(_tar(name, b"synthetic"))
    with pytest.raises(ValueError):
        upgrade._archive(target)
    expected = hashlib.sha256(name.encode() + b"\0" + hashlib.sha256(b"synthetic").digest())
    monkeypatch.setattr(source, "UAT_FILES_SHA256", expected.hexdigest())
    for value in (
        _tar(name, b"tampered"),
        _tar(name, b"", link=True),
        _tar("../outside", b"unexpected"),
        _tar("docs/demo.py", b"unexpected"),
    ):
        archive.write_bytes(value)
        with pytest.raises(ValueError):
            upgrade._archive(target)
        assert not target.exists()
    archive.write_bytes(_tar(name, b"synthetic"))
    upgrade._archive(target)
    assert (target / name).read_bytes() == b"synthetic"


def test_shallow_checkout_uses_only_pinned_offline_package_sources(tmp_path, monkeypatch):
    import subprocess

    from scripts import gate_sources as source

    def absent(command, **options):
        assert options["env"]["GIT_ALLOW_PROTOCOL"] == ""
        assert options["env"]["GIT_NO_LAZY_FETCH"] == "1"
        assert "rev-parse" in command or "cat-file" in command
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, "run", absent)
    assert source.baseline(tmp_path, tmp_path) is None
    name = source.SOURCES[1] + "/runtime.py"
    data = _tar(name, b"historical")
    cached = tmp_path / "uat-3.tar"
    cached.write_bytes(data)
    with pytest.raises(ValueError):
        source.baseline(tmp_path, tmp_path)
    expected = hashlib.sha256(name.encode() + b"\0" + hashlib.sha256(b"historical").digest())
    monkeypatch.setattr(source, "UAT_FILES_SHA256", expected.hexdigest())
    assert source.baseline(tmp_path, tmp_path) == {name: b"historical"}
    cached.rename(tmp_path / "external")
    cached.symlink_to(tmp_path / "external")
    assert source.baseline(tmp_path, tmp_path) is None
