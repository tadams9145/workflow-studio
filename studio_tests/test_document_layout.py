"""Protect the VM checkout's entry points and packaged documentation."""

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = {"ARCHITECTURE", "AZURE-SETUP", "CONFIGURATION", "SECURITY", "TESTING", "DEMO"}


def test_root_contains_only_entry_point_licenses_and_build_contracts() -> None:
    assert {p.name for p in ROOT.glob("*.md")} == {
        "README.md",
        "AGENTS.md",
        "CONTRIBUTING.md",
        "THIRD_PARTY.md",
        "DESIGN.md",
        "UX-CONTRACT.md",
    }


def test_primary_pages_are_reachable_from_the_shared_entry_points() -> None:
    assert {p.stem for p in (ROOT / "docs").glob("*.md")} == PAGES
    for name in ("README.md", "AGENTS.md"):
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
    for command in ("git rev-parse HEAD", "make setup", "make build", "make test-integration"):
        assert command in text
    assert "integration/azure-vm" in text and "vm-start" not in text
    make = (ROOT / "Makefile").read_text()
    for command in (
        "uv sync --locked",
        "npm ci",
        "npm run build",
        "scripts/build_api_docs.py",
        "scripts/build_guides.py",
    ):
        assert command in make


def test_claude_imports_the_shared_instructions_and_entry_points_reach_contributing():
    claude = ROOT / ".claude/CLAUDE.md"
    imports = re.findall(r"^@(\S+)$", claude.read_text(), re.MULTILINE)
    assert [(claude.parent / i).resolve() for i in imports] == [ROOT / "AGENTS.md"]
    for name in ("README.md", "AGENTS.md"):
        assert "(CONTRIBUTING.md)" in (ROOT / name).read_text()


def test_local_commands_are_discoverable_and_documented():
    make = (ROOT / "Makefile").read_text()
    targets = set(re.findall(r"^([a-z-]+):.*?## ", make, re.MULTILINE))
    phony = set(re.search(r"^\.PHONY: (.+)$", make, re.MULTILINE)[1].split())
    assert targets == phony
    guide = (ROOT / "CONTRIBUTING.md").read_text()
    assert all(f"`make {target}`" in guide for target in targets)
    for path in (
        "README.md",
        "AGENTS.md",
        "CONTRIBUTING.md",
        "docs/TESTING.md",
        "docs/DEMO.md",
        "docs/CONFIGURATION.md",
        "docs/type-kit/README.md",
        "docs/type-kit/invoice-discrepancy.md",
    ):
        calls = re.findall(r"(?:^|`)make ([a-z-]+)\b", (ROOT / path).read_text(), re.MULTILINE)
        assert not set(calls) - targets, path


def test_setup_versions_match_the_workspace_and_bootstrap():
    readme = (ROOT / "README.md").read_text()
    make = (ROOT / "Makefile").read_text()
    bootstrap = (ROOT / "scripts/vm/verify.sh").read_text()
    python = (ROOT / ".python-version").read_text().strip()
    assert f"CPython {python}" in readme and python in bootstrap
    assert ".python-version" in make
    for name in ("sdk", "server", "synthetic"):
        project = tomllib.loads(
            (ROOT / f"packages/workflow-studio-{name}/pyproject.toml").read_text()
        )
        assert project["project"]["name"] == f"workflow-studio-{name}"
        backend = project["build-system"]
        uv = next(s.split("==")[1] for s in backend["requires"] if s.startswith("uv_build=="))
        assert f"uv {uv}" in readme and uv in bootstrap and uv in make
    node = re.search(r"Node.js (\d+)", readme)[1]
    assert f"Use Node {node}" in make and f'" = {node}' in bootstrap
    client = json.loads((ROOT / "packages/workflow-studio-client/package.json").read_text())
    assert client["name"] in (ROOT / "CONTRIBUTING.md").read_text()
    assert {"build", "typecheck"} <= json.loads((ROOT / "studio-ui/package.json").read_text())[
        "scripts"
    ].keys()


def test_architecture_covers_five_views_with_closed_diagram_blocks():
    guide = (ROOT / "docs/ARCHITECTURE.md").read_text()
    views = re.split(r"^## ", guide, flags=re.MULTILINE)[1:]
    assert len(views) == 5
    for view in views:
        assert re.search(
            r"^```mermaid\n(?:flowchart|stateDiagram-v2|sequenceDiagram).+?^```$",
            view,
            re.MULTILINE | re.DOTALL,
        )


def test_vm_acceptance_uses_the_same_selection_as_make():
    script = "bash scripts/vm/integration.sh"
    for path in ("Makefile", "scripts/vm/verify.sh"):
        assert script in (ROOT / path).read_text()
    runner = (ROOT / "scripts/vm/integration.sh").read_text()
    guide = (ROOT / "docs/TESTING.md").read_text()
    count = re.search(r"len\(cases\) != (\d+)", runner)[1]
    assert f"{count} passing tests with zero skips" in guide
    assert "scripts/pricing_v2_cases.py" in runner


def test_type_kit_works_without_activating_a_shell_environment():
    guide = (ROOT / "docs/type-kit/README.md").read_text()
    invoice = (ROOT / "docs/type-kit/invoice-discrepancy.md").read_text()
    for page in (guide, invoice):
        assert not re.search(r"(?:^|`)python ", page, re.MULTILINE)
        assert ".venv/bin/python -m workflow_studio_server.pack_conformance" in page
    assert guide.index("make build") < guide.index("scripts/build_sdk.py")
    assert ".venv/bin/python -m studio_tests.test_invoice_journey" in invoice


def test_disposable_servers_pin_the_scripted_adapter():
    launch = (ROOT / "Makefile").read_text().split("dev demo:", 1)[1].split("check:", 1)[0]
    assert "export BROKER_MODEL_ADAPTER=scripted" in launch
    assert "unset STUDIO_STORE_MAC_KEY STUDIO_STORE_MAC_KEY_FILE" in launch
    assert "STUDIO_DATABASE_URL" in launch
