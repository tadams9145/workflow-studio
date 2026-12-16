"""PC-13 and PC-16 in the release pipeline: the promotable image is the Dockerfile's explicit
`production` target, built once, qualified once in its originating stage, and carried by digest
through development, test and production.

Read as text. None of it has run against a registry or a hosted agent. The dry run of the two
scripts with synthetic artifacts is `pipelines/scripts/dry_run_release_build.py`, run by hand,
because the test suite's guard forbids child processes. 7H owns the `production` target and
`scripts/check_production_image.py`; the command shape here is the agreed one.
"""

from __future__ import annotations

import json
import re

import yaml

from deploy.tests.paper_lane_support import PIPELINES, ROOT, read

RELEASE = PIPELINES / "release-stages.yml"
DEPLOY = PIPELINES / "templates" / "deploy-stage.yml"
BUILD = PIPELINES / "scripts" / "build_release_image.sh"
PUSH = PIPELINES / "scripts" / "push_release_image.sh"
DRY_RUN = PIPELINES / "scripts" / "dry_run_release_build.py"
ROOT_PIPELINE = ROOT / "azure-pipelines.yml"


def shell(path) -> str:
    """A script without its comment lines, so that a comment never satisfies a check."""
    assert path.is_file(), f"missing {path.name}"
    return "\n".join(line for line in read(path).splitlines() if not line.lstrip().startswith("#"))


def slots() -> list[dict]:
    parameters = {item["name"]: item for item in yaml.safe_load(read(RELEASE))["parameters"]}
    return parameters["imageSlots"]["default"]


# ---- One build, of the production target -----------------------------------------------------------


def test_every_promotable_slot_names_the_production_target_explicitly():
    found = slots()
    assert [slot["name"] for slot in found] == ["studio"]
    for slot in found:
        assert slot["target"] == "production", slot["name"]


def test_the_release_job_builds_each_slot_with_the_build_script_and_nowhere_else():
    text = shell(RELEASE)
    assert text.count("bash pipelines/scripts/build_release_image.sh") == 1, (
        "one build step, repeated for each slot"
    )
    assert "docker build" not in text, "the build is in the script, where it can be read and tried"
    assert "gate_image_check.sh" not in text, (
        "the default image's check is the gate's, not the release's"
    )
    assert "--target ${{ image.target }}" in text or "${{ image.target }}" in text


def test_the_build_script_builds_once_by_the_agreed_command_and_never_pulls():
    code = shell(BUILD)
    assert code.count("docker build") == 2, (
        "the default command, and the verified offline one: two branches of one if"
    )
    assert re.search(
        r"docker build --pull=false --target production --iidfile \"\$iidfile\" -f \"\$dockerfile\" \"\$context\"",
        code,
    )
    assert "--no-cache" not in code
    assert "docker buildx" not in code, (
        "single platform: the id is one local image's (see the limits in pipelines/README.md)"
    )


def test_the_target_cannot_be_chosen_by_the_caller():
    code = shell(BUILD)
    assert "--target)" not in code and "--target " not in code.replace("--target production", "")
    assert "production" in code


def test_the_id_is_checked_in_form_before_it_reaches_the_checker_and_the_checker_is_the_agreed_one():
    code = shell(BUILD)
    form = code.index("check-image-id")
    checker = code.index('python3 scripts/check_production_image.py --image-id "$(cat "$iidfile")"')
    marker = code.index(".qualified")
    assert code.index("docker build") < form < checker < marker, (
        "the marker is written last, after the checker passed"
    )
    assert "set -euo pipefail" in code


def test_a_marker_or_id_from_an_earlier_run_is_removed_before_anything_is_built():
    code = shell(BUILD)
    assert code.index('rm -f "$ids_dir/$name".*') < code.index("docker build")


