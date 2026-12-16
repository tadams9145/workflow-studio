"""Pass 3 of 07-INFRASTRUCTURE.md section 6, as text: both services, the two jobs, the mock
source and the alerts (IN-04, IN-08, AR-23, AR-28, SE-03, SE-04, SE-06, SE-13).

A source scan. Nothing is compiled, deployed or run.
"""

from __future__ import annotations

import json
import re

import pytest

from deploy.tests.paper_lane_support import (
    PIPELINES as PIPELINES_DIR,
)
from deploy.tests.paper_lane_support import (
    PLATFORM,
    PRODUCTION_ONLY_FILES,
    ROOT,
    declared,
    environment_values,
    module_files,
    read,
    resources,
    strip_comments,
    tree,
)

APPLICATIONS = PLATFORM / "applications.bicep"
MODULES = PLATFORM / "modules"
SETTING_NAMES = PLATFORM / "setting-names.json"
TELEMETRY_NAMES = PLATFORM / "telemetry-names.json"

APPLICATION_MODULES = (
    "studio-app.bicep",
    "broker-app.bicep",
    "job.bicep",
    "mock-source.bicep",
    "alerts.bicep",
)

# Every setting a template may set: those in the build today, and those 06-SPECS.md section 1
# says a later lane adds. A name outside both is a mistake.
TODAY = {
    "STUDIO_ALLOWED_HOSTS",
    "STUDIO_PUBLIC_BASE_URL",
    "STUDIO_LISTEN_HOST",
    "STUDIO_PORT",
    "STUDIO_UI_DIRECTORY",
    "STUDIO_SIGN_IN_MODE",
    "STUDIO_STORE_MAC_KEY_FILE",
}
PLANNED = {
    "STUDIO_PROFILE",
    "STUDIO_DATABASE_URL",
    "STUDIO_DATABASE_AUTH",
    "STUDIO_BROKER",
    "STUDIO_BROKER_AUDIENCE",
    "STUDIO_ENTRA_TENANT_ID",
    "STUDIO_ENTRA_API_AUDIENCE",
    "STUDIO_ENTRA_API_SCOPE",
    "STUDIO_ENTRA_SPA_CLIENT_ID",
    "STUDIO_ALLOW_ROLE_APPLICATIONS",
    "STUDIO_ALLOW_UNCERTIFIED",
    "STUDIO_CERTIFICATION",
    "STUDIO_TELEMETRY",
    "STUDIO_AUDIT_WORKSPACE_ID",
    "STUDIO_AUDIT_INGESTION_ENDPOINT",
    "STUDIO_AUDIT_DCR_ID",
    "STUDIO_WORKSPACE",
    "STUDIO_KEY_RING_VAULT_URI",
    "STUDIO_KEY_RING_SECRET_NAME",
    "BROKER_PROFILE",
    "BROKER_ALLOWED_CALLER",
    "BROKER_ENTRA_TENANT_ID",
    "BROKER_AUDIENCE",
    "BROKER_MODEL_ADAPTER",
    "BROKER_MODEL_ENDPOINT",
    "BROKER_MODEL_DEPLOYMENT",
    "BROKER_MODEL_AUDIENCE",
}
# Standard names that the platform and its libraries read, and a placeholder the lanes that
# own the job commands fix. None is a product setting.
STANDARD = {"AZURE_CLIENT_ID", "APPLICATIONINSIGHTS_CONNECTION_STRING"}
FORBIDDEN_VALUES = (
    "STUDIO_STORE_MAC_KEY",
    "STUDIO_STORE_MAC_KEY",
)  # exact: the value form, never the file form


def src(path) -> str:
    assert path.is_file(), f"missing {path.name}"
    return strip_comments(read(path))


def the_only(text: str, type_name: str):
    found = declared(text, type_name)
    assert len(found) == 1, f"expected one {type_name}, found {found}"
    return found[0]


def names() -> dict:
    assert SETTING_NAMES.is_file(), "missing setting-names.json"
    return json.loads(read(SETTING_NAMES))


# ---- The entry point ---------------------------------------------------------------------------


def test_applications_template_pulls_in_the_five_modules_and_no_production_only_file():
    text = src(APPLICATIONS)
    pulled = {name.removeprefix("modules/") for name in module_files(text)}
    assert set(APPLICATION_MODULES) == pulled
    for name in PRODUCTION_ONLY_FILES:
        assert name not in text, (
            f"applications.bicep may not use {name}: production has its own entry"
        )
    assert re.search(r"^targetScope\s*=\s*'resourceGroup'", text, re.MULTILINE)


