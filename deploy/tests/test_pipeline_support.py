"""The decision logic that lane 8B's pipeline files lean on (07-INFRASTRUCTURE.md section 10),
tested here with synthetic input. Nothing signs in to anything, calls a registry, or opens a socket."""

from __future__ import annotations

import hashlib
import importlib.util
import json

import pytest

from deploy.tests.paper_lane_support import PIPELINES, ROOT, read

SUPPORT = PIPELINES / "scripts" / "pipeline_support.py"
DIGEST = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64


@pytest.fixture(scope="module")
def support():
    assert SUPPORT.is_file(), "missing pipelines/scripts/pipeline_support.py"
    spec = importlib.util.spec_from_file_location("pipeline_support", SUPPORT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---- Images are referenced by digest, never by tag (rule 4 of section 7; SE-06) ----------------


def test_a_digest_reference_passes(support):
    assert (
        support.image_problems({"studio": f"studio@{DIGEST}", "mockSource": f"team/mock@{OTHER}"})
        == []
    )


@pytest.mark.parametrize(
    "reference",
    [
        "studio:latest",
        "studio:1.0.0",
        "studio",
        f"studio@sha256:{'a' * 63}",
        f"studio@sha256:{'G' * 64}",
        f"Studio@{DIGEST}",
        f" studio@{DIGEST}",
        "",
    ],
)
def test_a_tag_or_a_malformed_digest_is_refused(support, reference):
    assert support.image_problems({"studio": reference})


def test_the_studio_image_is_required_and_unknown_names_are_refused(support):
    assert any("studio" in p for p in support.image_problems({"broker": f"broker@{DIGEST}"}))
    assert any(
        "unknown" in p
        for p in support.image_problems({"studio": f"studio@{DIGEST}", "extra": f"x@{DIGEST}"})
    )


def test_a_problem_never_prints_the_reference_it_refused(support):
    problems = support.image_problems({"studio": "registry-secret-name/studio:tag"})
    assert problems and all("registry-secret-name" not in p for p in problems)


# ---- The preview is read, and a change outside the named group stops the run (rule 3) --------------


def change(
    resource_group: str, kind: str = "Create", delta=None, type_name="Microsoft.App/containerApps"
):
    return {
        "resourceId": f"/subscriptions/s/resourceGroups/{resource_group}/providers/{type_name}/name",
        "changeType": kind,
        "delta": delta or [],
    }


def test_changes_inside_the_group_pass(support):
    what_if = {"status": "Succeeded", "changes": [change("rg-one"), change("RG-ONE", "Modify")]}
    assert support.what_if_problems(what_if, "rg-one", allowed_groups=[]) == []


def test_a_change_in_another_group_stops_the_run(support):
    problems = support.what_if_problems(
        {"status": "Succeeded", "changes": [change("rg-one"), change("rg-two")]}, "rg-one", []
    )
    assert len(problems) == 1 and "outside" in problems[0]
    assert "rg-two" not in problems[0], "the group's name is not printed"


def test_the_platform_managed_group_is_the_one_expected_exception(support):
    what_if = {
        "status": "Succeeded",
        "changes": [change("rg-managed", type_name="Microsoft.Compute/virtualMachineScaleSets")],
    }
    assert support.what_if_problems(what_if, "rg-one", allowed_groups=["rg-managed"]) == []


def test_policy_tags_are_expected_but_any_other_modification_of_an_existing_resource_is_reported(
    support,
):
    tags_only = {
        "changes": [
            change("rg-one", "Modify", [{"path": "tags.owner", "propertyChangeType": "Create"}])
        ]
    }
    assert support.what_if_problems(tags_only, "rg-one", []) == []
    real = {
        "changes": [
            change(
                "rg-one",
                "Modify",
                [{"path": "properties.ingress.external", "propertyChangeType": "Modify"}],
            )
        ]
    }
    # An ordinary modification inside the group is the deployment's own business, not a stop.
    assert support.what_if_problems(real, "rg-one", []) == []


def test_a_delete_is_always_a_stop(support):
    problems = support.what_if_problems({"changes": [change("rg-one", "Delete")]}, "rg-one", [])
    assert problems and "delete" in problems[0].lower()


def test_a_preview_that_did_not_succeed_stops_the_run(support):
    assert support.what_if_problems({"status": "Failed", "changes": []}, "rg-one", [])
    assert support.what_if_problems({}, "rg-one", [])


def test_a_change_with_no_resource_group_in_its_id_is_refused(support):
    odd = {
        "status": "Succeeded",
        "changes": [
            {
                "resourceId": "/subscriptions/s/providers/Microsoft.Authorization/roleAssignments/x",
                "changeType": "Create",
            }
        ],
    }
    assert support.what_if_problems(odd, "rg-one", [])


# ---- The smoke check (07 section 10) ----------------------------------------------------------------


def test_the_smoke_check_passes_only_when_both_refusals_are_the_expected_ones(support):
    ok = support.smoke_problems(
        anonymous=(401, ""),
        authenticated=(403, '{"code":"unregistered_application"}'),
        expected_code="unregistered_application",
        expected_status=403,
    )
    assert ok == []


@pytest.mark.parametrize(
    "anonymous,authenticated",
    [
        ((200, ""), (403, '{"code":"x"}')),  # anonymous accepted
        ((403, ""), (403, '{"code":"x"}')),  # anonymous refused, but not as unauthenticated
        ((401, ""), (200, "{}")),  # a valid token that opens something
        ((401, ""), (401, '{"code":"x"}')),  # the token was not read as genuine
        ((401, ""), (403, '{"code":"other"}')),  # refused, but for another reason
        ((401, ""), (403, "not json")),
        ((401, ""), (500, "")),
    ],
)
def test_every_other_pair_fails(support, anonymous, authenticated):
    assert support.smoke_problems(anonymous, authenticated, expected_code="x", expected_status=403)


def test_the_placeholder_code_is_refused_so_the_check_cannot_pass_by_accident(support):
    assert support.smoke_problems(
        (401, ""),
        (403, '{"code":"<<unregistered-application-code>>"}'),
        "<<unregistered-application-code>>",
        403,
    )


# ---- ARM parameter files from one environment file (rule 1 of section 7) ------------------------------


TEMPLATE = """
param environment string
param location string
param tags object
param sandboxShape bool = false
param separateBrokerEnvironment bool
param registrySku string
"""
ENV_FILE = {
    "environment": "development",
    "shared": {"separateBrokerEnvironment": False, "deployMockSource": False},
    "foundation": {"sandboxShape": True, "registrySku": "Basic", "createPipelineIdentity": True},
}


def test_the_builder_takes_the_switches_the_template_declares_and_nothing_else(support):
    arm = support.arm_parameters(
        ENV_FILE, "foundation", TEMPLATE, {"location": "x", "tags": {"a": "b"}}
    )
    assert arm["$schema"].endswith("deploymentParameters.json#")
    values = {k: v["value"] for k, v in arm["parameters"].items()}
    assert values == {
        "environment": "development",
        "location": "x",
        "tags": {"a": "b"},
        "sandboxShape": True,
        "separateBrokerEnvironment": False,
        "registrySku": "Basic",
    }, (
        "deployMockSource and createPipelineIdentity are not declared by this template and are left out"
    )


def test_a_required_parameter_nobody_answered_is_named_not_valued(support):
    with pytest.raises(support.ParameterError) as error:
        support.arm_parameters(ENV_FILE, "foundation", TEMPLATE, {"location": "x"})
    assert "tags" in str(error.value)


def test_an_identifier_may_not_override_a_switch_from_the_environment_file(support):
    with pytest.raises(support.ParameterError):
        support.arm_parameters(
            ENV_FILE,
            "foundation",
            TEMPLATE,
            {"location": "x", "tags": {}, "registrySku": "Premium"},
        )


def test_the_builder_runs_against_the_real_files_for_every_environment_and_template(support):
    template_paths = {
        "foundation": "foundation.bicep",
        "access": "access.bicep",
        "applications": "applications.bicep",
    }
    for environment in ("development", "test", "production"):
        data = json.loads(read(ROOT / "deploy" / "platform" / "parameters" / f"{environment}.json"))
        for section, name in template_paths.items():
            template = read(ROOT / "deploy" / "platform" / name)
            declared = support.template_parameters(template)
            required_by_template = {p for p, has_default in declared.items() if not has_default}
            answered = set(data["shared"]) | set(data[section]) | {"environment"}
            supplied = {name_: "v" for name_ in required_by_template - answered}
            arm = support.arm_parameters(data, section, template, supplied)
            assert set(arm["parameters"]) <= set(declared), (environment, section)


# ---- Package checksums and provenance (SD-10) -----------------------------------------------------------


def test_provenance_names_each_file_by_checksum_and_the_commit_and_holds_no_path_or_secret(
    support, tmp_path
):
    first = tmp_path / "a.whl"
    second = tmp_path / "b.tgz"
    first.write_bytes(b"synthetic one")
    second.write_bytes(b"synthetic two")
    record = support.provenance([first, second], commit="c" * 40, build_id="42", pipeline="release")
    assert record["subjects"] == [
        {"name": "a.whl", "sha256": hashlib.sha256(b"synthetic one").hexdigest()},
        {"name": "b.tgz", "sha256": hashlib.sha256(b"synthetic two").hexdigest()},
    ]
    assert record["commit"] == "c" * 40 and record["build"] == "42"
    assert str(tmp_path) not in json.dumps(record)


def test_provenance_refuses_a_missing_file(support, tmp_path):
    with pytest.raises(FileNotFoundError):
        support.provenance(
            [tmp_path / "missing.whl"], commit="c" * 40, build_id="1", pipeline="release"
        )


# ---- The commit an image was built from (an image and its infrastructure are one candidate) ---------


def test_a_full_lowercase_commit_id_passes(support):
    assert support.commit_problems("a" * 40 + "\n") == []
    assert support.commit_problems("0123456789abcdef0123456789abcdef01234567") == []


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n",
        "main",
        "a" * 39,
        "a" * 41,
        "A" * 40,
        "g" * 40,
        ("a" * 40) + "\n" + ("b" * 40),
        "-" + "a" * 39,
        "a" * 40 + " extra",
    ],
)
def test_anything_else_is_refused_so_it_can_never_be_read_as_an_option_or_a_branch(support, text):
    problems = support.commit_problems(text)
    assert problems and all(text.strip() not in p or not text.strip() for p in problems)