def test_the_qualified_marker_is_written_only_after_the_checker_and_holds_the_id():
    code = shell(BUILD)
    assert re.search(r"cp \"\$iidfile\" \"\$ids_dir/\$name\.qualified\"", code) or re.search(
        r"\"\$ids_dir/\$name\.qualified\"", code
    )
    assert code.count(".qualified") == 1


# ---- Scan and list the image that was qualified -----------------------------------------------------------


def test_the_component_list_and_the_scan_take_the_qualified_local_id_not_a_tag():
    text = read(RELEASE)
    trivy = [line for line in text.splitlines() if "trivy image" in line]
    assert len(trivy) == 2
    for line in trivy:
        assert "release/" not in line and "$(Build.SourceVersion)" not in line, line
    assert (
        text.count('"$(cat "$(Agent.TempDirectory)/release-ids/${{ image.name }}.qualified")"') == 2
    )


# ---- Push by the verified id, bind the digest ---------------------------------------------------------------


def test_the_push_script_requires_the_qualified_marker_to_equal_the_built_id():
    code = shell(PUSH)
    assert ".qualified" in code and ".iid" in code
    assert '[ "$(cat "$ids_dir/$name.qualified")" = "$id" ] || {' in code
    assert code.index('[ "$(cat "$ids_dir/$name.qualified")" = "$id" ]') < code.index(
        "docker tag"
    ), "checked before anything is tagged"
    assert "exit 1" in code


def test_the_push_script_tags_from_the_id_and_checks_the_tag_still_resolves_to_it_before_pushing():
    code = shell(PUSH)
    tag = code.index('docker tag "$id"')
    resolve = code.index("docker image inspect --format '{{.Id}}'")
    push = code.index("docker push")
    assert tag < resolve < push
    assert code.count("docker push") == 1 and "docker build" not in code


def test_the_pushed_digest_is_read_by_repository_not_by_position_and_must_be_exactly_one():
    code = shell(PUSH)
    assert "index 0" not in code and ".RepoDigests 0" not in code
    assert "range .RepoDigests" in code
    assert 'grep -F "$remote@sha256:"' in code
    assert "wc -l" in code or "!= 1" in code


def test_the_id_and_the_digest_are_recorded_as_two_values_and_never_compared_for_equality():
    code = shell(PUSH)
    assert "record-binding" in code
    assert '"$id" = "$digest"' not in code and '"$digest" = "$id"' not in code


def test_the_release_signs_the_registry_digest_the_push_script_wrote_and_records_that_reference():
    text = shell(RELEASE)
    assert text.count("cosign sign --yes") == 1, "the image digest"
    assert text.count("cosign sign-blob") == 1, "and the packages' provenance record"
    assert '"$(cat "$(Agent.TempDirectory)/release-ids/${{ image.name }}.pushed")"' in text
    assert "docker push" not in text and "docker tag" not in text and "RepoDigests" not in text


def test_the_bindings_are_checked_against_the_images_and_the_commit_before_they_are_published():
    text = read(RELEASE)
    publish = text.index("artifact: release")
    check = text.index("check-bindings")
    assert check < publish
    assert "bindings.json" in text


# ---- Promotion: no rebuild, no second qualification, the binding travels ----------------------------------------


def test_the_deploy_stages_never_build_and_never_run_the_images_check_or_the_default_images_check():
    for path in (
        DEPLOY,
        PIPELINES / "templates" / "arm-deploy.yml",
        PIPELINES / "templates" / "verify-images.yml",
        PIPELINES / "environment.yml",
    ):
        text = read(path)
        for forbidden in (
            "docker build",
            "--target",
            "check_production_image",
            "gate_image_check",
            "--iidfile",
            "docker push",
        ):
            assert forbidden not in text, f"{path.name}: {forbidden}"


def test_every_deployment_checks_the_bindings_after_the_commit_and_before_it_copies_or_deploys():
    text = read(DEPLOY)
    order = [
        "check-images",
        "check-commit",
        "check-bindings",
        "cosign copy",
        "template: verify-images.yml",
        "template: arm-deploy.yml",
    ]
    positions = [text.index(item) for item in order]
    assert positions == sorted(positions), dict(zip(order, positions, strict=True))
    assert (
        "$(Pipeline.Workspace)/rollback/bindings.json" in text
        and "$(Pipeline.Workspace)/release/bindings.json" in text
    )


