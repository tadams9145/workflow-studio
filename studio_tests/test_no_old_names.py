"""PC-06: no old name is left in product code, package data, interface text or formats
(06-SPECS section 12, AR-19). Files are read from disk; a test may not start git."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# What ships or what a person or a program reads from the product: the packages, the Finance
# desk, the interface, the guides it serves, the example bundles, the images and the templates.
SCANNED = (
    "packages",
    "apps",
    "studio-ui/src",
    "studio-ui/index.html",
    "studio-ui/package.json",
    "docs/guides",
    "examples",
    "deploy/main.bicep",
    "deploy/foundation.bicep",
    "deploy/registry-pull-role.bicep",
    "deploy/platform",
    "pipelines",
    "Dockerfile",
    "Dockerfile.mock-source",
    "pyproject.toml",
)
SKIPPED_PARTS = {"node_modules", "__pycache__", ".venv", "build"}
TEXT_SUFFIXES = {
    "",
    ".py",
    ".pyi",
    ".txt",
    ".md",
    ".json",
    ".toml",
    ".ts",
    ".tsx",
    ".mts",
    ".js",
    ".mjs",
    ".cjs",
    ".css",
    ".html",
    ".sql",
    ".bicep",
    ".yml",
    ".yaml",
    ".sh",
}

OLD_NAMES = re.compile(
    r"""
      \bEVA\b
    | \bEVA_[A-Z]
    | \beva\b(?![-._])
    | eva_workflow | eva-workflow | studio_lab | @eva/ | eva_force | x-eva-
    | eva-force(?!-acr-corpus-20261129-v1)
    | \beva\.[a-z]
    | (?<![\w-])eva-(?!finance-desk\b|force-acr-corpus-20261129-v1)
    """,
    re.VERBOSE,
)


def scanned_files() -> list[Path]:
    files = []
    for name in SCANNED:
        path = ROOT / name
        assert path.exists(), name
        candidates = [path] if path.is_file() else sorted(path.rglob("*"))
        for candidate in candidates:
            relative = candidate.relative_to(ROOT)
            if (
                candidate.is_file()
                and not candidate.is_symlink()
                and not SKIPPED_PARTS & set(relative.parts)
                and candidate.suffix in TEXT_SUFFIXES
            ):
                files.append(candidate)
    return files


def old_names(text: str) -> list[str]:
    return [match.group(0) for match in OLD_NAMES.finditer(text)]


def test_no_old_name_is_left_in_the_product():
    files = scanned_files()
    assert len(files) > 500
    found = [
        f"{path.relative_to(ROOT)}:{number}: {', '.join(names)}"
        for path in files
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if (names := old_names(line))
    ]
    assert found == []


def test_the_scan_finds_each_old_name_and_spares_only_what_is_not_renamed():
    for old in (
        "EVA Studio",
        "EVA_STORE_MAC_KEY",
        "import eva_workflow_sdk",
        "eva-workflow-dev",
        "from studio_lab import api",
        "@eva/workflow-client",
        "eva.workflow.bundle",
        "eva.logic/1",
        "eva.eval/1",
        "eva.store.row.v1",
        "eva.run-events",
        "eva.status",
        "x-eva-schema-audit",
        "x-eva-right",
        "prefix='eva-hosted-'",
        "eva-force-backend-fixture",
    ):
        assert old_names(old), old
    # Not renamed (06-SPECS section 12): the corpus seed and the Finance desk's own names.
    for kept in (
        "eva-force-acr-corpus-20261129-v1",
        "eva-finance-desk==0.3.1",
        "from finance_desk import app",
        "finance-acr-demo-v1",
        "evaluation, evaluator, Geneva",
    ):
        assert old_names(kept) == [], kept
