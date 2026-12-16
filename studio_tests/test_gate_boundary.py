"""The restricted inventory never enters the gate's archives, staging, image or evidence (WK-10).

Each test builds a synthetic tree whose restricted file holds a random sentinel and checks
that the sentinel does not come out the other side. No test reads the real inventory.
"""

import io
import json
import tarfile
import uuid
from pathlib import Path

import pytest

from scripts import gate_support as gate

ROOT = Path(__file__).resolve().parents[1]
RESTRICTED = "source-of-truth/AZURE_INVENTORY.md"


@pytest.fixture
def tree(tmp_path):
    # A synthetic identifier: a fresh random GUID, an environment value by its class.
    sentinel = str(uuid.uuid4())
    root = tmp_path / "repo"
    (root / "source-of-truth").mkdir(parents=True)
    (root / RESTRICTED).write_text(f"# synthetic\n{sentinel} subscription line\n", "utf-8")
    (root / "source-of-truth/README.md").write_text("plan\n", "utf-8")
    (root / "scripts").mkdir()
    (root / "scripts/tool.py").write_text("print('release source')\n", "utf-8")
    files = [RESTRICTED, "source-of-truth/README.md", "scripts/tool.py"]
    return root, files, sentinel


def _archive(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_the_restricted_paths_name_the_inventory_and_give_git_excludes():
    assert RESTRICTED in gate.RESTRICTED_PATHS
    assert gate.restricted_pathspecs() == [f":(exclude){path}" for path in gate.RESTRICTED_PATHS]


def test_release_files_leave_out_the_restricted_paths(tree):
    _, files, _ = tree

    assert gate.release_files(files) == ["source-of-truth/README.md", "scripts/tool.py"]
    assert gate.release_files(["./" + RESTRICTED]) == []


def test_an_archive_with_a_restricted_member_is_refused_and_nothing_is_passed_on(tree):
    root, _, sentinel = tree
    clean = _archive({"scripts/tool.py": b"print('release source')\n"})
    leaking = _archive(
        {
            "scripts/tool.py": b"print('release source')\n",
            RESTRICTED: (root / RESTRICTED).read_bytes(),
        }
    )

    passed = io.BytesIO()
    gate.filter_archive(io.BytesIO(clean), passed)
    with tarfile.open(fileobj=io.BytesIO(passed.getvalue())) as archive:
        assert archive.getnames() == ["scripts/tool.py"]

    refused = io.BytesIO()
    with pytest.raises(ValueError, match="restricted path"):
        gate.filter_archive(io.BytesIO(leaking), refused)
    assert sentinel.encode() not in refused.getvalue()


def test_staging_for_the_scan_copies_release_files_only(tree, tmp_path):
    root, files, sentinel = tree
    staged = tmp_path / "staged"

    gate.stage(root, files, staged)

    names = sorted(p.relative_to(staged).as_posix() for p in staged.rglob("*") if p.is_file())
    assert names == ["scripts/tool.py", "source-of-truth/README.md"]
    assert all(sentinel.encode() not in p.read_bytes() for p in staged.rglob("*") if p.is_file())


def test_staging_refuses_a_link_that_leads_to_a_restricted_file(tree, tmp_path):
    root, files, _ = tree
    (root / "scripts/alias.md").symlink_to(root / RESTRICTED)

    with pytest.raises(ValueError, match="restricted path"):
        gate.stage(root, [*files, "scripts/alias.md"], tmp_path / "staged")


def test_the_scan_keeps_only_rule_file_and_line(tree, tmp_path):
    _, _, sentinel = tree
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps(
            [
                {
                    "RuleID": "generic-api-key",
                    "File": "/scratch/scan-tree/scripts/tool.py",
                    "StartLine": 3,
                    "Match": f"key = {sentinel}",
                    "Secret": sentinel,
                    "Line": sentinel,
                }
            ]
        ),
        encoding="utf-8",
    )

    metadata = gate.scan_metadata(report, "/scratch/scan-tree")

    assert metadata == [{"rule": "generic-api-key", "file": "scripts/tool.py", "line": 3}]
    assert sentinel not in json.dumps(metadata)


def test_evidence_holding_restricted_content_is_named_without_its_content(tree, tmp_path):
    root, _, sentinel = tree
    evidence = tmp_path / "evidence"
    (evidence / "walk").mkdir(parents=True)
    (evidence / "walk/step.log").write_text("all synthetic\n", "utf-8")
    assert gate.evidence_value_leaks(evidence, root) == []

    (evidence / "walk/copied.log").write_text(f"prefix {sentinel} suffix\n", "utf-8")
    leaks = gate.evidence_value_leaks(evidence, root)

    assert leaks == [("walk/copied.log", "guid")]
    assert sentinel not in repr(leaks)


