"""One parameter file per environment, holding sizes and switches only (07-INFRASTRUCTURE.md
section 7, rule 1), and check PC-15 read across every template (05-PLAN.md section 6).

PC-15 says "every template compiles" and "a test reads them". Bicep is not installed on the
build machine and no Azure command may be run from a paper lane, so this reads the source text.
The compiled-template version of this check is a hosted prerequisite
(deploy/platform/HOSTED-PREREQUISITES.md).
"""

from __future__ import annotations

import json
import re

import pytest

from deploy.tests.paper_lane_support import (
    PIPELINES,
    PLATFORM,
    PLATFORM_TEAM_TYPES,
    PRODUCTION_ONLY_FILES,
    declared,
    environment_values,
    module_files,
    read,
    resources,
    strip_comments,
    tree,
)

PARAMETERS = PLATFORM / "parameters"
ENVIRONMENTS = ("development", "test", "production")
SECTIONS = ("shared", "foundation", "access", "applications")
TEMPLATES = {
    "foundation": PLATFORM / "foundation.bicep",
    "access": PLATFORM / "access.bicep",
    "applications": PLATFORM / "applications.bicep",
}

# Sizes and switches. Anything that identifies an environment (a name, an address, an id, a
# subnet, an address range, a person) is passed in at deployment and is not on this list.
SWITCHES_AND_SIZES = {
    "sandboxShape",
    "separateBrokerEnvironment",
    "deployMockSource",
    "createPipelineIdentity",
    "registrySku",
    "postgresSkuTier",
    "postgresSkuName",
    "postgresStorageSizeGb",
    "auditRetentionInDays",
    "grantPipelineResourceGroupRole",
    "profile",
    "studioCpu",
    "studioMemory",
    "brokerCpu",
    "brokerMemory",
    "brokerMinReplicas",
    "brokerMaxReplicas",
    "modelAdapter",
    "certification",
    "allowUncertified",
    "telemetry",
    "sources",
}


def load(environment: str) -> dict:
    path = PARAMETERS / f"{environment}.json"
    assert path.is_file(), f"missing parameter file for {environment}"
    return json.loads(read(path))


def declared_params(template) -> set[str]:
    return set(re.findall(r"^param (\w+) ", read(template), re.MULTILINE))


def test_there_is_one_parameter_file_for_each_environment_and_no_other():
    files = sorted(p.name for p in PARAMETERS.glob("*") if p.is_file())
    assert files == [f"{name}.json" for name in sorted(ENVIRONMENTS)]


@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_each_file_has_the_sections_and_names_its_environment(environment: str):
    data = load(environment)
    assert set(data) == {"environment", *SECTIONS, "comment"}
    assert data["environment"] == environment


@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_each_file_holds_sizes_and_switches_only_and_each_is_a_parameter_of_its_template(
    environment: str,
):
    data = load(environment)
    union = set()
    for section in SECTIONS:
        for key in data[section]:
            assert key in SWITCHES_AND_SIZES, (
                f"{environment}.{section}.{key} is not a size or a switch"
            )
    for section in ("foundation", "access", "applications"):
        for key in data[section]:
            assert key in declared_params(TEMPLATES[section]), (
                f"{environment}.{section}.{key} is not declared by {section}"
            )
        union |= set(data[section])
    for key in data["shared"]:
        users = [name for name, path in TEMPLATES.items() if key in declared_params(path)]
        assert users, f"shared.{key} is declared by no template"
    assert environment_values(read(PARAMETERS / f"{environment}.json")) == [], (
        "no identifier in any parameter file"
    )


@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_every_required_switch_of_each_template_is_answered_by_the_file_or_by_the_deployment(
    environment: str,
):
    """A template parameter with no default must be answered by this file or be an identifier
    that the pipeline passes in. A switch left unanswered would stop the deployment."""
    data = load(environment)
    identifiers = {
        "location",
        "tags",
        "names",
        "identities",
        "images",
        "registryLoginServer",
        "keyVaultUri",
        "databaseHost",
        "databaseName",
        "databaseRoleNames",
        "workspaceId",
        "appInsightsConnectionString",
        "alertEmailAddresses",
        "allowedIpRanges",
        "entraApiAudience",
        "entraApiScope",
        "entraSpaClientId",
        "entraBrokerAudience",
        "anchorRuleName",
        "auditWorkspaceId",
        "auditIngestionEndpoint",
        "auditDcrId",
        "studioPrincipalId",
        "pipelinePrincipalId",
        "registryName",
        "keyVaultName",
        "appInsightsName",
        "workspaceName",
        "brokerPrincipalId",
        "migratePrincipalId",
        "rotateKeyPrincipalId",
        "environment",
        "phase",
    }
    for section, template in TEMPLATES.items():
        required = set(re.findall(r"^param (\w+) \w+$", read(template), re.MULTILINE))
        answered = set(data[section]) | set(data["shared"])
        missing = required - answered - identifiers
        assert not missing, (
            f"{environment}: {section} has switches nothing answers: {sorted(missing)}"
        )


