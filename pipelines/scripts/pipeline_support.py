#!/usr/bin/env python3
"""Decisions the release pipeline makes, kept out of its YAML so that they can be tested.

Written on paper (lane 8B): standard library only, never run against anything from the build
machine. The pipeline calls it with `python3 pipelines/scripts/pipeline_support.py <command>`.
Nothing here prints a name, an address, an identifier or a token: a problem says what kind of
thing is wrong and, where it helps, which switch or image slot, and never the value.

Commands:
  check-platform the platform Docker reports for an image is one linux/amd64 or linux/arm64
  eligible-images the images one environment may copy, verify and deploy: production's leave the mock out
  check-sources  each source an environment declares can be supplied from the deployment's own inputs
  offline-inputs the trusted local cache and the UI platform of an offline build are plain and real
  mock-wheels    the approved wheel folder of the mock source's offline build is plain and real
  base-pin       prints one digest-pinned base image from pipelines/base-image-pins.json
  expand-images  the images a deployment's templates are given: the broker at the studio digest
  check-image-id a local image id is one sha256 id, before it reaches a checker or a shell
  record-binding records that a qualified local image was pushed as a registry digest
  check-bindings the images to deploy are the ones that were qualified, for this commit
  check-commit   the commit a release was built from is one full commit id
  check-images   every image is `repository@sha256:<64 hex>`; never a tag (rule 4 of
                 07-INFRASTRUCTURE.md section 7)
  what-if-guard  reads the preview and stops a change outside the named resource group (rule 3)
  parameters     builds the ARM parameter file for one template from the environment's file
  smoke          the smoke check through the front door (section 10)
  provenance     checksums and a provenance record for the packages (SD-10)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

IMAGE_NAMES = {"studio", "mockSource", "migrate", "rotateKey"}
# The broker is the studio image started with another command (06-SPECS.md section 4.3): one
# artifact, built once, qualified once, signed once. It is never an image of its own here, and a
# deployment gives the broker the studio digest.
SHARED_WITH_STUDIO = {"broker"}
NOT_FOR_PRODUCTION = {"mockSource"}
DIGEST_REFERENCE = re.compile(
    r"^[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*@sha256:[0-9a-f]{64}$"
)
RESOURCE_GROUP = re.compile(r"/resourceGroups/([^/]+)/", re.IGNORECASE)
PARAM_LINE = re.compile(r"^param (\w+) \w+(\s*=.*)?$", re.MULTILINE)
SCHEMA = "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#"


class ParameterError(Exception):
    """A parameter file cannot be built. The message names parameters, never values."""


# ---- Images ---------------------------------------------------------------------------------------


def image_problems(images: dict[str, Any], environment: str | None = None) -> list[str]:
    problems: list[str] = []
    if "studio" not in images:
        problems.append("the studio image is required")
    for name, reference in images.items():
        if name in SHARED_WITH_STUDIO:
            problems.append(
                f"'{name}' is the studio image started with another command, not an image of its own"
            )
        elif environment == "production" and name in NOT_FOR_PRODUCTION:
            problems.append(f"image '{name}' is never deployed to production")
        elif name not in IMAGE_NAMES:
            problems.append(f"unknown image name '{name}'")
        elif not isinstance(reference, str) or not DIGEST_REFERENCE.match(reference):
            problems.append(f"image '{name}' is not a repository@sha256 digest reference")
    if (
        isinstance(images.get("mockSource"), str)
        and isinstance(images.get("studio"), str)
        and images["mockSource"].partition("@")[2] == images["studio"].partition("@")[2]
    ):
        problems.append(
            "the mock source and the studio image are two artifacts, and name one digest"
        )
    return problems


# The one image each name is built as, and so the target its binding must record. Studio (and the
# broker, which is that image) is the Dockerfile's `production` target. The mock source is 9A's own
# recipe and its own target, never the production one, and is promoted from development to test only.
IMAGE_TARGETS = {"studio": "production", "mockSource": "mock-source"}


def eligible_images(images: dict[str, Any], environment: str) -> dict[str, Any]:
    """The images one environment may copy, verify and deploy: the release's record, and in
    production without the mock source. A record is one artifact for every environment, so the
    mock is OMITTED here rather than refused, and everything downstream reads only what this
    returns. The record is checked whole first, so a malformed entry stops every environment, and
    what is returned is checked again for the environment, so a name that must never reach
    production cannot get through whatever the table says."""
    problems = image_problems(images)
    if problems:
        raise ParameterError("; ".join(problems))
    kept = {
        name: reference
        for name, reference in images.items()
        if not (environment == "production" and name in NOT_FOR_PRODUCTION)
    }
    problems = image_problems(kept, environment)
    if problems:
        raise ParameterError("; ".join(problems))
    return kept


# ---- A declared source must be one the deployment's inputs can supply ---------------------------------------

REGISTERED_SOURCE_NAMES = {"pricing"}


def source_problems(
    env_file: dict[str, Any], environment: str, identifiers: dict[str, Any], images: dict[str, Any]
) -> list[str]:
    """Whether each source an environment declares can actually be supplied, from the same inputs
    the deployment is given. Readiness calls no source (06-SPECS.md section 6), so a broker
    pointed at a source that is not there reports ready and fails every read: this is the check
    that stops such a deployment before it is previewed.

    - The fixture is refused everywhere. The one image that is promoted is the production target,
      which holds no synthetic corpus, and the same digest is deployed to development.
    - A source with no address of its own is read from the mock source, which must be switched on
      and whose image must be in the release. The mock is never a source in production, and
      production must be given an address.
    - Live data only in production, synthetic data only outside it, as the service itself insists.
    A problem names the kind and never an address, a name or a digest."""
    problems: list[str] = []
    shared = env_file.get("shared", {})
    sources = env_file.get("applications", {}).get("sources", [])
    addresses = identifiers.get("sourceUrls") or {}
    mock_on = bool(shared.get("deployMockSource"))
    mock_ready = mock_on and "mockSource" in images
    if mock_on and environment == "production":
        problems.append("the mock source is never deployed to production")
    if mock_on and "mockSource" not in images:
        problems.append("the mock source is switched on and its image is not in the release")
    seen: set[str] = set()
    for source in sources:
        name, adapter, data = source.get("name"), source.get("adapter"), source.get("data")
        if name not in REGISTERED_SOURCE_NAMES:
            problems.append("a source name this broker does not register")
        if name in seen:
            problems.append("a source is declared twice")
        seen.add(str(name))
        if adapter == "fixture":
            problems.append("the fixture source is not in the image that is promoted")
        elif adapter != "http-contract":
            problems.append("a source adapter that does not exist")
        else:
            address = addresses.get(name)
            if address:
                if not isinstance(address, str) or not address.startswith("https://"):
                    problems.append("a source address is not https")
            elif environment == "production":
                problems.append("production is given no address for its source")
            elif not mock_ready:
                problems.append(
                    "a source with no address is read from the mock source, which is not deployed"
                )
        if data not in ("synthetic", "live"):
            problems.append("a source data mark is neither synthetic nor live")
        elif (data == "live") != (environment == "production"):
            problems.append(
                "live data is for production only, and production reads no synthetic data"
            )
    return problems


def deployment_images(images: dict[str, Any], environment: str) -> dict[str, Any]:
    """The images a deployment's templates are given: the release's own record, and the broker
    at the studio digest. One artifact serves both, so it is built, qualified, signed, copied
    and verified once, and only here does it get a second name. Refused where the record is
    not fit to deploy there, so the production templates never see the mock source."""
    problems = image_problems(images, environment)
    if problems:
        raise ParameterError("; ".join(problems))
    return {**images, "broker": images["studio"]}


# ---- The commit an image set was built from ---------------------------------------------------------

COMMIT_ID = re.compile(r"^[0-9a-f]{40}$")


def commit_problems(text: str) -> list[str]:
    """A release records the commit its images were built from, and a deployment takes the
    templates from that commit, so an image and its infrastructure are one candidate. Only a
    full lowercase commit id passes, so the text can never be read as an option or a branch."""
    lines = text.splitlines()
    if len(lines) != 1 or not COMMIT_ID.match(lines[0]):
        return ["the recorded commit is not one full commit id"]
    return []


# ---- The promotable image: its local id, its registry digest, and the binding between them -------

IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
PLATFORM = re.compile(r"^linux/(amd64|arm64)$")
BASE_PIN = re.compile(r"^[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64}$")
CACHE_PATH = re.compile(r"^/[A-Za-z0-9._/-]+$")
PINS_FILE = Path(__file__).resolve().parents[1] / "base-image-pins.json"
BINDING_FORMAT = "studio.image-binding/1"
PROMOTABLE_TARGET = "production"


def image_id_problems(text: str) -> list[str]:
    """A local image id, in its one form. It is checked before it reaches the production-image
    checker or a shell, so it can never be read as an option, a tag or a second argument."""
    lines = text.splitlines()
    if len(lines) != 1 or not IMAGE_ID.match(lines[0]):
        return ["the image id is not one local sha256 id"]
    return []


def platform_problems(text: str) -> list[str]:
    """The platform an image was actually built for, as Docker reports it, in its one form. A
    workstation may build for one architecture and the release target another, so the platform
    is recorded from the image itself and carried with it; it is never taken from a setting."""
    lines = text.splitlines()
    if len(lines) != 1 or not PLATFORM.match(lines[0]):
        return ["the platform is not one linux/amd64 or linux/arm64"]
    return []


def mock_wheels_problems(text: str) -> list[str]:
    """Whether a path names the approved wheel folder of the mock source's offline build, and
    nothing else. It becomes the `mock_source_wheels` build context, which can also be a remote
    address, a base image or a repository, so it is taken only as an absolute path of plain
    characters, with no `..`, no link in any part of it, and something in it to install from."""
    lines = text.splitlines()
    if len(lines) != 1 or not CACHE_PATH.match(lines[0]):
        return ["the wheel folder is not an absolute local path of plain characters"]
    value = lines[0]
    if value.endswith("/") or "//" in value or ".." in value.split("/"):
        return ["the wheel folder path is not in its plain form"]
    path = Path(value)
    if path.is_symlink() or not path.is_dir() or path.resolve() != path:
        return ["the wheel folder is not a real local folder, and not through a link"]
    if not any(item.name.endswith(".whl") for item in path.iterdir()):
        return ["the wheel folder holds no wheel"]
    return []


def offline_cache_problems(text: str) -> list[str]:
    """Whether a path names a trusted LOCAL cache for the offline build, and nothing else. The
    value goes into a build context, which can also be a remote address, a base image or a
    repository, so it is taken only as an absolute path of plain characters, with no `..`, no
    link in any part of it, and the two folders the Dockerfile reads. A problem never prints it."""
    lines = text.splitlines()
    if len(lines) != 1 or not CACHE_PATH.match(lines[0]):
        return ["the offline cache is not an absolute local path of plain characters"]
    value = lines[0]
    if value.endswith("/") or "//" in value or ".." in value.split("/"):
        return ["the offline cache path is not in its plain form"]
    path = Path(value)
    if path.is_symlink() or not path.is_dir() or path.resolve() != path:
        return ["the offline cache is not a real local folder, and not through a link"]
    if not (path / "wheels").is_dir() or not (path / "npm" / "_cacache").is_dir():
        return ["the offline cache does not hold wheels and the npm content cache"]
    return []


def base_pin_problems(value: str) -> list[str]:
    lines = value.splitlines()
    if len(lines) != 1 or not BASE_PIN.match(lines[0]):
        return ["a base image is not pinned by digest"]
    return []


def base_pins(path: Path = PINS_FILE) -> dict[str, str]:
    """The base images an offline build may use, from the file in the repository. Read here and
    never from a caller, and each is refused unless it is pinned by digest."""
    data = json.loads(path.read_text())
    if data.get("format") != "studio.base-image-pins/1":
        raise ParameterError("the base image pins are not in the expected format")
    pins = {name: data.get(name, "") for name in ("pythonBase", "uvBase")}
    if any(base_pin_problems(value) for value in pins.values()):
        raise ParameterError("a base image is not pinned by digest")
    return pins


def record_binding(
    path: Path, name: str, image_id: str, reference: str, commit: str, platform: str
) -> None:
    """Record, once for each image, that the local image with this id was qualified as the
    production target and pushed as the registry reference. The two values are different things
    and are never required to be equal. The id is the local engine's immutable identifier for the
    image, taken as opaque and checked only for its form: an image configuration digest on some
    engines, the local OCI index digest on Docker Desktop with the containerd store, where it is
    distinct from both the platform manifest digest and the config digest. The reference carries
    the registry's manifest digest, which is what is signed and promoted."""
    if name not in IMAGE_NAMES:
        raise ParameterError(f"unknown image name '{name}'")
    if image_id_problems(image_id):
        raise ParameterError("the image id is not one local sha256 id")
    if not isinstance(reference, str) or not DIGEST_REFERENCE.match(reference):
        raise ParameterError("the reference is not a repository@sha256 digest reference")
    if commit_problems(commit):
        raise ParameterError("the commit is not one full commit id")
    if platform_problems(platform):
        raise ParameterError("the platform is not one linux/amd64 or linux/arm64")
    data: dict[str, Any] = {"format": BINDING_FORMAT, "commit": commit, "images": {}}
    if path.exists():
        data = json.loads(path.read_text())
        if data.get("commit") != commit:
            raise ParameterError("the bindings were made for another commit")
    if name in data["images"]:
        raise ParameterError(f"image '{name}' is already bound")
    data["images"][name] = {
        "imageId": image_id,
        "reference": reference,
        "platform": platform,
        "target": IMAGE_TARGETS.get(name, PROMOTABLE_TARGET),
        "qualified": True,
    }
    path.write_text(json.dumps(data, indent=2) + "\n")


