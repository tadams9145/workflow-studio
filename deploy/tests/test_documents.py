"""Check platform assumptions, documented inputs and cost coverage."""

from __future__ import annotations

import json
import re

import pytest

from deploy.tests.paper_lane_support import (
    PIPELINES,
    PLATFORM,
    ROOT,
    environment_values,
    read,
    tree,
)

README = PLATFORM / "README.md"
POINTS = PLATFORM / "POINTS-TO-CHECK.md"
COST = PLATFORM / "COST-INVENTORY.md"
HOSTED = PLATFORM / "HOSTED-PREREQUISITES.md"
# Keep the required checks independent of the implementation ledger.
REQUIRED_POINTS = (
    "Inbound limits on an internal container environment",
    "One environment calling another",
    "Outbound through the hub, in production",
    "A new revision before the old one stops",
    "The key ring as a mounted file",
    "Access to one secret",
    "Telemetry without a key",
    "Reading anchors back",
    "An alert on a log query",
    "A database lease",
    "Database sign-in without a password",
    "Database roles after a restore",
    "Jobs",
    "Image signatures",
    "Who pushed an image",
    "The gateway's tier",
    "A public address on a network-joined environment",
    "A database and a key vault open to public networks",
    "Outbound limits without a firewall",
    "A subnet in another group",
    "Names for private endpoints",
    "Rules on the private-endpoint subnet",
    "The agents' outbound address",
    "Copying an image between registries",
    "The gate's toolchain on the customer's agents",
    "The platform-managed group",
    "What policy adds",
    "An application role for a managed identity",
    "The pipeline's own identity",
    "The agent pool's reach",
    "The model gateway's sign-in",
)


def text_of(path) -> str:
    assert path.is_file(), f"missing {path.name}"
    return read(path)


def test_the_plan_lists_the_points_this_test_expects():
    points = REQUIRED_POINTS
    assert len(points) == 31
    assert "A database lease" in points and "Copying an image between registries" in points


@pytest.mark.parametrize("point", REQUIRED_POINTS)
def test_every_point_the_plan_names_is_in_the_ledger_with_an_honest_status(point: str):
    text = text_of(POINTS)
    rows = [line for line in text.splitlines() if line.startswith("|") and point in line]
    assert rows, f"the ledger does not account for: {point}"
    row = rows[0]
    assert re.search(r"\b(Not checked|Finding)\b", row), f"{point}: no status"
    assert "Checked and holds" not in row and "Verified" not in row, (
        f"{point}: nothing was checked against a live service"
    )


def test_the_ledger_separates_template_compilation_from_hosted_checks():
    text = text_of(POINTS)
    assert "## Additional platform checks" in text
    lowered = text.lower()
    assert "check_templates.py" in lowered and "requires target evidence" in lowered
    for added in (
        "peerTrafficConfiguration",
        "terminationGracePeriodSeconds",
        "scheduledQueryRules",
        "pgaadauth_create_principal_with_oid",
        "cosign copy",
        "trivy",
    ):
        assert added in text, added


def test_the_ledger_reports_the_two_findings_that_change_a_shape():
    text = text_of(POINTS)
    assert "Access to one secret" in text and "after pass 2" in text, (
        "the key ring does not exist when pass 2 grants access to it"
    )
    assert "sourceSecretVault" not in text, "the second vault was a workaround and is gone"
    assert "named secret" in text.lower()
    assert "Key Vault references" in text or "key vault reference" in text.lower()
    assert "phase" in text, "the key ring forces two phases in pass 3"


# ---- Placeholders ---------------------------------------------------------------------------------------


def placeholders_in_code() -> set[str]:
    found: set[str] = set()
    for root in (PLATFORM, PIPELINES):
        for path in tree(root, ".bicep", ".json", ".yml", ".py", ".sql", ".xml"):
            if path.parent.name == "parameters":
                continue
            # A usage example in a script's header comment is not a placeholder to fill.
            code = "\n".join(
                line
                for line in read(path).splitlines()
                if not (path.suffix == ".sql" and line.lstrip().startswith("--"))
            )
            found |= set(re.findall(r"<<[A-Za-z0-9-]+>>", code))
    return found