def test_the_phase_switch_orders_jobs_before_services_as_section_6_fixes():
    text = src(APPLICATIONS)
    assert re.search(
        r"@allowed\(\[\s*'jobs'\s*'services'\s*'all'\s*\]\)\s*param phase string", text
    )
    assert re.search(r"module migrateJob [^\n]*if \(phase != 'services'\)", text)
    assert re.search(r"module rotateKeyJob [^\n]*if \(phase != 'services'\)", text)
    for symbol in ("brokerApp", "studioApp"):
        assert re.search(rf"module {symbol} [^\n]*if \(phase != 'jobs'\)", text), symbol
    assert re.search(
        r"module mockSourceApp [^\n]*if \(phase != 'jobs' && deployMockSource && environment != 'production'\)",
        text,
    )
    assert re.search(r"module alerts [^\n]*if \(phase != 'jobs'\)", text)


def test_the_profile_is_a_switch_and_only_development_may_be_development():
    text = src(APPLICATIONS)
    assert re.search(
        r"@allowed\(\[\s*'development'\s*'production'\s*\]\)\s*param profile string", text
    )


def test_images_are_referenced_by_digest_never_by_tag():
    for path in [APPLICATIONS] + [MODULES / name for name in APPLICATION_MODULES]:
        text = src(path)
        assert "latest" not in text.lower(), path.name
        for line in text.splitlines():
            if re.match(r"\s*image:", line):
                assert "${image}" in line or "images." in line, f"{path.name}: {line.strip()}"
    studio = src(MODULES / "studio-app.bicep")
    assert re.search(r"param image string", studio)
    assert "'${registryLoginServer}/${image}'" in studio


def test_studio_app_is_one_replica_in_single_revision_mode_with_a_stop_period_and_three_probes():
    app = the_only(src(MODULES / "studio-app.bicep"), "Microsoft.App/containerApps")
    body = app.body
    assert "activeRevisionsMode: 'Single'" in body
    assert "minReplicas: 1" in body and "maxReplicas: 1" in body
    assert "terminationGracePeriodSeconds: 30" in body
    for kind in ("Startup", "Liveness", "Readiness"):
        assert f"type: '{kind}'" in body
    assert "allowInsecure: false" in body
    assert "targetPort: port" in body


def test_studio_ingress_is_limited_to_the_allowlist_and_empty_means_closed():
    text = src(MODULES / "studio-app.bicep")
    app = the_only(text, "Microsoft.App/containerApps")
    assert re.search(r"^param allowedIpRanges array$", text, re.MULTILINE), (
        "no default: it is passed in at deployment"
    )
    assert "ipSecurityRestrictions: ingressRestrictions" in app.body
    assert "192.0.2.1/32" in text, (
        "empty keeps ingress on and locks it to one address that nothing uses (DM-06)"
    )
    assert "external: ingressExternal" in app.body


def test_the_key_ring_is_mounted_as_a_file_from_the_key_vault_with_the_studio_identity():
    app = the_only(src(MODULES / "studio-app.bicep"), "Microsoft.App/containerApps")
    body = app.body
    assert "keyVaultUrl:" in body and "identity: identityId" in body
    assert "storageType: 'Secret'" in body
    assert "mountPath:" in body and "volumeMounts" in body
    secrets = re.search(r"secrets:\s*\[(.*?)\n\s{6}\]", body, re.DOTALL)
    assert secrets, "the secrets block is read"
    assert "keyVaultUrl" in secrets.group(1) and "value:" not in secrets.group(1), (
        "no secret value in the template"
    )


def test_studio_gets_no_source_or_model_setting_and_no_stored_secret():
    text = src(MODULES / "studio-app.bicep")
    assert "BROKER_" not in text and "MODEL" not in text.upper().replace("STUDIO_BROKER", "")
    assert "@secure()" not in text
    for forbidden in FORBIDDEN_VALUES:
        assert f"'{forbidden}'" not in text


def test_broker_is_internal_only_has_no_database_setting_and_a_long_stop_period():
    text = src(MODULES / "broker-app.bicep")
    app = the_only(text, "Microsoft.App/containerApps")
    assert "external: false" in app.body
    assert "ipSecurityRestrictions" not in app.body
    assert "DATABASE" not in text.upper()
    assert "terminationGracePeriodSeconds: terminationGracePeriodSeconds" in app.body
    grace = re.search(r"param terminationGracePeriodSeconds int = (\d+)", text)
    assert grace and int(grace.group(1)) > 30, "a call in flight outlasts studio's 30 seconds"
    assert "minReplicas: minReplicas" in app.body and "maxReplicas: maxReplicas" in app.body
    for kind in ("Startup", "Liveness", "Readiness"):
        assert f"type: '{kind}'" in app.body
    assert "settingNames.sourcePrefix" in src(APPLICATIONS), (
        "one adapter, address and data mark for each source"
    )