def test_a_copy_to_another_registry_is_verified_in_that_registry_by_the_same_digest():
    text = read(DEPLOY)
    assert "cosign copy" in text
    assert text.index("cosign copy") < text.index("template: verify-images.yml")
    assert "--key" in read(PIPELINES / "templates" / "verify-images.yml")


# ---- The historical local and sandbox path stays distinct --------------------------------------------------------------


def test_the_root_pipelines_image_check_still_builds_the_default_image_for_the_sandbox_and_testers():
    root = yaml.safe_load(read(ROOT_PIPELINE))
    stage = next(item for item in root["stages"] if item.get("stage") == "ImageCheck")
    steps = stage["jobs"][0]["steps"]
    commands = " ".join(str(step.get("bash", "")) for step in steps)
    assert "scripts/gate_image_check.sh" in commands
    for forbidden in (
        "--target",
        "production",
        "build_release_image",
        "check_production_image",
        "--iidfile",
    ):
        assert forbidden not in commands, forbidden
    assert "--target" not in read(ROOT / "scripts" / "gate_image_check.sh"), (
        "6B's check builds the default target"
    )
    assert "pipelines/release-stages.yml" in read(ROOT_PIPELINE), (
        "and the release stages remain behind their own switch"
    )


def test_the_two_paths_are_named_apart_in_the_operator_wording():
    readme = read(PIPELINES / "README.md")
    assert "## The promotable image and the sandbox image" in readme
    section = readme.split("## The promotable image and the sandbox image", 1)[1].split("\n## ", 1)[
        0
    ]
    for needed in (
        "production",
        "gate_image_check.sh",
        "sandbox",
        "tester",
        "one build",
        "image id",
        "manifest digest",
        "never equal by rule",
    ):
        assert needed.lower() in section.lower(), needed


# ---- The dry run is the evidence the tests cannot give -------------------------------------------------------------------


def test_the_dry_run_exists_uses_only_stand_ins_and_names_what_it_cannot_prove():
    text = read(DRY_RUN)
    for needed in ("check_production_image.py", "synthetic", "stand-in", "NOT PROVED"):
        assert needed in text, needed
    for forbidden in ("az ", "docker login", "azurecr", "http://", "https://"):
        assert forbidden not in text.replace("https://schema", ""), forbidden


# ---- The platform: what the image was actually built for, and what it is promoted to ----------------------------


def test_the_release_names_one_target_platform_and_passes_it_to_both_scripts_and_the_check():
    text = shell(RELEASE)
    parameters = {item["name"]: item for item in yaml.safe_load(read(RELEASE))["parameters"]}
    assert parameters["targetPlatform"]["default"] == "linux/amd64"
    assert parameters["targetPlatform"]["values"] == ["linux/amd64", "linux/arm64"]
    assert text.count("--platform ${{ parameters.targetPlatform }}") >= 3, (
        "build, push and the release's own bindings check"
    )
    assert text.count("targetPlatform: ${{ parameters.targetPlatform }}") == 3, (
        "development, test and production"
    )


def test_the_build_script_records_the_platform_docker_reports_and_stops_on_a_mismatch_before_the_checker():
    code = shell(BUILD)
    assert "--platform)" in code and "linux/amd64 | linux/arm64) ;;" in code
    assert "docker image inspect --format '{{.Os}}/{{.Architecture}}'" in code
    order = [
        code.index("docker build"),
        code.index("check-image-id"),
        code.index("check-platform"),
        code.index('[ "$platform" = "$target_platform" ]'),
        code.index("check_production_image.py"),
    ]
    assert order == sorted(order), order
    assert "--platform " not in build_script_calls()[1], (
        "the default command is not given a platform: an image of another platform is refused, not cross-built"
    )
    assert '--platform "$target_platform"' in build_script_calls()[0], (
        "the verified offline mode names it, and what Docker reports must still equal it"
    )