def binding_problems(
    bindings: dict[str, Any],
    images: dict[str, Any],
    commit_text: str,
    platform: str,
    environment: str | None = None,
) -> list[str]:
    """Whether the images a release will deploy are the ones that were qualified. Checked where
    the release is made and again by every deployment, a roll-back included, so a digest that
    was signed and promoted is always one whose local image passed the check for its own target.
    With an environment, the record of bindings is read as that environment reads the images:
    production's leave out the names that never reach it, on both sides, and nothing else.
    Problems name what is wrong and never a value."""
    problems: list[str] = []
    if platform_problems(platform):
        return ["the platform asked for is not one linux/amd64 or linux/arm64"]
    if not isinstance(bindings, dict) or bindings.get("format") != BINDING_FORMAT:
        return ["the bindings are not in the expected format"]
    if commit_problems(commit_text) or bindings.get("commit") != commit_text.strip():
        problems.append("the bindings were made for another commit than the one recorded")
    bound = bindings.get("images")
    if not isinstance(bound, dict):
        return [*problems, "the bindings hold no images"]
    if environment == "production":
        bound = {name: entry for name, entry in bound.items() if name not in NOT_FOR_PRODUCTION}
        for name in sorted(set(images) & NOT_FOR_PRODUCTION):
            problems.append(f"image '{name}' is never deployed to production")
        images = {name: ref for name, ref in images.items() if name not in NOT_FOR_PRODUCTION}
    for name in sorted(set(images) - set(bound)):
        problems.append(f"image '{name}' has no binding")
    for name in sorted(set(bound) - set(images)):
        problems.append(f"a binding names image '{name}', which the release does not")
    for name in sorted(set(bound) & set(images)):
        entry = bound[name]
        if not isinstance(entry, dict) or image_id_problems(str(entry.get("imageId", ""))):
            problems.append(f"image '{name}' has no well-formed local id")
            continue
        if entry.get("reference") != images[name]:
            problems.append(f"image '{name}' was bound to another digest than the one released")
        if platform_problems(str(entry.get("platform", ""))):
            problems.append(f"image '{name}' has no well-formed platform")
        elif entry["platform"] != platform:
            problems.append(f"image '{name}' was built for another platform than the target")
        if entry.get("target") != IMAGE_TARGETS.get(name, PROMOTABLE_TARGET):
            problems.append(f"image '{name}' was not built from its own target")
        if entry.get("qualified") is not True:
            problems.append(f"image '{name}' was not qualified")
    mock, studio = bound.get("mockSource"), bound.get("studio")
    if (
        isinstance(mock, dict)
        and isinstance(studio, dict)
        and mock.get("imageId") == studio.get("imageId")
    ):
        problems.append(
            "the mock source and the studio image are two artifacts, and name one local id"
        )
    return problems