def test_mock_source_is_internal_only_and_a_separate_image():
    text = src(MODULES / "mock-source.bicep")
    app = the_only(text, "Microsoft.App/containerApps")
    assert "external: false" in app.body
    assert "minReplicas: 1" in app.body and "maxReplicas: 1" in app.body
    assert "type: 'Liveness'" in app.body
    assert "param image string" in text


def test_jobs_are_manual_one_at_a_time_and_each_has_its_own_identity():
    text = src(MODULES / "job.bicep")
    job = the_only(text, "Microsoft.App/jobs")
    assert "triggerType: 'Manual'" in job.body
    assert "parallelism: 1" in job.body and "replicaCompletionCount: 1" in job.body
    assert "replicaRetryLimit: 0" in job.body
    assert "identity: identityId" in job.body
    assert "UserAssigned" in job.body


def test_migrate_has_a_database_setting_and_rotate_key_has_none_and_prints_nothing():
    text = src(APPLICATIONS)
    migrate = re.search(r"^var migrateSettings = \[.*?^\]", text, re.MULTILINE | re.DOTALL).group(0)
    rotate = re.search(r"^var rotateKeySettings = \[.*?^\]", text, re.MULTILINE | re.DOTALL).group(
        0
    )
    assert "settingNames.databaseUrl" in migrate and "settingNames.databaseAuth" in migrate
    assert (
        "databaseUrl" not in rotate
        and "databaseAuth" not in rotate
        and "database" not in rotate.lower()
    )
    assert "keyVaultUri" in rotate
    assert "settingNames.storeMacKeyFile" not in migrate, (
        "the migration job never sees the key ring"
    )
    assert "settings: migrateSettings" in text and "settings: rotateKeySettings" in text


def test_every_setting_name_comes_from_the_one_json_file_so_a_rename_is_one_edit():
    for path in [APPLICATIONS] + [MODULES / name for name in APPLICATION_MODULES]:
        text = src(path)
        literals = re.findall(r"name:\s*'((?:STUDIO|BROKER|EVA)_[A-Z0-9_]+)'", text)
        assert not literals, (
            f"{path.name} hard-codes setting names {literals}; use setting-names.json"
        )
    assert "loadJsonContent('setting-names.json')" in src(APPLICATIONS)


def test_setting_names_json_holds_only_known_names_each_with_a_state():
    data = names()
    assert set(data) >= {"names", "state"}
    allowed = TODAY | PLANNED | STANDARD
    values = [v for k, v in data["names"].items() if not k.endswith("Prefix")]
    assert len(values) == len(set(values)), "no two settings share a name"
    for key, value in data["names"].items():
        if key.endswith("Prefix"):
            assert value in {"BROKER_SOURCE_"}, key
            continue
        state = data["state"][key]
        if value.startswith("<<"):
            # A name the owning lane has not fixed. Deployed unmodified it is an invalid
            # setting name, so the job fails where a person can see it.
            assert value.endswith(">>") and state.startswith("placeholder"), key
            continue
        assert value in allowed, f"{key}: {value} is neither today's nor a planned name"
        assert value not in FORBIDDEN_VALUES, f"{key}: the key's value is never a setting"
        assert state in {"today", "renamed by lane 7A"} or state.startswith("planned"), key
    for today in TODAY:
        if today in values:
            assert any(
                s == "today" or s.startswith("renamed")
                for k, s in data["state"].items()
                if data["names"][k] == today
            ), today
    assert data["names"]["storeMacKeyFile"] == "STUDIO_STORE_MAC_KEY_FILE", (
        "the name lane 7A gave it"
    )