def test_the_push_script_checks_the_platform_of_the_marker_and_of_the_tag_and_binds_it():
    code = shell(PUSH)
    assert "--platform)" in code
    assert code.count("{{.Os}}/{{.Architecture}}") == 1 and ".platform" in code
    assert '[ "$(cat "$ids_dir/$name.platform")" = "$platform" ]' in code
    assert (
        code.index("docker tag")
        < code.index("{{.Os}}/{{.Architecture}}")
        < code.index("docker push")
    )
    assert '--platform "$platform"' in code and "record-binding" in code


def test_every_deployment_requires_the_binding_to_be_for_its_platform_and_none_builds_for_it():
    text = read(DEPLOY)
    assert "name: targetPlatform" in text
    assert "--platform ${{ parameters.targetPlatform }}" in text
    for forbidden in ("--platform linux", "buildx", "qemu"):
        assert forbidden not in text


def test_no_receipt_from_another_build_has_anywhere_to_go():
    """A smoke receipt made on a workstation for another architecture is evidence for that image
    only. The only qualification the promotable artifact has is the checker's run on its own
    local id in the job that built it, and nothing here reads a receipt, a report or a file from
    elsewhere as a qualification."""
    for path in (BUILD, PUSH):
        code = shell(path)
        assert (
            "receipt" not in code.lower()
            and "--report" not in code
            and "curl" not in code
            and "scp " not in code
        )
    helper = read(PIPELINES / "scripts" / "pipeline_support.py")
    assert '"qualified": True' in helper and "receipt" not in helper.lower().replace("receipts", "")


# ---- The trusted offline build (7H's verified mode) and what a caller can and cannot add ------------------------------

DEFAULT_COMMAND = (
    'docker build --pull=false --target production --iidfile "$iidfile" -f "$dockerfile" "$context"'
)
OFFLINE_COMMAND = (
    'docker build --pull=false --network none --platform "$target_platform" '
    '--build-context "offline-cache=$offline_cache" '
    '--build-arg "STUDIO_PYTHON_BASE=$python_base" --build-arg "STUDIO_UV_BASE=$uv_base" '
    '--build-arg "STUDIO_UI_PLATFORM=$ui_platform" '
    '--target production --iidfile "$iidfile" -f "$dockerfile" "$context"'
)


def build_script_calls() -> list[str]:
    code = shell(BUILD)
    return [line.strip() for line in code.splitlines() if line.strip().startswith("docker build")]


def test_the_default_invocation_is_exactly_the_agreed_command_and_the_offline_one_is_exactly_the_verified_mode():
    assert build_script_calls() == [OFFLINE_COMMAND, DEFAULT_COMMAND]


def test_the_default_branch_carries_no_network_platform_context_or_build_argument():
    default = build_script_calls()[1]
    for forbidden in (
        "--network",
        "--platform",
        "--build-context",
        "--build-arg",
        "--no-cache",
        "--secret",
        "--ssh",
        "--output",
        "--load",
        "--push",
    ):
        assert forbidden not in default, forbidden


def test_the_offline_branch_runs_only_when_a_cache_was_given_and_never_otherwise():
    code = shell(BUILD)
    assert (
        f'if [ -n "$offline_cache" ]; then\n  {OFFLINE_COMMAND}\nelse\n  {DEFAULT_COMMAND}\nfi'
        in code
    )


