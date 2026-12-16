"""Pass 2 of 07-INFRASTRUCTURE.md section 6, as text: the roles template, the database roles
script, the pipeline's signing vault, and the written requests (IN-15, ID-12, SE-04, SE-06).

A source scan. Nothing is compiled, signed in to or run.
"""

from __future__ import annotations

import re

import pytest

from deploy.tests.paper_lane_support import (
    BUILT_IN_ROLES,
    GUID,
    PLATFORM,
    PLATFORM_TEAM_TYPES,
    declared,
    environment_values,
    read,
    resources,
    strip_comments,
)

ACCESS = PLATFORM / "access.bicep"
SIGNING = PLATFORM / "pipeline-signing.bicep"
JOIN = PLATFORM / "modules" / "subnet-join.bicep"
SCRIPT = PLATFORM / "database-roles.sql"
REQUESTS = PLATFORM / "second-pass-requests.md"


def text_of(path) -> str:
    assert path.is_file(), f"missing {path.name}"
    return strip_comments(read(path))


def assignment(text: str, symbol: str):
    found = [item for item in resources(text) if item.symbol == symbol]
    assert len(found) == 1, f"expected one resource {symbol}"
    return found[0]


def test_access_template_declares_only_role_assignments_roles_and_the_database_administrator():
    text = text_of(ACCESS)
    allowed = {
        "Microsoft.Authorization/roleAssignments",
        "Microsoft.Authorization/roleDefinitions",
        "Microsoft.DBforPostgreSQL/flexibleServers/administrators",
    }
    for item in resources(text):
        if not item.existing:
            assert item.type in allowed, f"access.bicep declares {item.type}"
    assert re.search(r"^targetScope\s*=\s*'resourceGroup'", text, re.MULTILINE)
    assert "@secure()" not in text


def test_every_role_is_a_named_built_in_or_one_of_the_two_custom_roles():
    text = text_of(ACCESS)
    for guid in GUID.findall(text):
        assert guid.lower() in BUILT_IN_ROLES, f"{guid} is not on the named list of built-in roles"
    custom = declared(text, "Microsoft.Authorization/roleDefinitions")
    assert {item.symbol for item in custom} == {"keyRingWriterRole", "anchorReaderRole"}
    for item in custom:
        assert "'*'" not in item.body and "/*'" not in item.body, f"{item.symbol}: no wildcard"
        assert "assignableScopes: [\n      resourceGroup().id\n    ]" in item.body


def test_the_key_ring_writer_can_read_and_add_a_version_and_nothing_else():
    role = assignment(text_of(ACCESS), "keyRingWriterRole")
    actions = re.findall(r"'(Microsoft\.KeyVault/[^']+)'", role.body)
    assert sorted(actions) == [
        "Microsoft.KeyVault/vaults/secrets/getSecret/action",
        "Microsoft.KeyVault/vaults/secrets/readMetadata/action",
        "Microsoft.KeyVault/vaults/secrets/setSecret/action",
    ]
    assert "actions: []" in role.body, "a data role has no management actions"


def test_the_anchor_reader_can_query_one_table_and_no_other():
    role = assignment(text_of(ACCESS), "anchorReaderRole")
    actions = re.findall(r"'(Microsoft\.OperationalInsights/[^']*)'", role.body)
    assert sorted(actions) == [
        "Microsoft.OperationalInsights/workspaces/query/read",
        "Microsoft.OperationalInsights/workspaces/read",
        "Microsoft.OperationalInsights/workspaces/tables/data/read",
    ]
    binding = assignment(text_of(ACCESS), "studioAnchorReader").body
    assert "scope: workspace" in binding and "conditionVersion: '2.0'" in binding
    assert "ActionMatches" in binding and "workspaces/tables/data/read" in binding
    assert "@Resource[Microsoft.OperationalInsights/workspaces/tables:name] StringEquals" in binding
    assert "${anchorTableName}" in binding
    assert "@allowed(['StudioAuditAnchors_CL'])" in text_of(ACCESS)


