"""The mock source's own release slot (lane 8B with 9A's recipe): written, and switched off.

The mock is a different image from Studio and the broker, for development and test only. These
tests read the pipeline files as text and run the decision logic with synthetic values. Nothing
here builds an image, calls a registry, signs or deploys, and no local image id of a real build
appears: every id is a synthetic stand-in. The one dry run of the scripts, with a stand-in
`docker` and checker, is `pipelines/scripts/dry_run_release_build.py`, run by hand.
"""

from __future__ import annotations

import importlib.util
import json
import re

import pytest
import yaml

from deploy.tests.paper_lane_support import PIPELINES, PLATFORM, ROOT, read

SUPPORT = PIPELINES / "scripts" / "pipeline_support.py"
RELEASE = PIPELINES / "release-stages.yml"
DEPLOY = PIPELINES / "templates" / "deploy-stage.yml"
MOCK_TEMPLATE = PIPELINES / "templates" / "mock-source-image.yml"
BUILD_MOCK = PIPELINES / "scripts" / "build_mock_source_image.sh"
BUILD_STUDIO = PIPELINES / "scripts" / "build_release_image.sh"
PUSH = PIPELINES / "scripts" / "push_release_image.sh"
RECIPE = ROOT / "Dockerfile.mock-source"
STUDIO = "sha256:" + "a" * 64
MOCK = "sha256:" + "b" * 64
THIRD = "sha256:" + "c" * 64
STUDIO_ID = "sha256:" + "1" * 64
MOCK_ID = "sha256:" + "2" * 64
AMD = "linux/amd64"
COMMIT = "a" * 40
STUDIO_REF = f"studio@{STUDIO}"
MOCK_REF = f"workflow-studio-mock-source@{MOCK}"