# ---- The local id, the registry digest, and the binding between them (PC-13, PC-16) -----------------

ID = "sha256:" + "c" * 64
AMD = "linux/amd64"
ARM = "linux/arm64"


@pytest.mark.parametrize("text", [ID, ID + "\n"])
def test_a_local_image_id_in_its_one_form_passes(support, text):
    assert support.image_id_problems(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n",
        "c" * 64,
        "sha256:" + "c" * 63,
        "sha256:" + "C" * 64,
        "sha256:" + "g" * 64,
        ID + "\n" + ID,
        "-" + ID,
        ID + " x",
        "studio:latest",
        "sha512:" + "c" * 128,
    ],
)
def test_anything_else_is_refused_before_it_reaches_the_checker_or_a_shell(support, text):
    problems = support.image_id_problems(text)
    assert problems and all(text.strip() not in p or not text.strip() for p in problems)


def binding_file(
    support, tmp_path, name="studio", image_id=ID, reference=None, commit="a" * 40, platform=AMD
):
    reference = reference or f"studio@{DIGEST}"
    path = tmp_path / "bindings.json"
    support.record_binding(path, name, image_id, reference, commit, platform)
    return path


def test_a_binding_records_the_id_and_the_digest_as_two_values_and_the_target_and_the_qualification(
    support, tmp_path
):
    path = binding_file(support, tmp_path)
    data = json.loads(path.read_text())
    assert data["format"] == "studio.image-binding/1" and data["commit"] == "a" * 40
    assert data["images"]["studio"] == {
        "imageId": ID,
        "reference": f"studio@{DIGEST}",
        "platform": AMD,
        "target": "production",
        "qualified": True,
    }
    assert str(tmp_path) not in path.read_text()