def test_studio_gets_pull_the_key_ring_telemetry_and_its_own_anchors_and_nothing_more():
    text = text_of(ACCESS)
    pulls = assignment(text, "pullAssignments").body
    assert "roles.acrPull" in pulls
    ring = assignment(text, "studioKeyRing").body
    assert "roles.keyVaultSecretsUser" in ring and "studioPrincipalId" in ring
    assert "scope: keyRingSecret" in ring
    assert "roles.monitoringMetricsPublisher" in assignment(text, "studioTelemetry").body
    anchors = assignment(text, "studioAnchorReader").body
    assert "anchorReaderRole.id" in anchors and "studioPrincipalId" in anchors
    # Studio is never given the writer role, a Secrets Officer role or Contributor.
    for symbol in ("studioKeyRing", "studioTelemetry", "studioAnchorReader"):
        body = assignment(text, symbol).body
        assert "keyRingWriterRole" not in body and "contributor" not in body.lower()


def test_rotate_key_reads_and_writes_the_key_ring_and_has_no_other_secret():
    body = assignment(text_of(ACCESS), "rotateKeyRing").body
    assert "keyRingWriterRole.id" in body
    assert "rotateKeyPrincipalId" in body
    assert "scope: keyRingSecret" in body


def test_the_broker_reads_only_its_one_named_source_secret_and_only_if_there_is_one():
    text = text_of(ACCESS)
    body = assignment(text, "brokerSourceSecret").body
    assert "scope: sourceSecret" in body and "scope: keyRingSecret" not in body
    head = re.search(r"resource brokerSourceSecret [^\n]*", text)
    assert (
        head
        and "if (!empty(sourceSecretName) && sourceSecretName != keyRingSecretName)"
        in head.group(0)
    )
    # Nothing else is given to the broker on the key ring.
    ring_scoped = [item for item in resources(text) if "scope: keyRingSecret" in item.body]
    assert all("brokerPrincipalId" not in item.body for item in ring_scoped)
    assert "roles.monitoringMetricsPublisher" in assignment(text, "brokerTelemetry").body


def test_every_workload_pulls_its_image_and_nothing_pushes_but_the_pipeline():
    text = text_of(ACCESS)
    pulls = assignment(text, "pullAssignments").body
    assert "pullPrincipalIds" in text
    for name in ("studio", "broker", "migrate", "rotateKey", "mockSource"):
        assert f"{name}PrincipalId" in text
    assert "if (!empty(pipelinePrincipalId))" in text
    push = assignment(text, "pipelinePush").body
    assert "roles.acrPush" in push and "pipelinePrincipalId" in push
    others = [item for item in resources(text) if "roles.acrPush" in item.body]
    assert [item.symbol for item in others] == ["pipelinePush"]
    assert "scope: registry" in pulls


def test_the_pipeline_is_contributor_on_the_group_only_where_the_program_made_its_identity():
    text = text_of(ACCESS)
    head = re.search(r"resource pipelineDeploy [^\n]*", text)
    assert head and "if (grantPipelineResourceGroupRole)" in head.group(0)
    assert "roles.contributor" in assignment(text, "pipelineDeploy").body
    assert [i.symbol for i in resources(text) if "roles.contributor" in i.body] == [
        "pipelineDeploy"
    ]


def test_other_environments_pipelines_read_a_release_in_this_registry_and_do_nothing_else():
    text = text_of(ACCESS)
    body = assignment(text, "releaseReaders").body
    assert "roles.acrPull" in body and "releaseReaderPrincipalIds" in text
    assert "scope: registry" in body


def test_the_databases_entra_administrator_is_a_group_and_optional():
    text = text_of(ACCESS)
    admin = assignment(text, "databaseAdministrator")
    head = re.search(r"resource databaseAdministrator [^\n]*", text)
    assert head and "if (!empty(databaseAdministratorGroupObjectId))" in head.group(0)
    assert "principalType: 'Group'" in admin.body


def test_every_assignment_is_made_to_a_service_principal():
    text = text_of(ACCESS)
    assignments = declared(text, "Microsoft.Authorization/roleAssignments")
    assert assignments
    for item in assignments:
        assert "principalType: 'ServicePrincipal'" in item.body, item.symbol
        assert "name: guid(" in item.body, item.symbol


# ---- The pipeline's signing vault (SE-06) -----------------------------------------------------


def test_signing_vault_holds_one_key_that_can_sign_and_verify_and_cannot_be_exported():
    text = text_of(SIGNING)
    key = declared(text, "Microsoft.KeyVault/vaults/keys")
    assert len(key) == 1
    assert "kty: 'EC'" in key[0].body and "curveName: 'P-256'" in key[0].body
    assert re.search(r"keyOps: \[\s*'sign'\s*'verify'\s*\]", key[0].body)
    assert "exportable" not in key[0].body
    assert "modules/key-vault.bicep" in text, (
        "purge protection and role-based access come from the one module"
    )
    assert "@secure()" not in text