@pytest.fixture(scope="module")
def support():
    spec = importlib.util.spec_from_file_location("pipeline_support", SUPPORT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def code(path) -> str:
    """A script or template without its comment lines, so that a comment never satisfies a check."""
    assert path.is_file(), f"missing {path.name}"
    return "\n".join(line for line in read(path).splitlines() if not line.lstrip().startswith("#"))


def release_parameters() -> dict:
    return {item["name"]: item for item in yaml.safe_load(read(RELEASE))["parameters"]}


def bindings(support, tmp_path, *names, studio_id=STUDIO_ID, mock_id=MOCK_ID):
    """A bindings file for the names given, in a folder of its own so that two calls never share one."""
    folder = tmp_path / "-".join(names) / str(len(list(tmp_path.glob("*"))))
    folder.mkdir(parents=True)
    path = folder / "bindings.json"
    for name in names:
        if name == "studio":
            support.record_binding(path, "studio", studio_id, STUDIO_REF, COMMIT, AMD)
        else:
            support.record_binding(path, "mockSource", mock_id, MOCK_REF, COMMIT, AMD)
    return json.loads(path.read_text())


# ---- Off: nothing here is switched on ---------------------------------------------------------------------------


def test_the_pipeline_switch_is_off_and_the_slot_list_is_still_studio_alone():
    parameters = release_parameters()
    assert (
        parameters["buildMockSource"]["type"] == "boolean"
        and parameters["buildMockSource"]["default"] is False
    )
    assert [slot["name"] for slot in parameters["imageSlots"]["default"]] == ["studio"]
    assert parameters["mockSourceWheels"]["default"] == ""
    root = read(ROOT / "azure-pipelines.yml")
    switches = {row["name"]: row for row in yaml.safe_load(root)["parameters"]}
    assert switches["developmentSyntheticPricing"]["default"] is False
    assert "buildMockSource: ${{ parameters.developmentSyntheticPricing }}" in root


def test_the_environment_switch_is_off_in_every_environment_and_no_source_is_declared_in_development_and_test():
    for environment in ("development", "test", "production"):
        file = json.loads(read(PLATFORM / "parameters" / f"{environment}.json"))
        assert file["shared"]["deployMockSource"] is False, environment
    for environment in ("development", "test"):
        assert (
            json.loads(read(PLATFORM / "parameters" / f"{environment}.json"))["applications"][
                "sources"
            ]
            == []
        )


def test_the_template_is_included_only_under_the_switch_and_only_in_the_build_job_before_the_record_of_images():
    text = code(RELEASE)
    assert text.count("templates/mock-source-image.yml") == 1
    include = text.index("template: templates/mock-source-image.yml")
    guard = text.rindex("${{ if eq(parameters.buildMockSource, true) }}", 0, include)
    assert include - guard < 200, "the include is directly under the switch"
    assert (
        text.index("Push the ${{ image.name }} image")
        < include
        < text.index("Record the images by digest")
    )
    assert (
        text.index("stage: BuildScanSignPush")
        < include
        < text.index("template: templates/deploy-stage.yml")
    )


# ---- The mock's own recipe, build and qualification ---------------------------------------------------------------


def test_the_script_builds_only_9as_recipe_target_and_context_and_none_can_be_passed():
    shell = code(BUILD_MOCK)
    assert (
        'dockerfile="Dockerfile.mock-source"' in shell
        and 'target="mock-source"' in shell
        and 'name="mockSource"' in shell
    )
    assert re.search(
        r'--ids-dir\) .*\n\s+--platform\) .*\n\s+--wheels\) .*\n\s+\*\) echo "Stop: unknown argument"',
        shell,
    )
    for forbidden in (
        "--target production",
        "--target)",
        "--dockerfile)",
        "--context)",
        "--name)",
        "--build-arg)",
        "eval ",
        "$@",
    ):
        assert forbidden not in shell, forbidden
    assert shell.count("docker build") == 2, (
        "the default and the recipe's offline mode, and nothing else"
    )
    assert RECIPE.is_file() and "AS mock-source" in read(RECIPE), (
        "the target the script names is in the recipe"
    )


def test_the_default_and_the_offline_commands_are_exactly_the_recipes_own():
    shell = code(BUILD_MOCK)
    assert (
        'docker build --pull=false --target "$target" --iidfile "$iidfile" -f "$dockerfile" .'
        in shell
    )
    assert (
        'docker build --pull=false --network none --platform "$target_platform" '
        '--build-context "mock_source_wheels=$wheels" --build-arg "MOCK_SOURCE_OFFLINE=1" '
        '--target "$target" --iidfile "$iidfile" -f "$dockerfile" .'
    ) in shell
    recipe = read(RECIPE)
    assert "FROM scratch AS mock_source_wheels" in recipe and "ARG MOCK_SOURCE_OFFLINE" in recipe, (
        "the names the offline mode passes are the recipe's"
    )
    assert shell.index('if [ -n "$wheels" ]; then\n  docker build') > shell.index("mock-wheels"), (
        "the folder is validated before Docker"
    )


def test_the_wheel_folder_is_validated_the_way_the_offline_cache_is_and_arrives_as_environment():
    shell = code(BUILD_MOCK)
    assert 'pipeline_support.py mock-wheels --path "$wheels"' in shell
    template = code(MOCK_TEMPLATE)
    assert "MOCK_SOURCE_WHEELS: ${{ parameters.wheels }}" in template
    assert '--wheels "$MOCK_SOURCE_WHEELS"' in template
    assert "${{ parameters.wheels }}" not in template.replace(
        "MOCK_SOURCE_WHEELS: ${{ parameters.wheels }}", ""
    )


def test_a_missing_checker_stops_the_script_before_it_builds_so_nothing_unqualified_can_be_pushed():
    shell = code(BUILD_MOCK)
    assert 'checker="scripts/check_mock_source_image.py"' in shell
    guard = shell.index('[ -f "$checker" ] || {')
    assert guard < shell.index("docker build") and "exit 1" in shell[guard : guard + 220]
    assert shell.count('[ -f "$checker" ]') == 1, "no second way past the check"


def test_the_marker_is_written_last_after_the_id_the_platform_and_the_checker_in_that_order():
    shell = code(BUILD_MOCK)
    order = [
        "check-image-id",
        "docker image inspect --format '{{.Os}}/{{.Architecture}}'",
        "check-platform",
        'python3 "$checker" --image-id "$(cat "$iidfile")"',
        'cp "$iidfile" "$ids_dir/$name.qualified"',
    ]
    positions = [shell.index(item) for item in order]
    assert positions == sorted(positions)
    assert 'rm -f "$ids_dir/$name".*' in shell and shell.index(
        'rm -f "$ids_dir/$name".*'
    ) < shell.index("docker build")
    assert shell.count(".qualified") == 1


def test_no_local_id_is_written_into_the_script_the_template_or_the_release():
    for path in (BUILD_MOCK, MOCK_TEMPLATE, RELEASE, DEPLOY, PUSH):
        assert not re.search(r"sha256:[0-9a-f]{12,}", read(path)), path.name


def test_the_studio_script_still_refuses_the_mock_and_the_two_scripts_share_no_marker():
    studio = code(BUILD_STUDIO)
    assert re.search(r"case \"\$name\" in\n\s+studio\) ;;", studio), (
        "the studio build is the studio's alone"
    )
    assert "mockSource" not in studio and "mock-source" not in studio
    assert 'name="mockSource"' in code(BUILD_MOCK) and 'name="studio"' not in code(BUILD_MOCK)


# ---- Scan, push by digest, bind, sign: development only ---------------------------------------------------------------


def test_the_template_scans_the_qualified_id_pushes_by_it_and_signs_the_digest_with_development_s_connection_only():
    template = code(MOCK_TEMPLATE)
    assert template.count("release-ids/mockSource.qualified") == 2, (
        "the component list and the scan read the marker"
    )
    for path in ("--exit-code 1", "--severity HIGH,CRITICAL", "--format cyclonedx"):
        assert path in template
    assert "push_release_image.sh" in template and "--name mockSource" in template
    assert 'pushed="$(cat "$(Agent.TempDirectory)/release-ids/mockSource.pushed")"' in template
    assert (
        'cosign sign --yes --key "azurekms://$(SIGNING_VAULT_NAME).vault.azure.net/$(SIGNING_KEY_NAME)" "$pushed"'
        in template
    )
    assert "azureSubscription: ${{ parameters.connection }}" in template
    for forbidden in (
        "production",
        "testConnection",
        "DEVELOPMENT_REGISTRY",
        "cosign copy",
        "docker push",
        "docker build",
        "az deployment",
    ):
        assert forbidden not in template, forbidden
    release = read(RELEASE)
    include = release[release.index("template: templates/mock-source-image.yml") :][:400]
    assert "connection: ${{ parameters.developmentConnection }}" in include
    assert "platform: ${{ parameters.targetPlatform }}" in include


def test_the_push_script_pushes_only_the_two_built_images_and_records_the_target_each_is_built_as():
    shell = code(PUSH)
    assert re.search(r"case \"\$name\" in\n\s+studio \| mockSource\) ;;", shell)
    assert "--target" not in shell, "the binding's target is the table's, never a caller's"


def test_the_binding_records_the_mock_s_own_target_and_studio_s_stays_production(support, tmp_path):
    data = bindings(support, tmp_path, "studio", "mockSource")
    assert data["images"]["studio"]["target"] == "production"
    assert data["images"]["mockSource"] == {
        "imageId": MOCK_ID,
        "reference": MOCK_REF,
        "platform": AMD,
        "target": "mock-source",
        "qualified": True,
    }
    images = {"studio": STUDIO_REF, "mockSource": MOCK_REF}
    assert support.binding_problems(data, images, COMMIT, AMD) == []


# ---- Missing or mismatched bindings fail closed ------------------------------------------------------------------------


def test_a_mock_in_the_release_with_no_binding_and_a_binding_with_no_mock_are_both_refused(
    support, tmp_path
):
    only_studio = bindings(support, tmp_path, "studio")
    assert support.binding_problems(
        only_studio, {"studio": STUDIO_REF, "mockSource": MOCK_REF}, COMMIT, AMD
    ) == ["image 'mockSource' has no binding"]
    both = bindings(support, tmp_path, "mockSource")
    assert support.binding_problems(both, {"studio": STUDIO_REF}, COMMIT, AMD) == [
        "image 'studio' has no binding",
        "a binding names image 'mockSource', which the release does not",
    ]


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda e: e.update(reference=f"workflow-studio-mock-source@{THIRD}"),
            "was bound to another digest than the one released",
        ),
        (
            lambda e: e.update(platform="linux/arm64"),
            "was built for another platform than the target",
        ),
        (lambda e: e.update(target="production"), "was not built from its own target"),
        (lambda e: e.update(target="mock-sources"), "was not built from its own target"),
        (lambda e: e.update(qualified=False), "was not qualified"),
        (lambda e: e.update(imageId="sha256:xyz"), "has no well-formed local id"),
    ],
)
def test_every_way_the_mock_s_binding_can_disagree_is_refused(support, tmp_path, mutate, message):
    data = bindings(support, tmp_path, "studio", "mockSource")
    mutate(data["images"]["mockSource"])
    problems = support.binding_problems(
        data, {"studio": STUDIO_REF, "mockSource": MOCK_REF}, COMMIT, AMD
    )
    assert any(message in problem for problem in problems), problems
    assert all(MOCK not in problem and MOCK_ID not in problem for problem in problems)