# ---- What the plan fixes for each environment ---------------------------------------------------


def test_development_has_the_sandbox_shape_one_environment_and_the_scripted_model():
    data = load("development")
    assert data["foundation"]["sandboxShape"] is True
    assert data["shared"]["separateBrokerEnvironment"] is False
    assert data["foundation"]["createPipelineIdentity"] is True
    assert data["foundation"]["registrySku"] == "Basic"
    assert (
        data["foundation"]["postgresSkuTier"] == "Burstable"
        and data["foundation"]["postgresStorageSizeGb"] == 32
    )
    app = data["applications"]
    assert app["profile"] == "development" and app["modelAdapter"] == "scripted"
    assert (app["studioCpu"], app["studioMemory"]) == ("1", "2Gi")
    assert data["access"]["grantPipelineResourceGroupRole"] is True


@pytest.mark.parametrize("environment", ("test", "production"))
def test_test_and_production_have_two_container_environments_a_premium_registry_and_the_production_profile(
    environment: str,
):
    data = load(environment)
    assert data["shared"]["separateBrokerEnvironment"] is True
    assert data["foundation"]["registrySku"] == "Premium"
    assert (
        data["foundation"]["postgresSkuTier"] == "GeneralPurpose"
        and data["foundation"]["postgresStorageSizeGb"] == 64
    )
    assert data["foundation"]["createPipelineIdentity"] is False, (
        "the platform team makes it (ID-11)"
    )
    assert data["access"]["grantPipelineResourceGroupRole"] is False
    app = data["applications"]
    assert app["profile"] == "production"
    assert (app["studioCpu"], app["studioMemory"]) == ("1", "2Gi")
    assert (app["brokerMinReplicas"], app["brokerMaxReplicas"]) == (1, 2)
    assert app["allowUncertified"] is False
    assert data["foundation"].get("sandboxShape") is not True, (
        "only development, and only until its subnet exists (IN-02)"
    )


def test_the_mock_source_starts_switched_off_everywhere_until_lane_9a_merges():
    for environment in ENVIRONMENTS:
        assert load(environment)["shared"]["deployMockSource"] is False, environment


def test_production_declares_no_mock_source_no_synthetic_source_and_no_provisional_certification():
    data = load("production")
    app = data["applications"]
    assert data["shared"]["deployMockSource"] is False
    assert app["certification"] == "required", (
        "a provisional record counts only where the setting allows it, and not here"
    )
    assert app["modelAdapter"] != "scripted"
    assert app["sources"], "every source is declared"
    for source in app["sources"]:
        assert source["data"] == "live", source
        assert source["adapter"] == "http-contract", source
    assert app["telemetry"] == "azure-monitor"


def test_test_may_accept_a_provisional_record_and_has_the_production_profile_so_no_fixture():
    app = load("test")["applications"]
    assert app["certification"] == "provisional"
    assert app["modelAdapter"] == "none"
    assert all(source["adapter"] == "http-contract" for source in app["sources"])


def test_no_environment_declares_the_fixture_because_the_one_image_that_is_promoted_holds_no_corpus():
    """The production target leaves the synthetic generator, the corpus and the fixture source out
    (scripts/prepare_hosted_dependencies.py), and the same digest is deployed to development, so a
    fixture source there stops the broker at start. 06-SPECS.md section 7 says development uses the
    fixture until the mock image exists: that cannot hold with one digest, and is flagged to the lead."""
    for environment in ENVIRONMENTS:
        sources = load(environment)["applications"]["sources"]
        assert all(source["adapter"] != "fixture" for source in sources), environment


def test_a_synthetic_source_is_declared_only_where_the_mock_is_deployed_to_supply_it():
    """Development and test read the mock source and nothing else, from its own image. So a source
    is declared there exactly when the mock is switched on, and neither is on until that image exists."""
    for environment in ("development", "test"):
        data = load(environment)
        assert bool(data["applications"]["sources"]) == data["shared"]["deployMockSource"], (
            environment
        )


def inputs_the_environment_is_given(environment):
    """What the pipeline has for an environment, as far as a parameter file can tell: the release
    carries the mock's image when, and only when, the file switches the mock on, and production is
    given an address for its one live source."""
    data = load(environment)
    images = {"studio": "studio@sha256:" + "a" * 64}
    if data["shared"]["deployMockSource"]:
        images["mockSource"] = "workflow-studio-mock-source@sha256:" + "b" * 64
    identifiers = (
        {"sourceUrls": {"pricing": "https://pricing-source.invalid"}}
        if environment == "production"
        else {}
    )
    return data, identifiers, images


