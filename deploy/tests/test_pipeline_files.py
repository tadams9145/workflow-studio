"""Lane 8B's pipeline files, read as text (07-INFRASTRUCTURE.md section 10; IN-11, IN-12, SE-06,
SD-10, ID-16; checks PC-16 and the pipeline part of PC-02).

They are Azure Pipelines YAML for the customer's Azure DevOps. None has run: the customer's
project, repository, agent pool and service connections do not exist yet. These tests read the
files; they call nothing.
"""

from __future__ import annotations

import re

import pytest
import yaml

from deploy.tests.paper_lane_support import PIPELINES, ROOT, environment_values, read

RELEASE = PIPELINES / "release-stages.yml"
DEPLOY = PIPELINES / "templates" / "deploy-stage.yml"
ARM = PIPELINES / "templates" / "arm-deploy.yml"
VERIFY = PIPELINES / "templates" / "verify-images.yml"
RUN_JOB = PIPELINES / "templates" / "run-job.yml"
ENVIRONMENT = PIPELINES / "environment.yml"
README = PIPELINES / "README.md"
SIGNING_README = PIPELINES / "signing" / "README.md"

ALL = [RELEASE, DEPLOY, ARM, VERIFY, RUN_JOB, ENVIRONMENT]


def load(path):
    assert path.is_file(), f"missing {path.name}"
    return yaml.safe_load(read(path))


def flat(node) -> str:
    """Every string in a parsed file, joined, so that a check need not know the nesting."""
    if isinstance(node, dict):
        return "\n".join(flat(k) + "\n" + flat(v) for k, v in node.items())
    if isinstance(node, list):
        return "\n".join(flat(item) for item in node)
    return str(node)


def scripts_in_order(path) -> list[str]:
    """Each step's script text, in the order the steps run, for a template of steps or a stage."""
    found: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            for key in ("script", "bash"):
                if key in node:
                    found.append(str(node[key]))
            if isinstance(node.get("inputs"), dict) and "inlineScript" in node["inputs"]:
                found.append(str(node["inputs"]["inlineScript"]))
            if "template" in node:
                found.append(f"template:{node['template']}")
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(load(path))
    # `walk` visits a step's own keys before descending, which keeps document order.
    seen: list[str] = []
    for item in found:
        if item not in seen:
            seen.append(item)
    return seen


def index_of(parts: list[str], needle: str) -> int:
    for position, text in enumerate(parts):
        if needle in text:
            return position
    raise AssertionError(f"no step mentions {needle!r}")


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_every_pipeline_file_is_valid_yaml_with_no_tab(path):
    text = read(path)
    assert "\t" not in text
    assert load(path) is not None


@pytest.mark.parametrize(
    "path",
    ALL + [README, SIGNING_README, PIPELINES / "scripts" / "pipeline_support.py"],
    ids=lambda p: p.name,
)
def test_no_pipeline_file_holds_an_identifier_a_secret_or_a_stored_credential(path):
    text = read(path)
    assert environment_values(text) == [], path.name
    lowered = text.lower()
    for forbidden in (
        "clientsecret",
        "client_secret",
        "servicePrincipalKey".lower(),
        "cosign_password",
        "cosign.key",
        "generate-key-pair",
        "--password",
        "system.accesstoken",
        "az keyvault key download",
        "az keyvault secret show",
        "az keyvault key show --query key",
        "addspntoenvironment",
        "docker login -p",
    ):
        assert forbidden not in lowered, f"{path.name}: {forbidden}"


ROOT_PIPELINE = ROOT / "azure-pipelines.yml"


def test_the_root_pipeline_includes_the_release_stages_only_behind_a_switch_that_is_off():
    root = load(ROOT_PIPELINE)
    parameters = {item["name"]: item for item in root["parameters"]}
    assert (
        parameters["releaseStages"]["type"] == "boolean"
        and parameters["releaseStages"]["default"] is False
    )
    for name in (
        "developmentConnection",
        "testConnection",
        "productionConnection",
        "developmentVariableGroup",
        "testVariableGroup",
        "productionVariableGroup",
    ):
        assert parameters[name]["type"] == "string" and str(parameters[name]["default"]).startswith(
            "named-by-the-platform-team"
        ), name
    last = root["stages"][-1]
    assert list(last) == ["${{ if eq(parameters.releaseStages, true) }}"], (
        "the include is the last stage and is conditional"
    )
    include = last["${{ if eq(parameters.releaseStages, true) }}"]
    assert len(include) == 1 and include[0]["template"] == "pipelines/release-stages.yml"
    passed = include[0]["parameters"]
    assert passed["agentPool"] == "${{ parameters.agentPool }}"
    for name in (
        "developmentConnection",
        "testConnection",
        "productionConnection",
        "developmentVariableGroup",
        "testVariableGroup",
        "productionVariableGroup",
    ):
        assert passed[name] == "${{ parameters." + name + " }}"
    assert "template: pipelines/release-stages.yml" in read(README), "and the line is written down"