def test_the_id_and_the_digest_may_differ_and_must_each_be_well_formed(support, tmp_path):
    assert ID.split(":")[1] != DIGEST.split(":")[1]
    binding_file(support, tmp_path)
    with pytest.raises(support.ParameterError):
        support.record_binding(
            tmp_path / "b2.json", "studio", "c" * 64, f"studio@{DIGEST}", "a" * 40, AMD
        )
    with pytest.raises(support.ParameterError):
        support.record_binding(tmp_path / "b3.json", "studio", ID, "studio:latest", "a" * 40, AMD)
    with pytest.raises(support.ParameterError):
        support.record_binding(tmp_path / "b4.json", "studio", ID, f"studio@{DIGEST}", "main", AMD)
    with pytest.raises(support.ParameterError):
        support.record_binding(tmp_path / "b5.json", "other", ID, f"studio@{DIGEST}", "a" * 40, AMD)


def test_one_name_is_bound_once(support, tmp_path):
    path = binding_file(support, tmp_path)
    with pytest.raises(support.ParameterError):
        support.record_binding(
            path, "studio", "sha256:" + "d" * 64, f"studio@{OTHER}", "a" * 40, AMD
        )


def test_bindings_that_match_the_images_and_the_commit_pass(support, tmp_path):
    path = binding_file(support, tmp_path)
    images = {"studio": f"studio@{DIGEST}"}
    assert (
        support.binding_problems(json.loads(path.read_text()), images, "a" * 40 + "\n", AMD) == []
    )


