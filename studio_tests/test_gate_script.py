"""The gate is one script, run on Linux, with a pipeline that calls it on every change."""

import hashlib
import os
import re
import secrets
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "scripts/gate.sh"
IMAGE_CHECK = ROOT / "scripts/gate_image_check.sh"
LINUX = ROOT / "scripts/gate_linux.sh"
TOOLCHAIN = ROOT / "scripts/gate_toolchain.Dockerfile"
PIPELINE = ROOT / "azure-pipelines.yml"
SHELL_FILES = (GATE, IMAGE_CHECK, LINUX)


def _arrays(text: str) -> dict[str, list[str]]:
    return {
        name: value.split()
        for name, value in re.findall(r"^BROWSER_([A-Z]+)=\(([^)]*)\)", text, re.M)
    }


def test_the_gate_names_each_of_the_18_browser_files_and_what_it_is():
    arrays = _arrays(GATE.read_text(encoding="utf-8"))
    on_disk = sorted(
        path.name.removesuffix(".browser.mjs")
        for path in (ROOT / "studio-ui/tests").glob("*.browser.mjs")
    )

    assert {name: len(files) for name, files in arrays.items()} == {
        "CHECKS": 14,
        "REHEARSALS": 2,
        "WALKTHROUGH": 1,
        "BREAKAGE": 1,
    }
    assert sorted(name for files in arrays.values() for name in files) == on_disk
    assert "access-keyboard" in arrays["CHECKS"]
    assert arrays["REHEARSALS"] == ["pricing-rehearsal", "type-rehearsal"]
    assert arrays["WALKTHROUGH"] == ["demo-walkthrough"]
    assert arrays["BREAKAGE"] == ["type-rehearsal-breakage"]


def test_gate_scripts_are_strict_executable_and_portable():
    for path in SHELL_FILES:
        text = path.read_text(encoding="utf-8")
        assert text.startswith("#!/usr/bin/env bash\n"), path.name
        assert "set -euo pipefail" in text, path.name
        assert os.access(path, os.X_OK), path.name
    for path in (*SHELL_FILES, TOOLCHAIN, PIPELINE):
        text = path.read_text(encoding="utf-8")
        for machine_specific in ("/Users/", "/Applications/", "/home/", "/opt/homebrew"):
            assert machine_specific not in text, (path.name, machine_specific)
        for download in ("playwright install", "npx playwright", "PLAYWRIGHT_BROWSERS_PATH"):
            assert download not in text, (path.name, download)
        for persistence in ("nohup", "disown", "setsid", "screen -", "tmux"):
            assert persistence not in text, (path.name, persistence)


def test_the_gate_builds_what_it_needs_before_it_tests():
    text = GATE.read_text(encoding="utf-8")
    run = text[text.index("# --- The run") :]
    order = [
        "uv sync --frozen --group dev",
        "scripts/security/check_local_dependencies.py",
        "npm ci --ignore-scripts --no-audit --no-fund",
        "--noEmitOnError --outDir",
        "scripts/build_api_docs.py",
        "scripts/build_guides.py --output studio-ui/dist/guides\n",
        "scripts/build_sdk.py",
        "need wheelhouse wheelhouse",
        "step pytest python_tests",
    ]
    positions = [run.index(needle) for needle in order]
    assert positions == sorted(positions)
    for generated in (
        "scripts/build_certified_types.py --check",
        "scripts/build_type_parity.py --check",
        "scripts/gate_support.py generated",
        "scripts/build_api_docs.py",
        "scripts/build_guides.py",
        "--output studio-ui/dist/guides --check",
    ):
        assert generated in text
    for driver in (
        "scripts/pricing_demo_rehearsal.py",
        "scripts/type_demo_rehearsal.py",
        "scripts/seed_demo_workspace.py",
        "scripts/demo_walkthrough.py",
        "scripts/type_rehearsal_breakage_check.py",
    ):
        assert driver in text
    assert "UV_PYTHON_DOWNLOADS=never" in text
    assert "LANGSMITH_TRACING=false" in text
    assert "gitleaks" in text


def test_the_gate_holds_one_signing_key_source_and_never_prints_it():
    text = GATE.read_text(encoding="utf-8")

    assert "unset STUDIO_STORE_MAC_KEY STUDIO_STORE_MAC_KEY_FILE" in text
    assert "STUDIO_STORE_MAC_KEY_FILE=" in text
    assert re.search(r"^\s*export STUDIO_STORE_MAC_KEY=", text, re.M) is None


def test_type_checking_covers_the_server_and_the_sdk():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    files = config["tool"]["mypy"]["files"]

    assert "packages/workflow-studio-server/src/workflow_studio_server" in files
    assert "packages/workflow-studio-sdk/src/workflow_studio_sdk" in files
    assert "packages/workflow-studio-synthetic/src/workflow_studio_synthetic" in files
    # The folders lane 7A removed (06-SPECS section 12) are no longer checked.
    assert not {"src", "qualification"} & set(files)


def test_the_audit_script_with_its_unavailable_tool_is_removed():
    assert not (ROOT / "scripts/frontend_audit.py").exists()
    assert not (ROOT / "studio_tests/test_frontend_audit.py").exists()


def test_the_pipeline_runs_the_gate_on_every_change_with_a_secret_scan_and_an_image_check():
    text = PIPELINE.read_text(encoding="utf-8")

    assert re.search(r"^trigger:\n  branches:\n    include:\n      - '\*'", text, re.M)
    assert re.search(r"^pr:\n  branches:\n    include:\n      - '\*'", text, re.M)
    assert "scripts/gate.sh" in text
    assert "scripts/gate_image_check.sh" in text
    assert "gitleaks" in text
    # Lane 6A's image is merged, so the image check runs after the gate on every change.
    assert re.search(r"^  imageCheck: true$", text, re.M)
    # No stored secret: no inline credential and no variable group of secrets. The one token
    # is the job's own, which the service issues for each run (IN-11), mapped to one step.
    job_token = "SYSTEM_ACCESSTOKEN: $(System.AccessToken)"
    assert text.count(job_token) == 1
    rest = text.replace(job_token, "")
    for forbidden in ("password", "secret:", "token:", "variables:\n  - group"):
        assert forbidden not in rest.lower(), forbidden