def test_a_caller_can_pass_only_the_listed_options_and_nothing_reaches_docker_unvalidated():
    code = shell(BUILD)
    options = set(re.findall(r"^\s+(--[a-z-]+)\) ", code, re.MULTILINE))
    assert options == {
        "--name",
        "--dockerfile",
        "--context",
        "--ids-dir",
        "--platform",
        "--offline-cache",
        "--ui-platform",
    }
    for forbidden in (
        '"$@"',
        "$*",
        "eval ",
        "bash -c",
        "sh -c",
        "$extra",
        "$DOCKER_",
        "DOCKER_BUILD",
        "BUILDKIT_",
    ):
        assert forbidden not in code, forbidden
    assert code.count('"$') > 0 and "docker build $" not in code


def test_the_offline_inputs_are_validated_by_the_helper_before_docker_and_the_pins_come_from_the_repository():
    code = shell(BUILD)
    check = code.index("pipeline_support.py offline-inputs")
    assert check < code.index(OFFLINE_COMMAND)
    assert "python3 pipelines/scripts/pipeline_support.py base-pin --name pythonBase" in code
    assert "python3 pipelines/scripts/pipeline_support.py base-pin --name uvBase" in code
    assert "--python-base" not in code and "--uv-base" not in code, "a pin is not an option"


def test_the_cache_and_the_ui_platform_come_together_or_not_at_all():
    code = shell(BUILD)
    refusal = re.search(
        r"echo \"Stop: the offline cache and its UI platform go together\" >&2; exit 2", code
    )
    assert refusal, "given one without the other, the script stops before docker"
    assert code.index(refusal.group(0)) < code.index(OFFLINE_COMMAND)


def test_the_platform_check_and_the_checker_follow_the_offline_build_exactly_as_the_default_one():
    code = shell(BUILD)
    offline_at = code.index(OFFLINE_COMMAND)
    for later in (
        "check-image-id",
        "check-platform",
        'python3 scripts/check_production_image.py --image-id "$(cat "$iidfile")"',
        ".qualified",
    ):
        assert code.index(later, offline_at) > offline_at, later
    assert code.count("python3 scripts/check_production_image.py") == 1, (
        "one checker call serves both branches"
    )


def test_the_pins_file_holds_exactly_the_two_digest_pinned_bases_and_nothing_a_caller_supplies():
    import json

    pins = json.loads(read(PIPELINES / "base-image-pins.json"))
    assert set(pins) == {"format", "comment", "pythonBase", "uvBase"}
    assert pins["pythonBase"].endswith(
        "@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2"
    )
    assert pins["uvBase"].endswith(
        "@sha256:440fd6477af86a2f1b38080c539f1672cd22acb1b1a47e321dba5158ab08864d"
    )


def test_the_release_hands_the_cache_to_the_script_as_environment_never_inside_the_script_text():
    text = read(RELEASE)
    parameters = {item["name"]: item for item in yaml.safe_load(text)["parameters"]}
    for name in ("offlineCache", "uiPlatform"):
        assert parameters[name]["type"] == "string" and parameters[name]["default"] == ""
    code = shell(RELEASE)
    assert (
        "OFFLINE_CACHE: ${{ parameters.offlineCache }}" in code
        and "UI_PLATFORM: ${{ parameters.uiPlatform }}" in code
    )
    for line in code.splitlines():
        if "build_release_image.sh" in line or line.strip().startswith("--"):
            assert "parameters.offlineCache" not in line and "parameters.uiPlatform" not in line
    assert '--offline-cache "$OFFLINE_CACHE"' in code and '--ui-platform "$UI_PLATFORM"' in code
    assert 'if [ -n "$OFFLINE_CACHE" ]; then' in code


# ---- The local image id is an opaque identifier, not a config digest ----------------------------------------------------


def test_nothing_equates_the_local_id_with_the_image_config_digest_and_the_containerd_case_is_named():
    for path in (
        BUILD,
        PUSH,
        PIPELINES / "scripts" / "pipeline_support.py",
        PIPELINES / "README.md",
        PIPELINES / "scripts" / "dry_run_release_build.py",
    ):
        text = read(path).lower()
        assert (
            "configuration digest)" not in text
            and "sha256 of the image's configuration" not in text
        ), path.name
        assert (
            "image's configuration digest;" not in text
            and "is the local image's configuration digest" not in text
        ), path.name
    readme = read(PIPELINES / "README.md")
    for needed in ("containerd", "OCI index digest", "platform manifest", "opaque"):
        assert needed in readme, needed
    assert "opaque" in read(BUILD).lower() and "opaque" in read(PUSH).lower()