def test_studio_with_the_mock_s_target_and_the_mock_with_studio_s_are_both_refused(
    support, tmp_path
):
    data = bindings(support, tmp_path, "studio", "mockSource")
    data["images"]["studio"]["target"] = "mock-source"
    problems = support.binding_problems(
        data, {"studio": STUDIO_REF, "mockSource": MOCK_REF}, COMMIT, AMD
    )
    assert problems == ["image 'studio' was not built from its own target"]


def test_the_mock_and_studio_are_two_artifacts_by_digest_and_by_local_id(support, tmp_path):
    assert support.image_problems({"studio": STUDIO_REF, "mockSource": STUDIO_REF})
    data = bindings(support, tmp_path, "studio", "mockSource", mock_id=STUDIO_ID)
    images = {"studio": STUDIO_REF, "mockSource": MOCK_REF}
    assert support.binding_problems(data, images, COMMIT, AMD) == [
        "the mock source and the studio image are two artifacts, and name one local id"
    ]


def test_a_binding_for_another_commit_is_refused_for_the_mock_too(support, tmp_path):
    data = bindings(support, tmp_path, "studio", "mockSource")
    problems = support.binding_problems(
        data, {"studio": STUDIO_REF, "mockSource": MOCK_REF}, "b" * 40, AMD
    )
    assert problems == ["the bindings were made for another commit than the one recorded"]