def test_no_unresolved_command_or_setting_placeholder_in_deployment_code():
    assert not placeholders_in_code()


def test_the_readme_says_which_names_are_todays_and_where_the_rename_is_one_edit():
    readme = text_of(README)
    for needed in (
        "setting-names.json",
        "telemetry-names.json",
        "STUDIO_STORE_MAC_KEY_FILE",
        "STUDIO_SIGN_IN_MODE",
        "current names",
    ):
        assert needed in readme, needed


# ---- The cost inventory ------------------------------------------------------------------------------------


def section(text: str, heading: str) -> str:
    return text.split(f"## {heading}", 1)[1].split("\n## ", 1)[0]


@pytest.mark.parametrize("environment", ("development", "test", "production"))
def test_the_cost_inventory_agrees_with_the_parameter_file(environment: str):
    data = json.loads(read(PLATFORM / "parameters" / f"{environment}.json"))
    body = section(text_of(COST), environment.capitalize())
    foundation, app = data["foundation"], data["applications"]
    assert foundation["postgresSkuName"] in body
    assert f"{foundation['postgresStorageSizeGb']} GB" in body
    assert foundation["registrySku"] in body
    assert foundation["postgresSkuTier"] in body
    assert app["studioCpu"] in body and app["studioMemory"] in body
    assert (
        f"{app['brokerMinReplicas']} to {app['brokerMaxReplicas']}" in body
        or app["brokerMinReplicas"] == app["brokerMaxReplicas"] == 1
    )
    expected_environments = 2 if data["shared"]["separateBrokerEnvironment"] else 1
    assert f"Container environments | {expected_environments}" in body


def test_the_cost_inventory_prices_nothing_and_says_why():
    text = text_of(COST)
    assert not re.search(r"[$€£]\s?\d|\bUSD\b|per month\s*[:=]\s*\d", text), "no price is claimed"
    lowered = text.lower()
    assert "not priced" in lowered and "no price list" in lowered
    assert "17" in text and "alert rules" in lowered
    assert "monthly estimate" in lowered and "cost owner" in lowered


# ---- Hosted prerequisites ------------------------------------------------------------------------------------


def test_hosted_prerequisites_name_the_checks_that_wait_and_the_people_and_tools_they_wait_on():
    text = text_of(HOSTED)
    for heading in (
        "## Target verification",
        "## People and the customer's side",
        "## Tools and the agents",
        "## Checks that only a hosted environment can take",
        "## Application dependencies",
        "## Release controls",
        "## A first hosted run, in order",
    ):
        assert heading in text, heading
    for check in ("PC-02", "PC-15", "PC-16", "PC-19", "PC-24"):
        assert check in text, check
    for needed in (
        "Bicep",
        "what-if",
        "service connection",
        "variable group",
        "package feed",
        "cosign",
        "trivy",
        "public half",
    ):
        assert needed.lower() in text.lower(), needed


def test_hosted_prerequisites_hand_the_lead_every_line_in_a_file_another_lane_owns():
    text = text_of(HOSTED)
    for needed in (
        "azure-pipelines.yml",
        "pipelines/release-stages.yml",
        "scripts/gate_baseline.json",
        "docs/TESTING.md",
        "releaseStages",
    ):
        assert needed in text, needed
    assert "deploy/tests" in text and "bare" in text.lower(), (
        "the gate's bare pytest collects these tests, so the count moves"
    )


def test_none_of_the_documents_holds_an_identifier():
    for path in (README, POINTS, COST, HOSTED):
        assert environment_values(read(path)) == [], path.name


# ---- The mock source: what development and test wait on, said once and held ----------------------------------------------