def test_signing_vault_lets_only_the_development_pipeline_identity_use_the_key():
    text = text_of(SIGNING)
    use = assignment(text, "signerUsesKey")
    assert "pipelinePrincipalId" in use.body and "scope: signingKey" in use.body
    assert "roles.keyVaultCryptoUser" in use.body
    assert [i.symbol for i in declared(text, "Microsoft.Authorization/roleAssignments")] == [
        "signerUsesKey"
    ]
    outputs = re.findall(r"^output\s+(\w+)", text, re.MULTILINE)
    assert "keyId" in outputs and not any(re.search("secret|private", o, re.I) for o in outputs)


# ---- The right to join a subnet ------------------------------------------------------------------


def test_subnet_join_role_is_the_join_action_only_and_declares_no_network():
    text = text_of(JOIN)
    for type_name in PLATFORM_TEAM_TYPES:
        assert not declared(text, type_name), type_name
    role = declared(text, "Microsoft.Authorization/roleDefinitions")
    assert len(role) == 1
    actions = re.findall(r"'(Microsoft\.Network/[^']+)'", role[0].body)
    assert sorted(actions) == [
        "Microsoft.Network/virtualNetworks/read",
        "Microsoft.Network/virtualNetworks/subnets/join/action",
        "Microsoft.Network/virtualNetworks/subnets/read",
    ]
    assignments = declared(text, "Microsoft.Authorization/roleAssignments")
    assert assignments and all("scope: subnet" in item.body for item in assignments)
    assert any(
        item.existing and item.type == "Microsoft.Network/virtualNetworks/subnets"
        for item in resources(text)
    )


# ---- The database roles script ---------------------------------------------------------------


def sql_code(path) -> str:
    """The script without its `--` comment lines."""
    return "\n".join(line for line in read(path).splitlines() if not line.lstrip().startswith("--"))


def test_database_roles_script_makes_two_roles_from_variables_and_holds_no_password():
    sql = sql_code(SCRIPT)
    assert "\\set ON_ERROR_STOP on" in sql
    for variable in (
        "application_role",
        "application_object_id",
        "migration_role",
        "migration_object_id",
        "database",
    ):
        assert f":'{variable}'" in sql or f':"{variable}"' in sql, variable
    assert sql.count("pgaadauth_create_principal_with_oid") == 2
    assert "\\gexec" in sql, "each role is created only if it does not exist"
    upper = sql.upper()
    for forbidden in (
        "PASSWORD",
        "SUPERUSER",
        "CREATEROLE",
        "CREATEDB",
        "BYPASSRLS",
        "REPLICATION",
    ):
        assert forbidden not in upper, forbidden
    assert environment_values(read(SCRIPT)) == []


def test_the_application_role_may_read_and_write_rows_and_may_not_change_a_table():
    sql = sql_code(SCRIPT)
    grants = [
        line
        for line in sql.splitlines()
        if 'TO :"application_role"' in line
        and line.lstrip().upper().startswith(("GRANT", "ALTER DEFAULT"))
    ]
    assert grants
    joined = " ".join(grants).upper()
    assert "SELECT, INSERT, UPDATE, DELETE" in joined
    for forbidden in ("ALL PRIVILEGES", "TRUNCATE", "REFERENCES", "TRIGGER", "CREATE ON", "ALTER"):
        assert forbidden not in joined.replace("ALTER DEFAULT PRIVILEGES", ""), forbidden
    assert re.search(r"ALTER SCHEMA public OWNER TO :\"migration_role\"", sql)
    assert "REVOKE CREATE ON SCHEMA public FROM PUBLIC" in sql
    assert 'DEFAULT PRIVILEGES FOR ROLE :"migration_role"' in sql


# ---- The four written requests ---------------------------------------------------------------


def test_second_pass_requests_go_to_four_parties_as_attached_files_with_no_identifier():
    text = read(REQUESTS)
    lowered = text.lower()
    for party in (
        "an administrator who may assign roles",
        "the database's entra administrator",
        "the platform team",
        "those who administer the registration",
    ):
        assert party in lowered, party
    for needed in (
        "BrokerCaller",
        "WorkflowCaller",
        "attached file",
        "read from the deployment",
        "<<studio-principal-id>>",
    ):
        assert needed in text, needed
    assert environment_values(text) == []
    assert "never" in lowered and "repository" in lowered