# ---- Production's copy, verification and expansion read only what it is eligible for ------------------------------------


def test_eligible_images_keep_the_record_whole_in_development_and_test_and_omit_the_mock_in_production(
    support,
):
    record = {"studio": STUDIO_REF, "mockSource": MOCK_REF}
    assert support.eligible_images(record, "development") == record
    assert support.eligible_images(record, "test") == record
    assert support.eligible_images(record, "production") == {"studio": STUDIO_REF}
    assert record == {"studio": STUDIO_REF, "mockSource": MOCK_REF}, (
        "the release's own record is not edited"
    )
    assert support.eligible_images({"studio": STUDIO_REF}, "production") == {"studio": STUDIO_REF}


@pytest.mark.parametrize(
    "record",
    [
        {"mockSource": MOCK_REF},
        {"studio": STUDIO_REF, "mockSource": "workflow-studio-mock-source:latest"},
        {"studio": STUDIO_REF, "broker": STUDIO_REF},
        {"studio": STUDIO_REF, "other": MOCK_REF},
        {"studio": STUDIO_REF, "mockSource": STUDIO_REF},
    ],
)
@pytest.mark.parametrize("environment", ["development", "test", "production"])
def test_a_malformed_record_is_refused_in_every_environment_not_only_where_it_is_kept(
    support, record, environment
):
    with pytest.raises(support.ParameterError):
        support.eligible_images(record, environment)