# ---- The preview ---------------------------------------------------------------------------------


def what_if_problems(
    what_if: dict[str, Any], resource_group: str, allowed_groups: list[str]
) -> list[str]:
    """Why a deployment must stop, from the preview of its changes.

    Two things are expected and are not a stop: the group the container platform makes beside
    the program's (named in `allowed_groups`), and the tags and security-log settings that the
    customer's policy adds, which a later preview shows as a difference (IN-10). A deletion is
    always a stop. A modification inside the named group is the deployment's own business.
    """
    if not isinstance(what_if, dict) or ("status" not in what_if and "changes" not in what_if):
        return ["there is no preview to read"]
    problems: list[str] = []
    status = what_if.get("status")
    if status is not None and str(status).lower() != "succeeded":
        problems.append("the preview did not succeed")
    allowed = {group.lower() for group in [resource_group, *allowed_groups]}
    for item in what_if.get("changes", []):
        match = RESOURCE_GROUP.search(str(item.get("resourceId", "")))
        if not match:
            problems.append("a change has no resource group in its id")
            continue
        if match.group(1).lower() not in allowed:
            problems.append("a change falls outside the named resource group")
        if str(item.get("changeType", "")).lower() == "delete":
            problems.append("the preview would delete a resource")
    return problems


# ---- The smoke check -----------------------------------------------------------------------------