def test_wiring_the_include_leaves_the_gate_and_its_token_boundary_as_they_were():
    root = load(ROOT_PIPELINE)
    text = read(ROOT_PIPELINE)
    names = [stage["stage"] for stage in root["stages"] if "stage" in stage]
    assert names == ["Gate", "ImageCheck"], "no stage of lane 6B was added, removed or renamed"
    assert root["variables"] == {"imageCheck": True, "gatePort": 8787}
    assert root["pool"] == {"name": "${{ parameters.agentPool }}"}
    assert root["trigger"] == {"branches": {"include": ["*"]}} and root["pr"] == {
        "branches": {"include": ["*"]}
    }
    # The build service's token is held by one step, the lookup, and by nothing the include adds.
    assert text.count("System.AccessToken") == 1 and text.count("SYSTEM_ACCESSTOKEN") == 1
    before_include = text.split("${{ if eq(parameters.releaseStages, true) }}")[0]
    assert "System.AccessToken" in before_include
    after_include = text.split("${{ if eq(parameters.releaseStages, true) }}")[1]
    assert "AccessToken" not in after_include and "token" not in after_include.lower()
    gate = next(stage for stage in root["stages"] if stage.get("stage") == "Gate")
    assert "dependsOn" not in gate and "condition" not in gate


# ---- The stages and their order (07 section 10) -------------------------------------------------------