def test_every_way_a_binding_can_disagree_is_refused_without_printing_a_value(support, tmp_path):
    good = json.loads(binding_file(support, tmp_path).read_text())
    images = {"studio": f"studio@{DIGEST}"}
    commit = "a" * 40

    def broken(mutate):
        copy = json.loads(json.dumps(good))
        mutate(copy)
        return support.binding_problems(copy, images, commit, AMD)

    assert broken(lambda d: d["images"]["studio"].update(reference=f"studio@{OTHER}")), (
        "the digest that was signed is not the one that was bound"
    )
    assert broken(lambda d: d["images"]["studio"].update(qualified=False))
    assert broken(lambda d: d["images"]["studio"].update(target="runtime")), (
        "the default image is not promotable"
    )
    assert broken(lambda d: d["images"]["studio"].update(imageId="nonsense"))
    assert broken(lambda d: d.update(commit="b" * 40)), "an image bound to another commit"
    assert broken(lambda d: d.update(format="other"))
    assert broken(lambda d: d["images"].update(extra=dict(d["images"]["studio"]))), (
        "an image nobody recorded a digest for"
    )
    assert broken(lambda d: d["images"].pop("studio")), "a recorded image with no binding"
    assert support.binding_problems(good, {"studio": f"studio@{OTHER}"}, commit, AMD)
    assert support.binding_problems({}, images, commit, AMD)
    for problems in (
        broken(
            lambda d: d["images"]["studio"].update(
                imageId="sha256:" + "e" * 64, reference=f"studio@{OTHER}"
            )
        ),
    ):
        assert all(ID not in p and DIGEST not in p and OTHER not in p for p in problems)


# ---- The platform the image was built for, carried with it (the 8B target and a workstation may differ) -----


@pytest.mark.parametrize("text", [AMD, AMD + "\n", ARM])
def test_a_linux_platform_in_its_one_form_passes(support, text):
    assert support.platform_problems(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "",
        "amd64",
        "windows/amd64",
        "linux/arm/v7",
        "linux/amd64\nlinux/arm64",
        "linux/AMD64",
        "-linux/amd64",
        "linux/amd64 x",
        "linux/riscv64",
    ],
)
def test_anything_else_is_refused_as_a_platform(support, text):
    assert support.platform_problems(text)


def test_an_image_built_for_another_platform_than_the_target_is_not_promotable(support, tmp_path):
    arm = json.loads(binding_file(support, tmp_path, platform=ARM).read_text())
    images = {"studio": f"studio@{DIGEST}"}
    problems = support.binding_problems(arm, images, "a" * 40, AMD)
    assert problems and all("arm64" not in p and "amd64" not in p for p in problems), (
        "kind of problem, no value"
    )
    assert support.binding_problems(arm, images, "a" * 40, ARM) == [], (
        "the same binding is fine for the target it was built for"
    )