def test_production_still_refuses_the_mock_when_it_is_handed_the_whole_record(support):
    record = {"studio": STUDIO_REF, "mockSource": MOCK_REF}
    assert support.image_problems(record, "production")
    with pytest.raises(support.ParameterError):
        support.deployment_images(record, "production")
    kept = support.eligible_images(record, "production")
    assert support.deployment_images(kept, "production") == {
        "studio": STUDIO_REF,
        "broker": STUDIO_REF,
    }


def test_the_broker_is_the_studio_digest_in_every_environment_and_the_mock_is_carried_where_it_is_eligible(
    support,
):
    record = {"studio": STUDIO_REF, "mockSource": MOCK_REF}
    for environment in ("development", "test"):
        expanded = support.deployment_images(
            support.eligible_images(record, environment), environment
        )
        assert expanded == {"studio": STUDIO_REF, "mockSource": MOCK_REF, "broker": STUDIO_REF}
        assert expanded["broker"] == expanded["studio"] != expanded["mockSource"]
    production = support.deployment_images(
        support.eligible_images(record, "production"), "production"
    )
    assert "mockSource" not in production and production["broker"] == production["studio"]


def test_bindings_are_read_as_the_environment_reads_the_images(support, tmp_path):
    data = bindings(support, tmp_path, "studio", "mockSource")
    eligible = support.eligible_images({"studio": STUDIO_REF, "mockSource": MOCK_REF}, "production")
    assert support.binding_problems(data, eligible, COMMIT, AMD, "production") == []
    assert support.binding_problems(data, eligible, COMMIT, AMD) == [
        "a binding names image 'mockSource', which the release does not"
    ]
    whole = {"studio": STUDIO_REF, "mockSource": MOCK_REF}
    assert support.binding_problems(data, whole, COMMIT, AMD, "production") == [
        "image 'mockSource' is never deployed to production"
    ]
    assert support.binding_problems(data, whole, COMMIT, AMD, "test") == []


def test_production_still_requires_studio_s_own_binding_and_scoping_hides_nothing_else(
    support, tmp_path
):
    only_mock = bindings(support, tmp_path, "mockSource")
    eligible = {"studio": STUDIO_REF}
    assert support.binding_problems(only_mock, eligible, COMMIT, AMD, "production") == [
        "image 'studio' has no binding"
    ]
    data = bindings(support, tmp_path, "studio")
    data["images"]["studio"]["qualified"] = False
    assert support.binding_problems(data, eligible, COMMIT, AMD, "production") == [
        "image 'studio' was not qualified"
    ]
    data["images"]["extra"] = dict(data["images"]["studio"])
    assert any(
        "extra" in p for p in support.binding_problems(data, eligible, COMMIT, AMD, "production")
    )


def test_the_deployment_reads_the_eligible_file_everywhere_and_the_record_whole_only_to_make_it():
    text = code(DEPLOY)
    whole = [
        line.strip()
        for line in text.splitlines()
        if "$(imagesFile)" in line and "value:" not in line
    ]
    assert len(whole) == 1 and '--images "$(imagesFile)"' in whole[0], whole
    assert (
        text.index('--images "$(imagesFile)"')
        < text.index("check-images")
        < text.index("check-commit")
        < text.index("check-bindings")
    )
    reads = {
        "check-images": '--images "$(eligibleFile)"',
        "check-bindings": '--images "$(eligibleFile)"',
        "expand-images": '--images "$(eligibleFile)"',
    }
    for command, argument in reads.items():
        block = text[text.index(f"pipeline_support.py {command}") :][:400]
        assert argument in block, command
    copy = text[
        text.index("Copy the images and their signatures") : text.index(
            "template: verify-images.yml"
        )
    ]
    assert '"$(eligibleFile)"' in copy and "imagesFile" not in copy
    verify = text[text.index("template: verify-images.yml") :][:200]
    assert "imagesFile: $(eligibleFile)" in verify
    assert (
        "--environment ${{ parameters.environmentKey }}"
        in text[text.index("pipeline_support.py check-bindings") :][:400]
    )