def test_telemetry_names_say_which_are_fixed_and_which_are_still_guesses_for_the_lanes_that_fix_them():
    assert TELEMETRY_NAMES.is_file(), "missing telemetry-names.json"
    data = json.loads(read(TELEMETRY_NAMES))
    assert data["status"].startswith("placeholder")
    assert "anchor" in data["status"].lower() and "fixed" in data["status"].lower()
    assert {
        "anchorTable",
        "anchorStream",
        "anchorStore",
        "anchorTeam",
        "anchorSequence",
        "anchorHash",
    } <= set(data["names"])
    fixed = {
        "anchorTable": "StudioAuditAnchors_CL",
        "anchorStream": "Custom-StudioAuditAnchors_CL",
        "anchorStore": "StoreId",
        "anchorTeam": "Team",
        "anchorSequence": "Sequence",
        "anchorHash": "Hash",
    }
    for key, value in data["names"].items():
        if key in fixed:
            assert value == fixed[key], f"{key} is fixed by lane 7E's contract"
            continue
        assert (
            value.startswith("<<")
            and value.endswith(">>")
            or re.fullmatch(r"[a-z]+(\.[a-z_]+)+", value)
        ), key


# ---- Alerts (07-INFRASTRUCTURE.md section 9) ----------------------------------------------------

ALERTS = (
    "service-unhealthy",
    "no-writer",
    "worker-stopped",
    "run-stuck",
    "model-failing",
    "model-budget",
    "source-failing",
    "data-marker",
    "broker-limits",
    "sign-in-refusals",
    "audit-chain",
    "anchor-number-backwards",
    "anchor-two-hashes",
    "anchor-silence",
    "re-signing",
    "queue-length",
    "image-or-revision-origin",
)


def test_every_alert_in_section_9_is_declared_with_the_three_anchor_rules():
    text = src(MODULES / "alerts.bicep")
    for name in ALERTS:
        assert f"name: '{name}'" in text, name
    rules = the_only(text, "Microsoft.Insights/scheduledQueryRules")
    assert "actionGroups: [" in rules.body and "actionGroup.id" in rules.body
    assert "scopes: [" in rules.body and "workspaceId" in rules.body


def test_the_anchor_stream_rules_read_only_the_anchors_and_need_nothing_from_studio():
    text = src(MODULES / "alerts.bicep")
    for name in ("anchor-number-backwards", "anchor-two-hashes", "anchor-silence"):
        block = re.search(rf"name: '{name}'.*?\n  \}}", text, re.DOTALL).group(0)
        assert "telemetryNames.anchorTable" in block, name
        assert "telemetryNames.auditChain" not in block and "writer" not in block.lower(), name
    silence = re.search(r"name: 'anchor-silence'.*?\n  \}", text, re.DOTALL).group(0)
    assert "PT2H" in silence or "2h" in silence


def test_alert_recipients_are_passed_in_and_the_action_group_holds_no_address():
    text = src(MODULES / "alerts.bicep")
    group = the_only(text, "Microsoft.Insights/actionGroups")
    assert re.search(r"^param emailAddresses array$", text, re.MULTILINE)
    assert "location: 'global'" in group.body
    assert environment_values(read(MODULES / "alerts.bicep")) == []


def test_who_pushed_an_image_is_an_alert_not_a_hope():
    text = src(MODULES / "alerts.bicep")
    block = re.search(r"name: 'image-or-revision-origin'.*?\n  \}", text, re.DOTALL).group(0)
    assert "ContainerRegistryRepositoryEvents" in block and "AzureActivity" in block
    assert "pipelinePrincipalId" in block


# ---- The whole set -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ("applications.bicep",) + tuple(f"modules/{n}" for n in APPLICATION_MODULES)
)
def test_no_application_file_holds_an_identifier_or_a_secure_parameter(name: str):
    text = read(PLATFORM / name)
    assert environment_values(text) == []
    assert "@secure()" not in text


def test_applications_declare_no_network_and_no_role_assignment():
    for path in [APPLICATIONS] + [MODULES / n for n in APPLICATION_MODULES]:
        text = src(path)
        assert not declared(text, "Microsoft.Authorization/roleAssignments"), path.name
        assert "Microsoft.Network/virtualNetworks" not in text.replace("existing", ""), path.name


def test_every_declaration_in_the_application_files_closes():
    files = tree(PLATFORM, ".bicep")
    assert any(p.name == "applications.bicep" for p in files)
    for path in files:
        resources(strip_comments(read(path)))


# ---- Studio's probes: liveness and readiness are one path with and without a query ------------
# 06-SPECS.md section 6; lane 7F at f4bcbc0. `/healthz` answers liveness, `/healthz?probe=ready`
# answers readiness, both anonymous, GET and HEAD, no body. Detail needs a signed-in read.

PROBE_VERIFIER = PLATFORM / "verify_probe_requests.py"


def param_default(text: str, name: str) -> str:
    match = re.search(rf"^param {name} string = '([^']*)'$", text, re.MULTILINE)
    assert match, f"{name} has no string default"
    return match.group(1)