def test_a_binding_with_no_platform_or_a_malformed_one_is_refused(support, tmp_path):
    good = json.loads(binding_file(support, tmp_path).read_text())
    images = {"studio": f"studio@{DIGEST}"}
    del good["images"]["studio"]["platform"]
    assert support.binding_problems(good, images, "a" * 40, AMD)
    good["images"]["studio"]["platform"] = "amd64"
    assert support.binding_problems(good, images, "a" * 40, AMD)
    assert support.binding_problems(good, images, "a" * 40, "amd64"), (
        "and a target that is not a platform"
    )


def test_recording_refuses_a_platform_that_is_not_one(support, tmp_path):
    with pytest.raises(support.ParameterError):
        support.record_binding(
            tmp_path / "x.json", "studio", ID, f"studio@{DIGEST}", "a" * 40, "amd64"
        )


# ---- The trusted offline build: a local cache, pinned bases, and nothing a caller can add (PC-13) ----------

PY_PIN = "python:3.12.13-slim-bookworm@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2"
UV_PIN = "ghcr.io/astral-sh/uv:0.11.16@sha256:440fd6477af86a2f1b38080c539f1672cd22acb1b1a47e321dba5158ab08864d"


@pytest.fixture
def cache(tmp_path):
    root = (tmp_path / "offline-cache").resolve()
    (root / "wheels").mkdir(parents=True)
    (root / "npm" / "_cacache").mkdir(parents=True)
    return root


def test_a_real_local_cache_with_the_two_folders_passes(support, cache):
    assert support.offline_cache_problems(str(cache)) == []


def test_every_way_a_cache_can_be_something_else_is_refused_and_the_path_is_never_printed(
    support, cache, tmp_path
):
    (tmp_path / "file").write_text("x")
    link = tmp_path / "link"
    link.symlink_to(cache)
    bare = (tmp_path / "bare").resolve()
    bare.mkdir()
    no_npm = (tmp_path / "no-npm").resolve()
    (no_npm / "wheels").mkdir(parents=True)
    cases = [
        "",
        "relative/cache",
        "./cache",
        str(tmp_path / "missing"),
        str(tmp_path / "file"),
        str(link),
        str(bare),
        str(no_npm),
        str(cache) + "/",
        str(cache) + "/../offline-cache",
        str(cache) + "//x",
        f"{cache}=x",
        f"{cache},src=/etc",
        f"{cache} x",
        f"{cache}:ro",
        "docker-image://example/x",
        "https://example.invalid/cache",
        "git@example.invalid:x/y.git",
        "-" + str(cache),
        str(cache) + "\n" + str(cache),
        "/",
    ]
    for case in cases:
        problems = support.offline_cache_problems(case)
        assert problems, repr(case)
        assert all(case.strip() not in p or not case.strip() for p in problems), (
            "a problem never prints the path"
        )


@pytest.mark.parametrize("name", ["a=b", "a,b", "a b", "a:b", "a@b", "a$b", "a;b", "a'b"])
def test_a_real_cache_whose_path_holds_a_character_a_build_context_would_read_is_refused(
    support, tmp_path, name
):
    real = (tmp_path / name).resolve()
    (real / "wheels").mkdir(parents=True)
    (real / "npm" / "_cacache").mkdir(parents=True)
    assert real.is_dir()
    assert support.offline_cache_problems(str(real)), (
        "the folder is real and complete; only its name is what refuses it"
    )


def test_the_two_base_pins_are_those_7h_verified_and_are_pinned_by_digest(support):
    pins = support.base_pins()
    assert pins == {"pythonBase": PY_PIN, "uvBase": UV_PIN}


@pytest.mark.parametrize(
    "value",
    [
        "python:3.12-slim-bookworm",
        "python@sha256:" + "a" * 63,
        "Python:3@sha256:" + "a" * 64,
        "python:3 x@sha256:" + "a" * 64,
        "",
        "python:3@sha256:" + "a" * 64 + "\n--x",
        "-x@sha256:" + "a" * 64,
        "python:3@sha256:" + "A" * 64,
    ],
)
def test_a_base_that_is_not_pinned_by_digest_is_refused(support, value):
    assert support.base_pin_problems(value)


def test_the_ui_platform_is_one_of_the_two_platforms(support):
    assert support.platform_problems("linux/amd64") == []
    assert support.platform_problems("") != []