def test_the_eligible_file_is_made_before_anything_that_copies_verifies_or_deploys_reads_it():
    text = code(DEPLOY)
    order = [
        "eligible-images",
        "check-images",
        "check-commit",
        "check-bindings",
        "expand-images",
        "cosign copy",
        "template: verify-images.yml",
        "template: arm-deploy.yml",
    ]
    positions = [text.index(item) for item in order]
    assert positions == sorted(positions), dict(zip(order, positions, strict=True))
    assert '--out "$(eligibleFile)"' in text


def test_development_and_test_promote_the_mock_nowhere_but_from_development_to_test():
    release = read(RELEASE)
    stages = re.findall(r"stageName: (\w+)\n\s+dependsOn: (\w+)", release)
    assert stages == [
        ("DeployDevelopment", "BuildScanSignPush"),
        ("DeployTest", "DeployDevelopment"),
        ("DeployProduction", "DeployTest"),
    ]
    deploy = read(DEPLOY)
    assert deploy.count("cosign copy") == 1 and "DEVELOPMENT_REGISTRY_LOGIN_SERVER" in deploy
    for path in (
        DEPLOY,
        PIPELINES / "templates" / "arm-deploy.yml",
        PIPELINES / "templates" / "verify-images.yml",
    ):
        assert "mockSource" not in code(path) and "mock-source" not in code(path), (
            f"{path.name}: nothing here names the mock, and production's file is the same file"
        )


def test_the_mock_is_not_a_slot_and_the_studio_slot_check_still_refuses_any_other_target():
    release = read(RELEASE)
    assert "Refuse a slot that is not the production target" in release
    parameters = release_parameters()
    assert "mockSource" not in json.dumps(parameters["imageSlots"])


def test_the_sandbox_and_tester_path_is_untouched():
    for path in (
        ROOT / "deploy" / "main.bicep",
        ROOT / "deploy" / "foundation.bicep",
        ROOT / "scripts" / "gate_image_check.sh",
    ):
        assert path.is_file()
        assert "mock-source" not in read(path) and "mockSource" not in read(path)


# ---- The wheel folder -------------------------------------------------------------------------------------------------


def test_the_wheel_folder_must_be_a_plain_real_local_folder_with_a_wheel_in_it(support, tmp_path):
    folder = tmp_path / "wheels"
    folder.mkdir()
    assert support.mock_wheels_problems(str(folder)), "an empty folder holds nothing to install"
    (folder / "pkg-1.0-py3-none-any.whl").write_text("x")
    assert support.mock_wheels_problems(str(folder)) == []
    link = tmp_path / "link"
    link.symlink_to(folder)
    for value in (
        "",
        "relative/wheels",
        f"{folder}/",
        f"{folder}/../wheels",
        f"{folder} x",
        f"{folder},type=git",
        "https://example.invalid/w",
        str(link),
        f"{folder}\n{folder}",
        str(tmp_path / "missing"),
    ):
        assert support.mock_wheels_problems(value), repr(value)


def test_a_problem_never_prints_the_folder(support, tmp_path):
    for problem in support.mock_wheels_problems(str(tmp_path / "missing")):
        assert str(tmp_path) not in problem


def test_standalone_runtime_python_is_readable_by_the_unprivileged_user():
    # The private kit deliberately checks out mode 0600 files. COPY must not
    # propagate root-only access into a container that runs as uid 10001.
    runtime = read(RECIPE).split(" AS mock-source\n", 1)[1]
    permissions = "RUN chmod -R a+rX workflow_studio_server workflow_studio_synthetic"
    assert runtime.rindex("COPY ") < runtime.index(permissions) < runtime.index("USER 10001:10001")