def test_the_image_check_covers_health_an_anonymous_refusal_and_data_files():
    text = IMAGE_CHECK.read_text(encoding="utf-8")

    assert "docker build" in text
    assert "127.0.0.1:" in text
    assert "/healthz" in text or "/health" in text
    assert "401" in text
    assert "docker rm -f" in text
    assert "trap" in text
    assert "restricted-names" in text
    assert "docker exec -i --user 0" in text
    assert "publish-cleared" in text


def test_the_secret_scan_keeps_every_rule_and_allows_only_named_shapes():
    config = tomllib.loads((ROOT / ".gitleaks.toml").read_text(encoding="utf-8"))

    assert config["extend"] == {"useDefault": True}
    assert "rules" not in config
    for allowance in config["allowlists"]:
        assert allowance["targetRules"] == ["generic-api-key"]
        assert set(allowance) <= {"description", "targetRules", "regexTarget", "regexes"}
        for pattern in allowance["regexes"]:
            assert pattern.startswith(("^", "(^|")) and pattern.endswith("$"), pattern


def test_the_seed_and_the_walk_through_share_one_key_from_the_gates_key_file():
    text = GATE.read_text(encoding="utf-8")
    run = text[text.index("# --- The run") :]

    for driver in ("scripts/seed_demo_workspace.py", "scripts/demo_walkthrough.py"):
        line = next(line for line in run.splitlines() if driver in line)
        assert line.lstrip().split()[2] == "with_key_value", line
    assert 'STUDIO_STORE_MAC_KEY=$(<"$KEY")' in text


def test_the_toolchain_renders_the_screens_in_a_sans_font():
    # Debian's slim image maps sans-serif and system-ui to a monospace face, which widens
    # every label and hides a title the header has squeezed to nothing.
    text = TOOLCHAIN.read_text(encoding="utf-8")

    for family in ("sans-serif", "system-ui"):
        assert f"<alias><family>{family}</family><prefer><family>Liberation Sans" in text
    assert "fc-match system-ui" in text


def test_the_pipeline_adds_the_breakage_check_when_a_screen_or_rehearsal_changed():
    linux = LINUX.read_text(encoding="utf-8")
    pipeline = PIPELINE.read_text(encoding="utf-8")

    assert "--breakage-since" in linux
    assert "gate_support.py needs-breakage" in linux
    assert "--breakage-since" in pipeline
    assert "fetchDepth: 0" in pipeline


def _allowed(match: str) -> bool:
    config = tomllib.loads((ROOT / ".gitleaks.toml").read_text(encoding="utf-8"))
    return any(
        re.search(pattern, match)
        for allowance in config["allowlists"]
        for pattern in allowance["regexes"]
    )


def test_every_secret_scan_allowance_names_the_field_it_excuses():
    config = tomllib.loads((ROOT / ".gitleaks.toml").read_text(encoding="utf-8"))

    for allowance in config["allowlists"]:
        # Judged on the whole match, field name included, never on a value alone.
        assert allowance["regexTarget"] == "match", allowance["description"]


def test_a_record_signing_key_in_ordinary_source_is_not_excused():
    key = secrets.token_hex(32)  # synthetic, disposable
    for match in (
        f'STUDIO_STORE_MAC_KEY = "{key}"',
        f"STUDIO_STORE_MAC_KEY={key}",
        f'mac_key: "{key}"',
        f'signing_key = "{key}"',
        f'"key": "{key}"',
        f'key="{key}"',
        f'api_key = "{secrets.token_urlsafe(30)}"',
        f"api_key: SHA256 {key}",
    ):
        assert not _allowed(match), match.replace(key, "[synthetic]")


def test_digests_and_synthetic_request_keys_in_their_own_fields_are_excused():
    digest = hashlib.sha256(b"synthetic").hexdigest()
    for match in (
        f'tokens.css": "{digest}"',
        f'api-reference.ts": "sha256:{digest}"',
        f'key_sha256": "{digest}"',
        f"SHA-256: `{digest}`",
        f"FastAPI absent. SHA-256: `{digest}`",
        f"FastAPI. Archive SHA-256: `{digest}",
        'idempotency_key="pilot-decision-001"',
        "idempotency_key': 'pilot-decision-001'",
        'Idempotency-Key": "fixture-dsr-001"',
        'error.requestKey === "retained-key-01"',
        'error.value.request_key == "pilot-decision-001"',
        'key="durable-key-001"',
        f"idempotency_key': '{secrets.token_hex(16)}'",
    ):
        assert _allowed(match), match


def test_the_guides_are_built_before_the_sdk_packs_the_interface_and_are_checked_again():
    text = GATE.read_text(encoding="utf-8")
    build = re.search(
        r"^need guides (limited \d+) .*build_guides\.py --output studio-ui/dist/guides$", text, re.M
    )
    check = re.search(
        r"^step guides-check (limited \d+) .*build_guides\.py.*--check \|\| true", text, re.M | re.S
    )
    # The same finite limit as the API reference, which they sit beside.
    reference = re.search(r"^need api-docs (limited \d+) ", text, re.M)
    assert build and check and reference
    assert build.group(1) == check.group(1) == reference.group(1)
    assert text.index("need guides") < text.index("need sdk")
    assert text.index("step api-docs-check") < text.index("step guides-check")