def test_studio_liveness_is_plain_healthz_and_readiness_asks_for_the_ready_probe():
    text = src(MODULES / "studio-app.bicep")
    assert param_default(text, "livenessPath") == "/healthz"
    assert param_default(text, "readinessPath") == "/healthz?probe=ready"
    assert (
        "PLACEHOLDER (lane 7F" not in text and "Today's build answers one health path" not in text
    )


def test_studio_startup_and_readiness_probes_use_the_ready_probe_and_liveness_never_does():
    app = the_only(src(MODULES / "studio-app.bicep"), "Microsoft.App/containerApps")
    probes = {
        m.group(1): m.group(2) for m in re.finditer(r"type: '(\w+)', httpGet: (\w+)", app.body)
    }
    assert probes == {
        "Startup": "readinessRequest",
        "Liveness": "livenessRequest",
        "Readiness": "readinessRequest",
    }
    # The Host header the application checks goes with both, as in the sandbox.
    text = src(MODULES / "studio-app.bicep")
    assert (
        "var livenessRequest = { path: livenessPath, port: port, httpHeaders: hostHeader }" in text
    )
    assert (
        "var readinessRequest = { path: readinessPath, port: port, httpHeaders: hostHeader }"
        in text
    )


def test_no_caller_overrides_the_studio_probe_paths_so_the_default_is_the_only_value():
    assert "readinessPath" not in src(APPLICATIONS) and "livenessPath" not in src(APPLICATIONS)


def test_the_broker_has_liveness_and_a_ready_probe_and_the_mock_source_keeps_one_plain_path():
    """The broker answers its own `/healthz` for liveness and `/healthz?probe=ready` for
    readiness (lane 7D). The query means the same as it does for studio, and the mock source,
    which lane 9A owns, has neither until it says so."""
    broker = src(MODULES / "broker-app.bicep")
    assert param_default(broker, "livenessPath") == "/healthz"
    assert param_default(broker, "readinessPath") == "/healthz?probe=ready"
    mock = src(MODULES / "mock-source.bicep")
    assert param_default(mock, "livenessPath") == "/healthz"
    assert "?probe=" not in mock, (
        "the query contract is studio's and the broker's (06-SPECS.md section 6)"
    )


def test_the_sandbox_template_stays_on_plain_healthz_because_its_image_ignores_the_query():
    """The dev and UAT apps run the image built from main, whose /healthz answers 200 whatever
    the query. A readiness probe with `?probe=ready` there would misstate readiness as always
    true. Move this template only in the same change that takes an image that carries f4bcbc0."""
    sandbox = read(ROOT / "deploy" / "main.bicep")
    assert "path: '/healthz'" in sandbox and "probe=" not in sandbox


def test_the_probe_verifier_reads_the_defaults_from_the_template_and_nothing_else():
    assert PROBE_VERIFIER.is_file(), "missing verify_probe_requests.py"
    import importlib.util

    spec = importlib.util.spec_from_file_location("verify_probe_requests", PROBE_VERIFIER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.probe_paths(MODULES / "studio-app.bicep") == {
        "liveness": "/healthz",
        "readiness": "/healthz?probe=ready",
    }
    assert module.host_header_name(MODULES / "studio-app.bicep") == "Host"
    text = read(PROBE_VERIFIER)
    assert "127.0.0.1" in text and "8819" in text
    assert "0.0.0.0" not in text and "az " not in text.replace("raz ", "")


# ---- Image and infrastructure travel together (a roll-back must not misstate readiness) ------------

DEPLOY_STAGE = PIPELINES_DIR / "templates" / "deploy-stage.yml"


def test_the_release_records_its_commit_and_a_deployment_takes_its_infrastructure_from_that_commit():
    release = read(PIPELINES_DIR / "release-stages.yml")
    assert "commit.txt" in release and "$(Build.SourceVersion)" in release
    deploy = read(DEPLOY_STAGE)
    assert "fetchDepth: 0" in deploy
    assert "check-commit" in deploy and "commit.txt" in deploy
    assert "git checkout" in deploy and "-- deploy/platform" in deploy
    # The commit is read from the same artifact as the digests, so an image and its templates
    # are one candidate, in a roll-back as well as in a release.
    assert (
        deploy.index("check-images") < deploy.index("check-commit") < deploy.index("git checkout")
    )
    assert deploy.index("git checkout") < deploy.index("template: arm-deploy.yml")
    assert (
        "$(Pipeline.Workspace)/rollback/commit.txt" in deploy
        and "$(Pipeline.Workspace)/release/commit.txt" in deploy
    )