def synthetic_profile(data: dict[str, Any], identifiers: dict[str, Any]) -> dict[str, Any]:
    """Derive a paired, development-only mock and broker configuration."""
    app = data["applications"]
    if (
        data["environment"] != "development"
        or app["profile"] != "development"
        or app["modelAdapter"] != "scripted"
        or app["sources"] != []
        or data["shared"]["deployMockSource"] is not False
        or "pricing" in identifiers.get("sourceUrls", {})
    ):
        raise ValueError("Unexpected development settings")
    return {
        **data,
        "shared": {**data["shared"], "deployMockSource": True},
        "applications": {
            **app,
            "sources": [{"name": "pricing", "adapter": "http-contract", "data": "synthetic"}],
        },
    }


def front_door(value: str) -> str:
    if not re.fullmatch(r"https://[A-Za-z0-9][A-Za-z0-9.-]*/?", value):
        raise ValueError("Expected an HTTPS origin")
    return value.rstrip("/")


def smoke_problems(
    anonymous: tuple[int, str],
    authenticated: tuple[int, str],
    expected_code: str,
    expected_status: int,
) -> list[str]:
    """Two things through the front door: an anonymous call is refused as unauthenticated, and
    a call with the pipeline's own valid token is refused with the code for an unregistered
    application. The second shows the token was read and accepted as genuine, that `studio`
    reached its records, and that the refusal works, with nothing registered in the Studio."""
    problems: list[str] = []
    if expected_code.startswith("<<"):
        problems.append("the expected refusal code is still a placeholder: lane 7C fixes it")
    if anonymous[0] != 401:
        problems.append("an anonymous call was not refused as unauthenticated")
    status, body = authenticated
    if status != expected_status:
        problems.append("the pipeline's own token was not refused with the expected status")
    else:
        try:
            code = json.loads(body).get("code")
        except (ValueError, AttributeError):
            code = None
        if code != expected_code:
            problems.append("the refusal does not carry the code for an unregistered application")
    return problems