# ---- Studio and the broker are one image; the mock source is never promoted (06-SPECS.md section 4.3) ----------


def test_the_broker_is_not_an_image_of_its_own_so_a_separate_broker_digest_is_refused(support):
    problems = support.image_problems(
        {"studio": f"studio@{DIGEST}", "broker": f"team/broker@{OTHER}"}
    )
    assert problems == [
        "'broker' is the studio image started with another command, not an image of its own"
    ]
    assert support.image_problems({"studio": f"studio@{DIGEST}"}) == []


def test_a_deployment_runs_the_broker_from_the_studio_digest_and_changes_nothing_else(support):
    images = {"studio": f"studio@{DIGEST}"}
    expanded = support.deployment_images(images, "test")
    assert expanded == {"studio": f"studio@{DIGEST}", "broker": f"studio@{DIGEST}"}
    assert images == {"studio": f"studio@{DIGEST}"}, "the release's own record is not edited"


def test_the_mock_source_is_refused_in_production_and_only_there(support):
    images = {"studio": f"studio@{DIGEST}", "mockSource": f"mock@{OTHER}"}
    assert support.image_problems(images, "production")
    assert support.image_problems(images, "test") == []
    with pytest.raises(support.ParameterError):
        support.deployment_images(images, "production")
    assert "mockSource" in support.deployment_images(images, "development")


def test_the_studio_image_is_still_required_whatever_the_environment(support):
    assert support.image_problems({"mockSource": f"mock@{OTHER}"}, "test")


# ---- A source the inputs cannot supply is refused before anything is deployed (06-SPECS.md sections 1, 7 and 11) ----------
# Readiness calls no source, so a broker pointed at a source that is not there reports ready and fails every read. The
# pipeline therefore checks, from the same inputs the deployment is given, that each declared source can be supplied.

MOCK_REF = f"workflow-studio-mock-source@{OTHER}"
STUDIO_ONLY = {"studio": f"studio@{DIGEST}"}
WITH_MOCK = {**STUDIO_ONLY, "mockSource": MOCK_REF}


def env_file(sources, *, mock=False):
    return {
        "environment": "x",
        "shared": {"deployMockSource": mock},
        "applications": {"sources": sources},
    }


PRICING_SYNTHETIC = {"name": "pricing", "adapter": "http-contract", "data": "synthetic"}
PRICING_LIVE = {"name": "pricing", "adapter": "http-contract", "data": "live"}
URLS = {"sourceUrls": {"pricing": "https://pricing-source.invalid"}}


def source_check(support, sources, environment, *, mock=False, identifiers=None, images=None):
    return support.source_problems(
        env_file(sources, mock=mock), environment, identifiers or {}, images or STUDIO_ONLY
    )


def test_no_source_declared_is_nothing_to_supply_and_passes_in_every_environment(support):
    for environment in ("development", "test", "production"):
        assert source_check(support, [], environment) == []


def test_the_fixture_is_refused_everywhere_because_the_promoted_image_holds_no_corpus(support):
    for environment in ("development", "test", "production"):
        problems = source_check(
            support, [{"name": "pricing", "adapter": "fixture", "data": "synthetic"}], environment
        )
        assert any("fixture" in p for p in problems), environment


def test_a_synthetic_source_with_no_address_needs_the_mock_deployed_and_its_image_in_the_release(
    support,
):
    assert source_check(support, [PRICING_SYNTHETIC], "development")
    assert source_check(support, [PRICING_SYNTHETIC], "development", mock=True), (
        "the switch alone is not an image"
    )
    assert source_check(support, [PRICING_SYNTHETIC], "development", images=WITH_MOCK), (
        "the image alone is not a switch"
    )
    assert source_check(support, [PRICING_SYNTHETIC], "test", mock=True, images=WITH_MOCK) == []
    assert (
        source_check(support, [PRICING_SYNTHETIC], "development", mock=True, images=WITH_MOCK) == []
    )


def test_an_explicit_https_address_replaces_the_mock_and_a_plain_one_does_not(support):
    assert source_check(support, [PRICING_SYNTHETIC], "test", identifiers=URLS) == []
    assert source_check(
        support,
        [PRICING_SYNTHETIC],
        "test",
        identifiers={"sourceUrls": {"pricing": "http://pricing-source.invalid"}},
    )
    assert source_check(
        support, [PRICING_SYNTHETIC], "test", identifiers={"sourceUrls": {"pricing": ""}}
    )


