"""Protect the VM checkout's entry points and packaged documentation."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = {"ARCHITECTURE", "AZURE-SETUP", "CONFIGURATION", "SECURITY", "TESTING", "DEMO"}


def test_root_contains_only_entry_point_licenses_and_build_contracts() -> None:
    assert {p.name for p in ROOT.glob("*.md")} == {
        "README.md",
        "THIRD_PARTY.md",
        "DESIGN.md",
        "UX-CONTRACT.md",
    }


def test_primary_pages_are_reachable_from_both_entry_points() -> None:
    assert {p.stem for p in (ROOT / "docs").glob("*.md")} == PAGES
    for name in ("README.md", ".claude/CLAUDE.md"):
        page = (ROOT / name).read_text()
        for topic in PAGES:
            assert f"docs/{topic}.md)" in page


def test_packaged_materials_remain_available() -> None:
    for name in (
        "DESIGN.md",
        "UX-CONTRACT.md",
        "docs/guides/README.md",
        "docs/guides/analyst-guide.md",
        "docs/guides/sdk-guide.md",
        "apps/finance-review-desk/rehearsal/README.md",
        "docs/type-kit/checklist.md",
    ):
        assert (ROOT / name).read_text().strip()


def test_checkout_excludes_historical_reports_and_raw_evidence() -> None:
    for name in ("docs/history", "docs/evidence", "docs/security/evidence", "source-of-truth"):
        assert not (ROOT / name).exists()
    assert not list((ROOT / "docs").rglob("*.log"))


def test_checkout_instructions_use_locked_sources_and_verify_revision() -> None:
    text = (ROOT / "README.md").read_text()
    for command in (
        "git rev-parse HEAD",
        "uv sync --locked",
        "npm ci",
        "npm run build",
        "scripts/build_api_docs.py",
        "scripts/build_guides.py",
    ):
        assert command in text
    assert "integration/azure-vm" in text and "vm-start" not in text