@pytest.mark.parametrize("path", (ACCESS, SIGNING, JOIN))
def test_access_files_hold_no_environment_value(path):
    assert environment_values(read(path)) == []


# ---- Precise scope and ordering of the key vault roles (SE-04, SE-05; 07 section 7, "Access to one secret") ----

DATA_ROLES = ("roles.keyVaultSecretsUser", "keyRingWriterRole.id")


def test_no_key_vault_data_role_is_ever_granted_at_the_vault_only_on_a_named_secret():
    text = text_of(ACCESS)
    secrets = {
        item.symbol
        for item in resources(text)
        if item.existing and item.type == "Microsoft.KeyVault/vaults/secrets"
    }
    assert secrets == {"keyRingSecret", "sourceSecret"}
    granted = [
        item
        for item in declared(text, "Microsoft.Authorization/roleAssignments")
        if any(role in item.body for role in DATA_ROLES)
    ]
    assert {item.symbol for item in granted} == {
        "studioKeyRing",
        "rotateKeyRing",
        "brokerSourceSecret",
    }
    for item in granted:
        scope = re.search(r"scope: (\w+)", item.body).group(1)
        assert scope in secrets, f"{item.symbol} is scoped to {scope}, which is not a named secret"
    for path in sorted(PLATFORM.rglob("*.bicep")):
        body = strip_comments(read(path))
        for item in declared(body, "Microsoft.Authorization/roleAssignments"):
            assert not re.search(
                r"scope: (keyVault|vault|keyRingVault|sourceSecretVault)\b", item.body
            ), f"{path.name}: {item.symbol} is granted at a vault"


def test_the_two_secrets_are_different_and_each_is_looked_up_under_the_one_vault_by_name():
    text = text_of(ACCESS)
    ring = assignment(text, "keyRingSecret")
    source = assignment(text, "sourceSecret")
    assert "parent: keyVault" in ring.body and "name: keyRingSecretName" in ring.body
    assert "parent: keyVault" in source.body and "name: sourceSecretName" in source.body
    assert re.search(r"^param keyRingSecretName string = 'studio-key-ring'$", text, re.MULTILINE)
    assert re.search(r"^param sourceSecretName string = ''$", text, re.MULTILINE)
    assert re.search(
        r"resource sourceSecret [^\n]*if \(!empty\(sourceSecretName\) && sourceSecretName != keyRingSecretName\)",
        text,
    ), "the broker can never be given the key ring"


def test_the_key_ring_secret_must_exist_before_pass_two_and_no_template_makes_it():
    """Ordering: the secret is a prerequisite, named and platform-owned. Pass 2 looks it up with
    `existing`, so with no secret the deployment fails closed and grants nothing. No template
    declares a secret, because a redeployment would write a new version over the key ring."""
    text = text_of(ACCESS)
    head = re.search(r"resource keyRingSecret [^\n]*", text).group(0)
    assert "existing" in head and " if " not in head and "if (" not in head, (
        "the key ring's secret is never optional"
    )
    for path in sorted(PLATFORM.rglob("*.bicep")):
        assert not declared(strip_comments(read(path)), "Microsoft.KeyVault/vaults/secrets"), (
            f"{path.name} declares a secret"
        )
    requests = read(REQUESTS)
    prerequisite = requests.index("The named key ring secret")
    access_run = requests.index("An administrator who may assign roles")
    assert prerequisite < access_run, "the prerequisite is requested before the roles are"
    block = requests[prerequisite:access_run]
    for needed in (
        "studio-key-ring",
        "uninitialized",
        "once",
        "never again",
        "rotate-key",
        "no person",
    ):
        assert needed in block, needed
    assert environment_values(block) == []


def test_studio_reads_the_same_named_secret_that_access_grants():
    applications = strip_comments(read(PLATFORM / "applications.bicep"))
    access = text_of(ACCESS)
    default = re.search(
        r"^param keyRingSecretName string = '([^']+)'$", access, re.MULTILINE
    ).group(1)
    assert re.search(rf"^param keyRingSecretName string = '{default}'$", applications, re.MULTILINE)
    assert "keyRingSecretUri = '${keyVaultUri}secrets/${keyRingSecretName}'" in applications