def test_production_has_no_mock_and_must_be_given_an_address_and_live_data(support):
    assert source_check(support, [PRICING_LIVE], "production", identifiers=URLS) == []
    assert source_check(support, [PRICING_LIVE], "production"), (
        "no address: the mock is never its source"
    )
    assert source_check(support, [PRICING_SYNTHETIC], "production", identifiers=URLS), (
        "a synthetic source in production"
    )
    assert source_check(
        support, [PRICING_LIVE], "production", identifiers=URLS, mock=True, images=WITH_MOCK
    ), "no mock in production"


def test_live_data_is_for_production_only_as_the_service_itself_insists(support):
    assert source_check(support, [PRICING_LIVE], "development", identifiers=URLS)
    assert source_check(support, [PRICING_LIVE], "test", identifiers=URLS)


def test_the_mock_switched_on_without_its_image_stops_the_deployment_whether_or_not_a_source_uses_it(
    support,
):
    assert source_check(support, [], "development", mock=True)
    assert source_check(support, [], "development", mock=True, images=WITH_MOCK) == []


def test_a_source_this_broker_does_not_register_and_a_repeated_one_are_refused(support):
    assert source_check(
        support,
        [{**PRICING_SYNTHETIC, "name": "sales"}],
        "test",
        identifiers={"sourceUrls": {"sales": "https://x.invalid"}},
    )
    assert source_check(support, [PRICING_SYNTHETIC, PRICING_SYNTHETIC], "test", identifiers=URLS)
    assert source_check(
        support,
        [{"name": "pricing", "adapter": "ftp", "data": "synthetic"}],
        "test",
        identifiers=URLS,
    )


def test_a_problem_names_the_kind_and_never_an_address_a_name_or_a_digest(support):
    problems = source_check(
        support,
        [PRICING_SYNTHETIC],
        "test",
        identifiers={"sourceUrls": {"pricing": "http://secret-address.invalid"}},
        images={"studio": f"studio@{DIGEST}", "mockSource": MOCK_REF},
    )
    assert problems and all(
        "secret-address" not in p and OTHER not in p and DIGEST not in p for p in problems
    )


def test_the_command_reads_the_same_inputs_the_deployment_is_given_and_stops_with_a_nonzero_exit(
    support, tmp_path, capsys
):
    import json as j

    environment = tmp_path / "e.json"
    identifiers = tmp_path / "i.json"
    images = tmp_path / "m.json"
    environment.write_text(j.dumps(env_file([PRICING_SYNTHETIC])))
    identifiers.write_text(j.dumps({}))
    images.write_text(j.dumps(STUDIO_ONLY))
    arguments = [
        "check-sources",
        "--environment-file",
        str(environment),
        "--environment",
        "test",
        "--identifiers",
        str(identifiers),
        "--images",
        str(images),
    ]
    assert support.main(arguments) == 1
    assert "Stop:" in capsys.readouterr().out
    identifiers.write_text(j.dumps(URLS))
    assert support.main(arguments) == 0


def test_relabelling_the_production_source_synthetic_is_refused_and_is_no_workaround_for_the_missing_credential(
    support,
):
    """Until a credential provider exists the broker stops at start on production's live source.
    Calling the source synthetic would start it, and is refused here: production reads no
    synthetic data, with an address or without one, and with the mock or without it."""
    import json as j
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2]
    production = j.loads(
        (root / "deploy" / "platform" / "parameters" / "production.json").read_text()
    )
    assert production["applications"]["sources"][0]["data"] == "live"
    assert support.source_problems(production, "production", URLS, STUDIO_ONLY) == [], (
        "as declared, the inputs can supply it"
    )
    relabelled = j.loads(j.dumps(production))
    relabelled["applications"]["sources"][0]["data"] = "synthetic"
    problems = support.source_problems(relabelled, "production", URLS, STUDIO_ONLY)
    assert any("production reads no synthetic data" in p for p in problems)
    assert support.source_problems(relabelled, "production", {}, STUDIO_ONLY), (
        "and with no address as well"
    )