def stage_names(path) -> list[str]:
    data = load(path)
    names: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            if "stage" in node:
                names.append(node["stage"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return names


def test_release_stages_are_build_scan_sign_push_then_development_test_and_production_and_packages():
    names = stage_names(RELEASE)
    for stage in ("Storage", "BuildScanSignPush", "PublishPackages"):
        assert stage in names, stage
    text = read(RELEASE)
    assert text.count("template: templates/deploy-stage.yml") == 3
    for stage in ("DeployDevelopment", "DeployTest", "DeployProduction"):
        assert f"stageName: {stage}" in text, stage
    assert (
        "dependsOn: BuildScanSignPush" in text
        or "dependsOn: [BuildScanSignPush" in text
        or "- BuildScanSignPush" in text
    )


def test_test_depends_on_development_and_production_on_test_and_each_waits_on_a_named_approval():
    text = read(RELEASE)
    test_block = text.split("stageName: DeployTest")[1].split("template:")[0]
    production_block = text.split("stageName: DeployProduction")[1]
    assert "DeployDevelopment" in test_block
    assert "DeployTest" in production_block
    deploy = load(DEPLOY)
    job = deploy["stages"][0]["jobs"][0]
    assert "deployment" in job and "environment" in job, (
        "an approval is a check on the pipeline's environment"
    )
    assert job["environment"] == "${{ parameters.environmentName }}"
    assert "copyFromDevelopment" in read(DEPLOY)


def test_development_deploys_with_no_manual_step_and_the_others_copy_by_digest_first():
    text = read(RELEASE)
    dev = text.split("stageName: DeployDevelopment")[1].split("template:")[0]
    assert "copyFromDevelopment: false" in dev
    assert "copyFromDevelopment: true" in text.split("stageName: DeployTest")[1]
    assert "copyFromDevelopment: true" in text.split("stageName: DeployProduction")[1]


def test_storage_is_opt_in_and_the_gate_stage_is_never_repeated_here():
    text = read(RELEASE)
    assert re.search(r"name: enableStorageStage\s+type: boolean\s+default: false", text)
    assert "uv sync --frozen --all-packages --extra postgres --group dev" in text
    assert ".venv/bin/python pipelines/scripts/storage_check.py" in text
    assert "stage: Gate" not in text and "gate.sh" not in text, "lane 6B owns the gate stage"


# ---- Build, scan, sign, push --------------------------------------------------------------------------


def test_build_check_inventory_scan_push_sign_verify_run_in_that_order_in_one_job():
    parts = scripts_in_order(RELEASE)
    order = [
        "build_release_image.sh",  # the production target, built once and qualified (PC-13)
        "cyclonedx",  # a component list, of the qualified image
        "--exit-code 1",  # the scan blocks
        "push_release_image.sh",  # tag from the qualified id, push, read back the manifest digest
        "cosign sign",  # the registry digest, not the local id
        "template:templates/verify-images.yml",  # which runs `cosign verify` against the committed public key
    ]
    positions = [index_of(parts, needle) for needle in order]
    assert positions == sorted(positions), dict(zip(order, positions, strict=True))
    scans = [part for part in parts if "--severity" in part]
    assert any("trivy image" in part for part in scans) and any(
        "trivy fs" in part for part in scans
    ), "images and lock files"
    for part in scans:
        assert "--severity HIGH,CRITICAL" in part and "--ignore-unfixed" in part, part
        assert "--exit-code 1" in part, "a scan that cannot fail the run is not a block"


def test_images_are_pushed_by_digest_and_recorded_by_digest_and_nothing_is_deployed_by_tag():
    text = (
        read(RELEASE)
        + read(DEPLOY)
        + read(ARM)
        + read(PIPELINES / "scripts" / "push_release_image.sh")
    )
    assert "RepoDigests" in text
    assert "images.json" in text
    assert ":latest" not in text.lower()
    assert "check-images" in read(DEPLOY), "every deployment refuses a tag before it deploys"


def test_the_signing_key_is_used_in_a_key_vault_and_never_read_and_only_sign_and_push_holds_its_address():
    assert "azurekms://" in read(RELEASE)
    for path in (DEPLOY, ARM, VERIFY, RUN_JOB, ENVIRONMENT):
        text = read(path)
        assert (
            "azurekms" not in text and "SIGNING_KEY" not in text and "SIGNING_VAULT" not in text
        ), f"{path.name}: a deployment needs no path to the vault"
    assert "cosign sign " in read(RELEASE)
    assert "--key" in read(VERIFY) and "pipelines/signing/" in read(VERIFY), (
        "a deployment checks against the public half in the repository"
    )


def test_verification_tries_every_committed_public_key_and_fails_when_none_verifies_or_none_exists():
    script = "\n".join(scripts_in_order(VERIFY))
    assert "pipelines/signing/*.pub" in script
    assert re.search(r"no public key[^\n]*\n\s*exit 1", script, re.IGNORECASE), (
        "the missing-key message is followed by a stop"
    )
    assert re.search(r"does not verify[^\n]*\n\s*exit 1", script), (
        "so is a signature that does not verify"
    )
    assert "cosign verify" in script


def test_the_component_list_and_the_certified_output_are_kept_with_the_run():
    text = read(RELEASE)
    assert "PublishPipelineArtifact@1" in text
    assert "artifact: release" in text


# ---- Deploying ------------------------------------------------------------------------------------------


def test_each_deployment_verifies_previews_and_guards_before_it_changes_anything():
    parts = scripts_in_order(DEPLOY)
    order = ["check-images", "template:verify-images.yml", "template:arm-deploy.yml"]
    positions = [index_of(parts, needle) for needle in order]
    assert positions == sorted(positions), dict(zip(order, positions, strict=True))
    arm = "\n".join(scripts_in_order(ARM))
    assert arm.index("what-if") < arm.index("what-if-guard") < arm.index("deployment group create")
    assert "mode: preview" in read(DEPLOY) and "mode: deploy" in read(DEPLOY)


def test_a_deployment_runs_its_jobs_before_it_starts_a_service_and_the_key_ring_comes_first_of_the_first_run():
    text = read(DEPLOY)
    jobs_at = text.index("phase: jobs")
    services_at = text.index("phase: services")
    assert jobs_at < services_at
    between = text[jobs_at:services_at]
    assert "rotate-key" in between and "migrate" in between
    assert between.index("rotate-key") < between.index("migrate"), (
        "the key ring exists before the schema is migrated"
    )
    assert "createKeyRing" in between, (
        "rotate-key runs on the very first run only, so that no person ever sees a key"
    )
    assert re.search(r"name: createKeyRing\s+type: boolean\s+default: false", read(RELEASE))
    assert text.rindex("pipeline_support.py smoke") > services_at, (
        "the smoke check follows the services"
    )


def test_the_arm_step_stops_on_a_change_outside_the_group_and_builds_its_parameters_from_the_environments_file():
    text = read(ARM)
    assert "what-if-guard" in text and "--resource-group" in text and "--allowed-group" in text
    assert (
        "pipeline_support.py parameters" in text
        and "--environment-file" in text
        and "deploy/platform/parameters/" in text
    )
    assert "--set phase=" in text and "--set images=@" in text
    assert "az deployment group create" in text
    assert "--mode Incremental" in text
    assert "--no-pretty-print" in text, "the preview is read as data"


def test_jobs_are_started_by_the_pipeline_one_at_a_time_and_waited_for():
    text = read(RUN_JOB)
    assert "az containerapp job start" in text and "az containerapp job execution show" in text
    assert "Succeeded" in text and "exit 1" in text and "timeout" in text.lower()


def test_the_smoke_check_signs_in_as_the_pipeline_itself_and_creates_nothing():
    text = read(DEPLOY)
    assert "pipeline_support.py smoke" in text
    assert "--audience" in text and "--base-url" in text
    assert "azureSubscription: ${{ parameters.connection }}" in text
    assert "curl" not in text.lower(), "no token is ever placed on a command line"


def test_rehearsal_applications_are_written_and_left_switched_off_in_development():
    text = read(RELEASE)
    assert re.search(
        r"name: developmentHasRehearsalApplications\s+type: boolean\s+default: false", text
    )
    deploy = read(DEPLOY)
    assert "runRehearsals" in deploy
    assert "eq(parameters.runRehearsals, true)" in deploy
    assert "ID-16" in deploy


def test_rolling_back_is_deploying_the_previous_digests():
    assert re.search(r"name: useImagesFromBuild\s+type: string\s+default: ''", read(RELEASE))
    deploy = read(DEPLOY)
    assert "DownloadPipelineArtifact@2" in deploy and "buildType: specific" in deploy
    assert "buildId: ${{ parameters.useImagesFromBuild }}" in deploy


def test_test_and_production_copy_by_digest_with_the_signature_and_check_it_in_their_own_registry():
    deploy = read(DEPLOY)
    parts = scripts_in_order(DEPLOY)
    assert "cosign copy" in deploy
    assert index_of(parts, "cosign copy") < index_of(parts, "template:verify-images.yml")
    assert "eq(parameters.copyFromDevelopment, true)" in deploy


# ---- Service connections, pool, variables ---------------------------------------------------------------


def test_every_azure_step_uses_a_service_connection_passed_in_never_a_name_written_here():
    for path in ALL:
        matches = re.findall(r"azureSubscription:\s*(.+)", read(path))
        for value in matches:
            assert value.strip().startswith("${{ parameters.") and value.strip().endswith("}}"), (
                f"{path.name}: {value}"
            )
    assert sum(len(re.findall(r"azureSubscription:", read(path))) for path in ALL) >= 7, (
        "the Azure steps were found"
    )


def test_the_pool_is_the_customers_managed_pool_named_by_a_parameter():
    for path in (RELEASE, DEPLOY, ENVIRONMENT):
        text = read(path)
        assert "name: ${{ parameters.agentPool }}" in text or "pool:" not in text, path.name


def test_every_variable_the_steps_read_is_listed_in_the_readme_with_where_it_comes_from():
    readme = read(README)
    predefined = {
        "Build.SourceVersion",
        "Build.BuildId",
        "Build.SourceBranch",
        "Build.ArtifactStagingDirectory",
        "Agent.TempDirectory",
        "Pipeline.Workspace",
        "System.DefaultWorkingDirectory",
        "Build.Repository.Name",
        "Build.DefinitionName",
        "gatePort",
        "Build.SourcesDirectory",
        "Build.BuildNumber",
        "System.TeamProjectId",
        "System.DefinitionId",
    }
    used: set[str] = set()
    for path in ALL:
        used |= set(re.findall(r"\$\(([A-Za-z_][A-Za-z0-9_.]*)\)", read(path)))
    unlisted = sorted(name for name in used - predefined if f"`{name}`" not in readme)
    assert not unlisted, f"variables the README does not list: {unlisted}"


def test_the_environment_pipeline_runs_pass_one_only_and_after_an_approval_for_test_and_production():
    text = read(ENVIRONMENT)
    data = load(ENVIRONMENT)
    assert data["trigger"] == "none" and data["pr"] == "none"
    assert "foundation.bicep" in text and "access.bicep" not in text, (
        "pass 2 is never run by a pipeline identity of the program's"
    )
    assert "environment: ${{ parameters.environmentName }}" in text
    assert "what-if-guard" in text or "arm-deploy.yml" in text


# ---- Packages (SD-10) ---------------------------------------------------------------------------------------


def test_packages_go_out_on_a_release_tag_only_with_a_checksum_and_a_signed_provenance_record():
    text = read(RELEASE)
    block = text.split("stage: PublishPackages")[1]
    assert "refs/tags/v" in block
    for needed in (
        "provenance",
        "cosign sign-blob",
        "sha256",
        "TwineAuthenticate@1",
        "npmAuthenticate@0",
    ):
        assert needed in block, needed
    assert "workflow-studio-sdk" in block and "@workflow-studio/client" in block, (
        "the names lane 7A gave them"
    )
    assert re.search(r"name: feedName\s+type: string\s+default: ''", text), (
        "no feed yet: the packages stay as files of the run"
    )
    assert "pypi.org" not in text and "registry.npmjs.org" not in text, (
        "nothing goes to a public index"
    )


def test_the_public_half_of_the_signing_key_is_committed_beside_the_old_one_and_the_rule_is_written():
    text = read(SIGNING_README)
    assert ".pub" in text and "beside" in text.lower() and "never" in text.lower()
    assert not list((PIPELINES / "signing").glob("*.pub")), (
        "no key exists yet, so none is written here"
    )
    assert not list(ROOT.glob("pipelines/**/*.pem")) and not list(ROOT.glob("pipelines/**/*.key"))
