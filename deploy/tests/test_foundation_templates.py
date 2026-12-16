"""Pass 1 of 07-INFRASTRUCTURE.md section 6, as text: the foundation template and its modules.

A source scan, not a compiled-template check. Bicep is not installed on the build machine and
no Azure command may be run from a paper lane, so these tests read the files. Compiling every
template is a hosted prerequisite (deploy/platform/HOSTED-PREREQUISITES.md).
"""

from __future__ import annotations

import re

import pytest

from deploy.tests.paper_lane_support import (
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

FOUNDATION = PLATFORM / "foundation.bicep"
MODULES = PLATFORM / "modules"

FOUNDATION_MODULES = (
    "monitoring.bicep",
    "registry.bicep",
    "key-vault.bicep",
    "postgres.bicep",
    "identities.bicep",
    "container-environment.bicep",
    "private-endpoint.bicep",
)


def module(name: str) -> str:
    path = MODULES / name
    assert path.is_file(), f"missing module {name}"
    return strip_comments(read(path))


def foundation() -> str:
    assert FOUNDATION.is_file(), "missing foundation.bicep"
    return strip_comments(read(FOUNDATION))


def the_only(text: str, type_name: str):
    found = declared(text, type_name)
    assert len(found) == 1, f"expected one {type_name}, found {found}"
    return found[0]


def foundation_files() -> list:
    names = set(module_files(foundation()))
    return [FOUNDATION] + [PLATFORM / name for name in sorted(names)]


def test_foundation_pulls_in_exactly_the_modules_section_3_lists():
    pulled = {name.removeprefix("modules/") for name in module_files(foundation())}
    assert set(FOUNDATION_MODULES) == pulled


def test_foundation_is_resource_group_scope_and_creates_nothing_that_grants_access():
    assert re.search(r"^targetScope\s*=\s*'resourceGroup'", foundation(), re.MULTILINE)
    for path in foundation_files():
        text = strip_comments(read(path))
        assert not declared(text, "Microsoft.Authorization/roleAssignments"), path.name
        assert "roleDefinitions" not in text, path.name
        assert "administrators@" not in text, (
            f"{path.name}: the database's Entra administrator is pass 2"
        )


def test_foundation_declares_no_network_the_platform_team_owns():
    for path in foundation_files():
        text = strip_comments(read(path))
        for type_name in PLATFORM_TEAM_TYPES:
            assert not declared(text, type_name), f"{path.name} declares {type_name} (IN-10)"


def test_foundation_never_uses_a_production_only_module():
    for name in PRODUCTION_ONLY_FILES:
        assert name not in foundation()


def test_no_module_file_is_empty_or_outside_the_list():
    on_disk = {path.name for path in MODULES.glob("*.bicep")}
    assert set(FOUNDATION_MODULES) <= on_disk


def test_key_vault_has_role_based_access_soft_delete_and_purge_protection():
    vault = the_only(module("key-vault.bicep"), "Microsoft.KeyVault/vaults")
    assert "enableRbacAuthorization: true" in vault.body
    assert "enableSoftDelete: true" in vault.body
    assert "enablePurgeProtection: true" in vault.body
    assert "tenantId: tenant().tenantId" in vault.body
    assert "publicNetworkAccess: allowPublicNetworkAccess ? 'Enabled' : 'Disabled'" in vault.body
    assert "defaultAction: allowPublicNetworkAccess ? 'Allow' : 'Deny'" in vault.body
    assert "'Enabled'" not in vault.body.replace("allowPublicNetworkAccess ? 'Enabled'", "")


def test_registry_has_no_admin_user_no_anonymous_pull_and_a_switchable_public_endpoint():
    registry = the_only(module("registry.bicep"), "Microsoft.ContainerRegistry/registries")
    assert "adminUserEnabled: false" in registry.body
    assert "anonymousPullEnabled: false" in registry.body
    assert "publicNetworkAccess: allowPublicNetworkAccess ? 'Enabled' : 'Disabled'" in registry.body
    assert "networkRuleBypassOptions: 'AzureServices'" in registry.body
    assert "@allowed([\n  'Basic'\n  'Premium'\n])" in module("registry.bicep")


def test_postgres_is_version_16_entra_only_backed_up_14_days_and_tls_1_2():
    text = module("postgres.bicep")
    server = the_only(text, "Microsoft.DBforPostgreSQL/flexibleServers")
    assert "version: '16'" in server.body
    assert "activeDirectoryAuth: 'Enabled'" in server.body
    assert "passwordAuth: 'Disabled'" in server.body
    assert "backupRetentionDays: backupRetentionDays" in server.body
    assert re.search(r"param backupRetentionDays int = 14\b", text)
    assert "publicNetworkAccess: allowPublicNetworkAccess ? 'Enabled' : 'Disabled'" in server.body
    assert "administratorLogin" not in text
    assert "Password" not in text.replace("passwordAuth", "")
    configurations = declared(text, "Microsoft.DBforPostgreSQL/flexibleServers/configurations")
    assert configurations, "server parameters are set through configurations"
    assert "ssl_min_protocol_version" in text and "TLSv1.2" in text
    assert "@batchSize(1)" in text, "configuration writes to one server must be serial"
    assert "dataEncryption" in server.body, "SE-07: the customer's key is a parameter"
    assert "customerManagedKeyUri" in text


def test_public_sandbox_requires_separate_verified_postgres_egress_rules():
    text = module("postgres.bicep")
    assert not declared(text, "Microsoft.DBforPostgreSQL/flexibleServers/firewallRules")
    assert "0.0.0.0" not in text
    assert "publicNetworkAccess: allowPublicNetworkAccess ? 'Enabled' : 'Disabled'" in text


def test_monitoring_keeps_key_based_ingestion_off_and_the_anchor_table_as_long_as_the_audit_record():
    text = module("monitoring.bicep")
    workspace = the_only(text, "Microsoft.OperationalInsights/workspaces")
    assert "disableLocalAuth: true" in workspace.body
    insights = the_only(text, "Microsoft.Insights/components")
    assert "DisableLocalAuth: true" in insights.body
    assert "IngestionMode: 'LogAnalytics'" in insights.body
    table = the_only(text, "Microsoft.OperationalInsights/workspaces/tables")
    assert "retentionInDays: auditRetentionInDays" in table.body
    assert "totalRetentionInDays: auditRetentionInDays" in table.body
    assert "param anchorTableName string = 'StudioAuditAnchors_CL'" in text


def test_every_container_environment_sends_logs_by_diagnostic_settings_with_no_shared_key():
    text = module("container-environment.bicep")
    environment = the_only(text, "Microsoft.App/managedEnvironments")
    assert "destination: 'azure-monitor'" in environment.body
    assert "sharedKey" not in text and "customerId" not in text
    assert "workloadProfiles" in environment.body, "leaving by the outbound gateway needs them"
    assert "workloadProfileType: 'Consumption'" in environment.body
    assert "peerTrafficConfiguration" in environment.body, (
        "SE-07: traffic between the services is encrypted"
    )
    assert "internal: internal" in environment.body
    assert "infrastructureSubnetId: subnetId" in environment.body
    assert "empty(subnetId)" in environment.body, "no subnet means the sandbox's shape (IN-02)"
    assert declared(text, "Microsoft.Insights/diagnosticSettings")


@pytest.mark.parametrize("name", ("registry.bicep", "key-vault.bicep", "postgres.bicep"))
def test_each_private_resource_has_diagnostic_settings_to_the_workspace(name: str):
    settings = the_only(module(name), "Microsoft.Insights/diagnosticSettings")
    assert "workspaceId: workspaceId" in settings.body


def test_private_endpoint_module_never_creates_a_zone_and_registers_a_name_only_when_asked():
    text = module("private-endpoint.bicep")
    assert the_only(text, "Microsoft.Network/privateEndpoints")
    assert not declared(text, "Microsoft.Network/privateDnsZones")
    head = re.search(
        r"resource\s+\w+\s+'Microsoft.Network/privateEndpoints/privateDnsZoneGroups[^\n]*", text
    )
    assert head and "if (!empty(privateDnsZoneId))" in head.group(0)


def test_identities_are_one_for_each_workload_and_none_has_a_secret():
    text = module("identities.bicep")
    identities = declared(text, "Microsoft.ManagedIdentity/userAssignedIdentities")
    symbols = {item.symbol for item in identities}
    assert {"studio", "broker", "migrate", "rotateKey", "mockSource", "pipeline"} <= symbols
    assert "Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials" in text
    assert "api://AzureADTokenExchange" in text
    assert re.search(r"resource mockSource .*if \(deployMockSource\)", text)
    assert re.search(r"resource pipeline .*if \(createPipelineIdentity\)", text)


def test_foundation_passes_names_in_and_holds_no_identifier():
    text = foundation()
    assert re.search(r"^param names object$", text, re.MULTILINE), "names are passed in (6A, DM-08)"
    assert re.search(r"^param tags object$", text, re.MULTILINE)
    for path in foundation_files():
        assert environment_values(read(path)) == [], path.name


def test_foundation_holds_no_secret_value_and_outputs_none():
    for path in foundation_files():
        text = strip_comments(read(path))
        assert "@secure()" not in text, f"{path.name}: foundation has no secure parameter (rule 2)"
        assert not re.search(
            r"listKeys|listCredentials|listSecrets|\bprimaryKey\b|\baccessKey\b|\bsharedKey\b", text
        ), path.name
        for output in re.findall(r"^output\s+(\w+)", text, re.MULTILINE):
            assert not re.search(r"secret|password|key$|token", output, re.IGNORECASE), (
                f"{path.name}: {output}"
            )


def test_foundation_outputs_what_the_second_pass_request_needs():
    text = foundation()
    for needed in (
        "studioPrincipalId",
        "brokerPrincipalId",
        "migratePrincipalId",
        "rotateKeyPrincipalId",
        "pipelinePrincipalId",
        "privateEndpointNames",
    ):
        assert re.search(rf"^output\s+{needed}\b", text, re.MULTILINE), needed


def test_the_sandbox_shape_is_one_switch_and_only_development_may_turn_it_on():
    text = foundation()
    assert re.search(r"^param sandboxShape bool = false$", text, re.MULTILINE)
    assert "environment == 'production'" in text or "environment != 'development'" in text
    assert "sandboxShape && environment" in text, "test and production refuse the sandbox's shape"


def test_every_template_file_is_compilable_in_shape():
    """Cheap structural checks that a missing brace would break: every declaration closes,
    and every module reference points at a file that exists."""
    files = tree(PLATFORM, ".bicep")
    assert len(files) >= 1 + len(FOUNDATION_MODULES)
    for path in files:
        text = strip_comments(read(path))
        resources(text)  # raises if a declaration is never closed or mismatched
        for name in module_files(text):
            assert (path.parent / name).is_file(), f"{path.name} refers to missing {name}"


def test_there_is_one_key_vault_for_the_environment_and_foundation_makes_no_secret():
    text = foundation()
    assert (
        len(
            re.findall(
                r"^module \w*[kK]eyVault \w*'modules/key-vault.bicep'|^module keyVault 'modules/key-vault.bicep'",
                text,
                re.MULTILINE,
            )
        )
        == 1
    )
    assert len(re.findall(r"modules/key-vault.bicep", text)) == 1, (
        "no second vault for the broker: its secret is scoped, not separated"
    )
    assert "sourceSecretVault" not in text and "deploySourceSecretVault" not in text
    for path in foundation_files():
        assert not declared(strip_comments(read(path)), "Microsoft.KeyVault/vaults/secrets"), (
            path.name
        )