def test_evidence_cannot_be_cleared_where_the_restricted_file_is_absent(tmp_path):
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence/log.txt").write_text("synthetic\n", "utf-8")

    with pytest.raises(gate.Uncertified):
        gate.evidence_value_leaks(tmp_path / "evidence", tmp_path / "no-repo")


def test_the_launcher_and_the_gate_use_the_boundary():
    linux = (ROOT / "scripts/gate_linux.sh").read_text(encoding="utf-8")
    gate_sh = (ROOT / "scripts/gate.sh").read_text(encoding="utf-8")
    image = (ROOT / "scripts/gate_image_check.sh").read_text(encoding="utf-8")

    assert "gate_support.py restricted-pathspecs" in linux
    assert "gate_support.py filter-archive" in linux
    assert "gate_support.py publish-cleared" in linux
    assert "gate_support.py tree-values" in linux and "gate_support.py tree-check" in linux
    assert "--manifest" in gate_sh
    assert "--others" not in gate_sh
    assert "gate_support.py stage" in gate_sh
    assert "gate_support.py scan-metadata" in gate_sh
    assert "--report-path" in gate_sh and "secret-scan.json" not in gate_sh
    assert "tar --exclude" not in gate_sh
    assert "gate_support.py restricted-names" in image


def test_the_image_context_excludes_everything_it_does_not_name():
    rules = [
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]

    assert rules[0] == "**"
    assert not [rule for rule in rules if rule.startswith("!source-of-truth")]
    assert not [rule for rule in rules if rule in ("!**", "!*", "!.")]


def test_a_shared_heading_passes_and_a_row_copied_with_its_value_does_not(tree, tmp_path):
    root, _, sentinel = tree
    shared = "| Field | Value |"
    row = f"| Subscription | {sentinel} |"
    (root / RESTRICTED).write_text(f"## Network\n{shared}\n{row}\n", "utf-8")
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "table.log").write_text(f"## Network\n{shared}\n", "utf-8")
    (evidence / "copied.log").write_text(f"{row}\n", "utf-8")

    assert gate.evidence_value_leaks(evidence, root) == [("copied.log", "guid")]


@pytest.fixture
def reads(monkeypatch):
    seen: list[Path] = []
    original = Path.read_bytes

    def recording(self: Path) -> bytes:
        seen.append(self.resolve())
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", recording)
    return seen


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        "app/.env.local",
        "deploy/server.key",
        "deploy/server.pem",
        "deploy/bundle.pfx",
        "deploy/bundle.p12",
        "home/.npmrc",
        "home/.netrc",
        "home/.pypirc",
        "config/credentials.json",
        "config/secrets.yaml",
    ],
)
def test_a_credential_name_is_refused_before_any_read(name):
    assert gate.credential_name(name)


@pytest.mark.parametrize("name", ["scripts/tool.py", "docs/keys-and-tokens.md", "envelope.md"])
def test_ordinary_names_are_not_credential_names(name):
    assert not gate.credential_name(name)


def test_staging_refuses_a_credential_name_without_opening_it(tree, tmp_path, reads):
    root, files, _ = tree

    with pytest.raises(ValueError, match="credential file name: config/credentials.json"):
        gate.stage(root, [*files, "config/credentials.json"], tmp_path / "staged")
    assert not [path for path in reads if path.name == "credentials.json"]


def test_staging_refuses_a_link_that_leaves_the_checkout(tree, tmp_path, reads):
    root, files, _ = tree
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "notes.txt").write_text("outside the checkout\n", "utf-8")
    (root / "scripts/notes.txt").symlink_to(outside / "notes.txt")

    with pytest.raises(ValueError, match="outside the checkout: scripts/notes.txt"):
        gate.stage(root, [*files, "scripts/notes.txt"], tmp_path / "staged")
    assert (outside / "notes.txt").resolve() not in reads


def test_the_evidence_check_reads_only_the_inventory_and_the_evidence(tree, tmp_path, reads):
    root, _, sentinel = tree
    (root / "notes").mkdir()
    (root / "notes/local.md").write_text("local only\n", "utf-8")
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "run.log").write_text("synthetic\n", "utf-8")
    (evidence / "store-mac.key").write_text("synthetic placeholder\n", "utf-8")

    gate.evidence_value_leaks(evidence, root)

    allowed = {(root / RESTRICTED).resolve(), (evidence / "run.log").resolve()}
    assert set(reads) <= allowed
    assert (evidence / "store-mac.key").resolve() not in reads