def test_every_environments_sources_can_be_supplied_from_the_inputs_it_is_given():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "pipeline_support_params", PIPELINES / "scripts" / "pipeline_support.py"
    )
    support = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(support)
    for environment in ENVIRONMENTS:
        data, identifiers, images = inputs_the_environment_is_given(environment)
        assert support.source_problems(data, environment, identifiers, images) == [], environment


def test_the_broker_profile_refuses_the_scripted_model_and_fixtures_so_neither_is_set_there():
    for environment in ("test", "production"):
        app = load(environment)["applications"]
        assert app["modelAdapter"] != "scripted", environment
        assert all(s["adapter"] != "fixture" for s in app["sources"]), environment


def test_telemetry_is_on_wherever_the_production_profile_is_on():
    for environment in ("test", "production"):
        assert load(environment)["applications"]["telemetry"] == "azure-monitor"


# ---- PC-15, read across every template -----------------------------------------------------------


def non_production_files() -> list:
    return [p for p in tree(PLATFORM, ".bicep") if p.name not in PRODUCTION_ONLY_FILES]


def test_pc15_no_network_resource_and_no_api_management_is_declared_for_development_or_test():
    files = non_production_files()
    assert len(files) >= 15
    for path in files:
        text = strip_comments(read(path))
        for type_name in PLATFORM_TEAM_TYPES:
            assert not declared(text, type_name), f"{path.name} declares {type_name}"


def test_pc15_no_public_network_access_is_ever_written_as_a_literal():
    for path in tree(PLATFORM, ".bicep"):
        text = strip_comments(read(path))
        for match in re.finditer(r"publicNetworkAccess:\s*(.+)", text):
            value = match.group(1).strip()
            assert "'Enabled' :" in value or value.startswith(
                ("allowPublicNetworkAccess", "'Disabled'")
            ), f"{path.name}: {value}"


def test_pc15_every_key_vault_has_purge_protection_and_role_based_access():
    vaults = []
    for path in tree(PLATFORM, ".bicep"):
        vaults += declared(strip_comments(read(path)), "Microsoft.KeyVault/vaults")
    assert vaults
    for vault in vaults:
        assert (
            "enablePurgeProtection: true" in vault.body
            and "enableRbacAuthorization: true" in vault.body
        )


def test_pc15_every_container_application_has_probes_and_only_studio_has_an_ingress_limit():
    apps = []
    for path in tree(PLATFORM, ".bicep"):
        apps += [
            (path.name, app)
            for app in declared(strip_comments(read(path)), "Microsoft.App/containerApps")
        ]
    assert {name for name, _ in apps} == {
        "studio-app.bicep",
        "broker-app.bicep",
        "mock-source.bicep",
    }
    for name, app in apps:
        assert "probes: [" in app.body and "type: 'Liveness'" in app.body, name
        if name == "studio-app.bicep":
            assert "ipSecurityRestrictions: ingressRestrictions" in app.body
        else:
            assert "external: false" in app.body, f"{name} takes no call from outside"


def test_pc15_the_minimum_tls_setting_is_set_wherever_the_service_has_one():
    assert "ssl_min_protocol_version" in read(PLATFORM / "modules" / "postgres.bicep")
    assert "TLSv1.2" in read(PLATFORM / "modules" / "postgres.bicep")
    assert "Tls10': 'False'" in read(PLATFORM / "modules" / "api-management.bicep")
    assert "allowInsecure: false" in read(PLATFORM / "modules" / "studio-app.bicep")


def test_pc15_no_template_or_parameter_file_holds_an_identifier():
    for path in sorted(PLATFORM.rglob("*")):
        if (
            path.is_file()
            and "tests" not in path.parts
            and path.suffix in {".bicep", ".json", ".sql", ".xml"}
        ):
            assert environment_values(read(path)) == [], path.name


def test_pc15_every_declaration_closes_and_every_module_is_present():
    for path in tree(PLATFORM, ".bicep"):
        text = strip_comments(read(path))
        resources(text)
        for name in module_files(text):
            assert (path.parent / name).is_file(), f"{path.name} -> {name}"


def test_the_sandbox_templates_of_lane_6a_are_untouched_and_still_a_separate_entry_point():
    """Rule 6 of section 7: the sandbox template stays a separate, smaller entry point."""
    root = PLATFORM.parent
    for name in ("main.bicep", "foundation.bicep", "registry-pull-role.bicep"):
        assert (root / name).is_file(), name
    assert not (PLATFORM / "main.bicep").exists()