def mock_section() -> str:
    text = read(HOSTED)
    assert "## The mock source: what development and test wait on" in text
    return text.split("## The mock source: what development and test wait on", 1)[1].split(
        "\n## ", 1
    )[0]


def test_the_hosted_prerequisites_state_the_mock_images_contract_as_9a_gave_it():
    section = mock_section()
    for needed in (
        "`mockSource`",
        "workflow-studio-mock-source",
        "0.0.0.0:8080",
        "GET /healthz",
        "/v1/",
        "X-Source-Data: synthetic",
    ):
        assert needed in section, needed


def test_the_hosted_prerequisites_list_every_input_the_development_and_test_stages_need_before_the_switch():
    section = mock_section()
    for needed in (
        "`shared.deployMockSource: true`",
        "`applications.sources`",
        "the release record",
        "the second pass",
        "`mockSourcePrincipalId`",
        "internal address",
        "check-sources",
        "never copied to production",
        "signed",
    ):
        assert needed in section, needed


def test_hosted_development_requires_a_separate_mock_source():
    section = mock_section()
    for needed in ("production target", "local fixture", "mock source", "one digest", "owner"):
        assert needed in section, needed
    assert "It cannot claim a pricing journey" in section, (
        "and says what development can and cannot claim meanwhile"
    )


def test_the_pipeline_readme_says_development_and_test_have_no_source_and_why():
    readme = read(ROOT / "pipelines" / "README.md")
    assert "Development and test have no source" in readme
    for needed in ("production target", "fixture", "check-sources", "readiness calls no source"):
        assert needed in readme, needed


# ---- Production's live source stops at start until a credential provider exists ------------------------------------------


def test_the_production_file_says_its_live_source_stops_the_broker_until_a_credential_provider_exists():
    comment = json.loads(read(PLATFORM / "parameters" / "production.json"))["comment"]
    for needed in ("CREDENTIAL PROVIDER", "stops at start", "not a workaround", "synthetic"):
        assert needed in comment, needed
    assert "live" in comment and "check-sources" in comment


def test_the_notes_say_the_stop_is_correct_and_that_relabelling_the_source_synthetic_is_not_a_workaround():
    for path in (HOSTED, ROOT / "pipelines" / "README.md"):
        text = read(path)
        assert "credential provider" in text, path.name
        assert "not a workaround" in text, path.name
        assert "relabel" in text, path.name
    section = read(HOSTED).split("## Production's live source", 1)[1].split("\n## ", 1)[0]
    for needed in (
        "production.json",
        "the pipeline refuses",
        "no endpoint is called",
        "development and test only",
    ):
        assert needed in section, needed


def test_the_ledger_names_the_production_source_as_waiting_on_a_credential_provider_and_the_owner():
    text = read(PLATFORM / "POINTS-TO-CHECK.md")
    row = next(
        line for line in text.splitlines() if line.startswith("| Production's live source |")
    )
    for needed in ("credential provider", "owner", "SE-05"):
        assert needed in row, needed


def test_the_mock_section_names_9as_recipe_the_switches_that_stay_off_and_what_stays_with_others():
    section = mock_section()
    for needed in (
        "`Dockerfile.mock-source`",
        "target `mock-source`",
        "mock_source_wheels=",
        "MOCK_SOURCE_OFFLINE=1",
        "The slot is **disabled**",
        "`buildMockSource` is `false`",
        "`shared.deployMockSource` is `false`",
        "scripts/check_mock_source_image.py --image-id <id>",
        "exact qualified digest",
        "omits",
        "`eligible-images`",
        "different artifact from Studio's",
        "development's registry only",
    ):
        assert needed in section, needed


def test_mock_checker_and_production_exclusion_are_documented():
    section = mock_section()
    assert (ROOT / "scripts/check_mock_source_image.py").is_file()
    assert "omits the mock from image checks, promotion and deployment" in section