def _request(url: str, token: str | None) -> tuple[int, str]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    request = urllib.request.Request(url, headers=headers, method="GET")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # a refusal is not followed
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.read(262145).decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read(262145).decode("utf-8", "replace")


def _token(audience: str) -> str:
    """The pipeline's own token, from the signed-in service connection. Held in memory only."""
    done = subprocess.run(
        [
            "az",
            "account",
            "get-access-token",
            "--resource",
            audience,
            "--query",
            "accessToken",
            "--output",
            "tsv",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0 or not done.stdout.strip():
        raise SystemExit("could not obtain the pipeline's own token")
    return done.stdout.strip()


# ---- Parameter files ------------------------------------------------------------------------------


def template_parameters(template_text: str) -> dict[str, bool]:
    """Each parameter a Bicep file declares, and whether it has a default."""
    return {match.group(1): bool(match.group(2)) for match in PARAM_LINE.finditer(template_text)}


def arm_parameters(
    env_file: dict[str, Any], section: str, template_text: str, identifiers: dict[str, Any]
) -> dict[str, Any]:
    """The parameters of one template: the switches and sizes the environment's file holds for
    it, plus the identifiers the pipeline passes in. An identifier may not override a switch,
    and a parameter the template needs and nobody answered is named, never valued."""
    declared = template_parameters(template_text)
    values: dict[str, Any] = {}
    for key, value in {**env_file.get("shared", {}), **env_file.get(section, {})}.items():
        if key in declared:
            values[key] = value
    if "environment" in declared:
        values["environment"] = env_file["environment"]
    for key, value in identifiers.items():
        if key not in declared:
            continue
        if key in values:
            raise ParameterError(
                f"'{key}' is a switch in the environment's file and may not be passed in"
            )
        values[key] = value
    missing = sorted(
        name for name, has_default in declared.items() if not has_default and name not in values
    )
    if missing:
        raise ParameterError("nothing answers: " + ", ".join(missing))
    return {
        "$schema": SCHEMA,
        "contentVersion": "1.0.0.0",
        "parameters": {k: {"value": v} for k, v in values.items()},
    }


def parse_settings(items: list[str]) -> dict[str, Any]:
    """`NAME=JSON` pairs, or `NAME=@file` to read the JSON from a file."""
    values: dict[str, Any] = {}
    for item in items:
        name, separator, raw = item.partition("=")
        if not separator or not name:
            raise ParameterError("a --set value is NAME=JSON")
        values[name] = (
            json.loads(Path(raw[1:]).read_text()) if raw.startswith("@") else json.loads(raw)
        )
    return values


# ---- Packages --------------------------------------------------------------------------------------


def provenance(files: list[Path], commit: str, build_id: str, pipeline: str) -> dict[str, Any]:
    subjects = []
    for path in sorted(files, key=lambda item: item.name):
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        subjects.append({"name": path.name, "sha256": digest.hexdigest()})
    return {
        "format": "studio.provenance/1",
        "commit": commit,
        "build": build_id,
        "pipeline": pipeline,
        "subjects": subjects,
    }


# ---- Command line -----------------------------------------------------------------------------------


def _fail(problems: list[str]) -> int:
    for problem in problems:
        print(f"Stop: {problem}")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("check-images")
    check.add_argument("--images", required=True, type=Path)
    check.add_argument("--environment", choices=("development", "test", "production"))

    commit = commands.add_parser("check-commit")
    commit.add_argument("--file", required=True, type=Path)

    offline = commands.add_parser("offline-inputs")
    offline.add_argument("--cache", required=True)
    offline.add_argument("--ui-platform", required=True)

    pin = commands.add_parser("base-pin")
    pin.add_argument("--name", required=True, choices=("pythonBase", "uvBase"))

    expand = commands.add_parser("expand-images")
    expand.add_argument("--images", required=True, type=Path)
    expand.add_argument(
        "--environment", required=True, choices=("development", "test", "production")
    )
    expand.add_argument("--out", required=True, type=Path)

    eligible = commands.add_parser("eligible-images")
    eligible.add_argument("--images", required=True, type=Path)
    eligible.add_argument(
        "--environment", required=True, choices=("development", "test", "production")
    )
    eligible.add_argument("--out", required=True, type=Path)

    wheels = commands.add_parser("mock-wheels")
    wheels.add_argument("--path", required=True)

    sources = commands.add_parser("check-sources")
    sources.add_argument("--environment-file", required=True, type=Path)
    sources.add_argument(
        "--environment", required=True, choices=("development", "test", "production")
    )
    sources.add_argument("--identifiers", required=True, type=Path)
    sources.add_argument("--images", required=True, type=Path)

    image_id = commands.add_parser("check-image-id")
    image_id.add_argument("--file", required=True, type=Path)

    platform = commands.add_parser("check-platform")
    platform.add_argument("--file", required=True, type=Path)

    bind = commands.add_parser("record-binding")
    bind.add_argument("--out", required=True, type=Path)
    bind.add_argument("--name", required=True)
    bind.add_argument("--image-id-file", required=True, type=Path)
    bind.add_argument("--reference", required=True)
    bind.add_argument("--commit", required=True)
    bind.add_argument("--platform", required=True)

    bindings = commands.add_parser("check-bindings")
    bindings.add_argument("--bindings", required=True, type=Path)
    bindings.add_argument("--images", required=True, type=Path)
    bindings.add_argument("--commit-file", required=True, type=Path)
    bindings.add_argument("--platform", required=True)
    bindings.add_argument("--environment", choices=("development", "test", "production"))

    guard = commands.add_parser("what-if-guard")
    guard.add_argument("--what-if", required=True, type=Path)
    guard.add_argument("--resource-group", required=True)
    guard.add_argument("--allowed-group", action="append", default=[])

    build = commands.add_parser("parameters")
    build.add_argument("--environment-file", required=True, type=Path)
    build.add_argument("--section", required=True, choices=("foundation", "access", "applications"))
    build.add_argument("--template", required=True, type=Path)
    build.add_argument("--identifiers", required=True, type=Path)
    build.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="NAME=JSON",
        help="a value only this run knows, such as the phase or the images; @file reads the JSON from a file",
    )
    build.add_argument("--out", required=True, type=Path)

    smoke = commands.add_parser("smoke")
    smoke.add_argument("--base-url", required=True)
    smoke.add_argument("--audience", required=True)
    smoke.add_argument("--path", default="/api/capabilities")
    smoke.add_argument("--expected-status", type=int, default=403)
    smoke.add_argument("--expected-code", default="application_not_registered")

    profile = commands.add_parser("synthetic-profile")
    profile.add_argument("--environment", choices=["development"], required=True)
    profile.add_argument("--environment-file", required=True, type=Path)
    profile.add_argument("--identifiers", required=True, type=Path)
    profile.add_argument("--out", required=True, type=Path)
    package = commands.add_parser("provenance")
    package.add_argument("--out", required=True, type=Path)
    package.add_argument("--commit", required=True)
    package.add_argument("--build", required=True)
    package.add_argument("--pipeline", required=True)
    package.add_argument("files", nargs="+", type=Path)

    args = parser.parse_args(argv)

    if args.command == "check-images":
        return _fail(image_problems(json.loads(args.images.read_text()), args.environment))
    if args.command == "check-sources":
        return _fail(
            source_problems(
                json.loads(args.environment_file.read_text()),
                args.environment,
                json.loads(args.identifiers.read_text()),
                json.loads(args.images.read_text()),
            )
        )
    if args.command == "eligible-images":
        try:
            kept = eligible_images(json.loads(args.images.read_text()), args.environment)
        except ParameterError as error:
            return _fail([str(error)])
        args.out.write_text(json.dumps(kept, indent=2) + "\n")
        return 0
    if args.command == "mock-wheels":
        return _fail(mock_wheels_problems(args.path))
    if args.command == "offline-inputs":
        return _fail(offline_cache_problems(args.cache) + platform_problems(args.ui_platform))
    if args.command == "base-pin":
        try:
            print(base_pins()[args.name])
        except ParameterError as error:
            return _fail([str(error)])
        return 0
    if args.command == "expand-images":
        try:
            expanded = deployment_images(json.loads(args.images.read_text()), args.environment)
        except ParameterError as error:
            return _fail([str(error)])
        args.out.write_text(json.dumps(expanded, indent=2) + "\n")
        return 0
    if args.command == "check-image-id":
        return _fail(image_id_problems(args.file.read_text()))
    if args.command == "check-platform":
        return _fail(platform_problems(args.file.read_text()))
    if args.command == "record-binding":
        try:
            record_binding(
                args.out,
                args.name,
                args.image_id_file.read_text().strip(),
                args.reference,
                args.commit,
                args.platform,
            )
        except ParameterError as error:
            return _fail([str(error)])
        return 0
    if args.command == "check-bindings":
        return _fail(
            binding_problems(
                json.loads(args.bindings.read_text()),
                json.loads(args.images.read_text()),
                args.commit_file.read_text(),
                args.platform,
                args.environment,
            )
        )
    if args.command == "check-commit":
        return _fail(commit_problems(args.file.read_text()))
    if args.command == "what-if-guard":
        return _fail(
            what_if_problems(
                json.loads(args.what_if.read_text()), args.resource_group, args.allowed_group
            )
        )
    if args.command == "parameters":
        try:
            identifiers = json.loads(args.identifiers.read_text())
            identifiers.update(parse_settings(args.set))
            arm = arm_parameters(
                json.loads(args.environment_file.read_text()),
                args.section,
                args.template.read_text(),
                identifiers,
            )
        except ParameterError as error:
            return _fail([str(error)])
        args.out.write_text(json.dumps(arm, indent=2) + "\n")
        return 0
    if args.command == "synthetic-profile":
        try:
            data = synthetic_profile(
                json.loads(args.environment_file.read_text()),
                json.loads(args.identifiers.read_text()),
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            return _fail(
                [
                    "the synthetic profile requires an unmodified development profile and no source URL"
                ]
            )
        args.out.write_text(json.dumps(data, indent=2) + "\n")
        return 0
    if args.command == "smoke":
        try:
            url = front_door(args.base_url) + args.path
        except ValueError:
            return _fail(["expected the HTTPS origin of Studio"])
        anonymous = _request(url, None)
        authenticated = _request(url, _token(args.audience))
        problems = smoke_problems(
            anonymous, authenticated, args.expected_code, args.expected_status
        )
        if not problems:
            print(
                "Smoke check passed: anonymous refused, and the pipeline's own token refused as an unregistered application"
            )
        return _fail(problems)
    if args.command == "provenance":
        record = provenance(args.files, args.commit, args.build, args.pipeline)
        args.out.write_text(json.dumps(record, indent=2) + "\n")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