# ---- Studio and the broker are one image; the mock source is not promoted --------------------------------------------------


def test_there_is_one_slot_and_one_build_for_the_one_artifact_studio_and_the_broker_share():
    assert [slot["name"] for slot in slots()] == ["studio"]
    code = shell(BUILD)
    assert re.search(r"case \"\$name\" in\n\s+studio\) ;;", code), (
        "only the studio image is built; the broker is that image"
    )
    assert code.count("broker") == 1, (
        "it appears once, in the refusal that says the broker is the studio image"
    )
    assert "06-SPECS.md section 4.3" in read(BUILD)


def test_every_deployment_hands_the_templates_the_broker_at_the_studio_digest_and_refuses_the_mock_in_production():
    text = read(DEPLOY)
    check = next(line for line in text.splitlines() if "pipeline_support.py check-images" in line)
    assert check.rstrip().endswith("--environment ${{ parameters.environmentKey }}"), (
        "the image check knows which environment it is for"
    )
    assert text.count("pipeline_support.py check-images") == 1
    assert "expand-images" in text and "deploy-images.json" in text
    assert (
        text.index("check-bindings")
        < text.index("expand-images")
        < text.index("template: arm-deploy.yml")
    )
    arm_uses = re.findall(r"imagesFile: (\S+)", text.split("template: arm-deploy.yml", 1)[1])
    assert arm_uses and all(
        use == "$(Agent.TempDirectory)/deploy-images.json" for use in arm_uses
    ), arm_uses


def test_the_copy_between_registries_moves_what_the_environment_may_deploy_once_and_the_mock_is_not_a_slot():
    text = read(DEPLOY)
    assert text.count("cosign copy") == 1
    copy_step = text[
        text.index("Copy the images and their signatures") : text.index(
            "template: verify-images.yml"
        )
    ]
    assert '"$(eligibleFile)"' in copy_step and "deploy-images" not in copy_step, (
        "the copy reads the environment's eligible record, in which the broker has no entry"
    )
    assert "mockSource" not in json.dumps(slots()), (
        "the mock is built by its own template, not by a slot"
    )
    assert "build_mock_source_image" not in shell(RELEASE), "the release's own steps never build it"


# ---- A source the inputs cannot supply stops the deployment before its preview ---------------------------------------


def test_the_applications_deployment_checks_its_sources_after_building_its_parameters_and_before_the_preview():
    text = read(PIPELINES / "templates" / "arm-deploy.yml")
    assert 'if [ "${{ parameters.section }}" = "applications" ]; then' in text, (
        "only the template that reads sources"
    )
    parameters = text.index("pipeline_support.py parameters")
    check = text.index("pipeline_support.py check-sources")
    preview = text.index("az deployment group what-if")
    assert parameters < check < preview
    assert (
        'profile="deploy/platform/parameters/${{ parameters.environmentKey }}.json"'
        in text[:parameters]
    )
    assert 'profile="$work/development.json"' in text[:parameters]
    assert '--environment-file "$profile"' in text[parameters:check]
    call = text[check : text.index("fi\n", check)]
    for needed in (
        '--environment-file "$profile"',
        "--environment ${{ parameters.environmentKey }}",
        '--identifiers "$work/identifiers.json"',
        '--images "$IMAGES_FILE"',
    ):
        assert needed in call, needed


def test_the_check_runs_in_preview_and_in_deploy_because_it_is_before_the_mode_is_read():
    text = read(PIPELINES / "templates" / "arm-deploy.yml")
    assert text.index("pipeline_support.py check-sources") < text.index('if [ "$MODE" = "deploy" ]')
