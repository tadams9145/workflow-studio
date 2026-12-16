#!/usr/bin/env python3
"""Qualify a locally built synthetic mock source by its immutable Docker image ID."""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
COMMAND = [
    "python",
    "-m",
    "workflow_studio_server.mock_source",
    "--host",
    "0.0.0.0",
    "--port",
    "8080",
]
IMAGE_CONFIG = (
    '{"id":{{json .Id}},"platform":"{{.Os}}/{{.Architecture}}",'
    '"user":{{json (index .Config "User")}},"entrypoint":{{json (index .Config "Entrypoint")}},'
    '"cmd":{{json (index .Config "Cmd")}},"healthcheck":{{with index .Config "Healthcheck"}}'
    '{{json (index . "Test")}}{{else}}null{{end}}}'
)
PROBE_COMMAND = (
    "import sys; scope = {'__name__': 'mock_source_image_probe'}; "
    "exec(compile(sys.stdin.read(), '<mock-source-probe>', 'exec'), scope); "
    "scope['probe_running_service']()"
)
EVIDENCE = re.compile(
    r"14 reads; 43 edition digests \([0-9a-f]{64}\); "
    r"24 attachment digests \([0-9a-f]{64}\)"
)


class CheckError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise CheckError(message)


def check_contract(client):
    # These are the image's installed read contract and generated fixture, reached
    # independently of the server dispatcher. The host only needs the stdlib.
    from pydantic import AwareDatetime, TypeAdapter, ValidationError
    from workflow_studio_server.broker.pricing_source import (
        AS_OF_HEADER,
        DATA_HEADER,
        FILE_LIMIT,
        JSON_LIMIT,
        READS,
        VERSION_HEADER,
    )
    from workflow_studio_synthetic.cases import build_corpus, content_digest
    from workflow_studio_synthetic.cases.contracts import request_wire
    from workflow_studio_synthetic.cases.corpus import SOURCE_VERSION

    timestamp = TypeAdapter(AwareDatetime)

    def request(method, path, status=200, limit=JSON_LIMIT, params=None):
        with client.stream(method, path, params=params) as response:
            require(response.status_code == status, f"Unexpected status for {method} {path}.")
            require(
                response.headers.get(DATA_HEADER) == "synthetic",
                f"Missing synthetic mark on {path}.",
            )
            require(
                response.headers.get(VERSION_HEADER) == SOURCE_VERSION,
                f"Wrong source version on {path}.",
            )
            try:
                timestamp.validate_python(response.headers.get(AS_OF_HEADER))
            except ValidationError:
                raise CheckError(f"Invalid observation time on {path}.") from None
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=16_384):
                require(len(body) + len(chunk) <= limit, f"Response too large on {path}.")
                body.extend(chunk)
            return bytes(body), response.headers

    seen = set()

    def read(name, **params):
        contract = READS[name]
        path = f"/v1/{name}"
        limit = FILE_LIMIT if contract.output is None else JSON_LIMIT
        body, headers = request("GET", path, limit=limit, params=contract.parameters(**params))
        seen.add(name)
        if contract.output is None:
            return body, headers.get("Content-Type")
        require(headers.get("Content-Type") == "application/json", f"Wrong content type on {path}.")
        try:
            return contract.output.validate_json(body, strict=True)
        except ValidationError:
            raise CheckError(f"Invalid response shape on {path}.") from None

    health, headers = request("GET", "/healthz")
    require(headers.get("Content-Type") == "application/json", "Wrong health content type.")
    require(json.loads(health) == {"status": "ok"}, "Unexpected health response.")
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        body, headers = request(method, "/v1/request", status=405)
        require(headers.get("Allow") == "GET" and not body, "Unexpected write refusal.")

    corpus = build_corpus()
    records = {(case.request.acr_id, case.request.edition): case.request for case in corpus.cases}
    materials = {material.attachment.artifact_ref: material for material in corpus.attachments}
    changed = read("requests-changed", since="2020-01-01T00:00:00Z")
    require(
        len(changed) == len(records) == 43
        and {(row.request_id, row.edition) for row in changed} == records.keys(),
        "Wrong synthetic edition set.",
    )

    edition_digests = []
    attachment_digests = []
    seen_attachments = set()
    line_fields = {"line_id", "item", "currency", "requested_price"}
    for request_id, edition in sorted(records):
        key = {"request_id": request_id, "edition": edition}
        record = records[request_id, edition]
        details = read("request", **key)
        lines = read("lines", **key)
        listing = read("attachments", **key)
        wire = request_wire(record)
        # Compare the edition fields that have direct counterparts in the read contract.
        expected = {
            "edition": edition,
            "agreement_id": record.agreement_id,
            "lines": wire["lines"],
            "attachments": [entry.artifact_ref for entry in record.attachments],
        }
        observed = {
            "edition": details.edition,
            "agreement_id": details.agreement_id,
            "lines": [
                {
                    **line.model_dump(include=line_fields),
                    "reference_price": line.current_price,
                    "category": line.change_type,
                }
                for line in lines
            ],
            "attachments": [entry.attachment_id for entry in listing],
        }
        digest = content_digest(observed)
        require(digest == content_digest(expected), "Synthetic edition digest mismatch.")
        edition_digests.append([request_id, edition, digest])

        for entry in listing:
            material = materials[entry.attachment_id]
            data, media = read("attachment", **key, attachment_id=entry.attachment_id)
            digest = sha256(data).hexdigest()
            require(
                digest
                == entry.bytes_digest
                == sha256(material.normalized_text.encode()).hexdigest()
                and len(data) == entry.size
                and media == entry.media_type == "text/plain"
                and entry.name == material.filename,
                "Synthetic attachment metadata or digest mismatch.",
            )
            attachment_digests.append([request_id, edition, entry.attachment_id, digest])
            seen_attachments.add(entry.attachment_id)

    sample = next(iter(records.values()))
    sample_key = {"request_id": sample.acr_id, "edition": sample.edition}
    agreement_key = {"agreement_id": sample.agreement_id}
    agreement = read("agreement", **agreement_key)
    details = read("request", **sample_key)
    read("status-history", **sample_key)
    read("approval-steps", **sample_key)
    read("postings", **sample_key)
    read("agreement-prices", **agreement_key, edition=sample.edition)
    read("open-changes", **agreement_key, edition=sample.edition)
    read("machine-rates", region=agreement.region)
    read("approval-levels")
    read("raiser", raiser_id=details.raiser_id)
    require(len(seen) == 14 and seen == READS.keys(), "Incomplete read coverage.")
    require(
        len(attachment_digests) == 24 and seen_attachments == materials.keys(),
        "Incomplete attachment coverage.",
    )
    return (
        f"14 reads; 43 edition digests ({content_digest(edition_digests)}); "
        f"24 attachment digests ({content_digest(attachment_digests)})"
    )


def probe_running_service():
    import httpx

    try:
        status = dict(
            line.split(":", 1) for line in Path("/proc/1/status").read_text().splitlines()
        )
        require(os.geteuid() == os.getegid() == 10001, "Wrong runtime probe identity.")
        require(
            status["Uid"].split() == status["Gid"].split() == ["10001"] * 4,
            "The default process did not run as the expected nonroot user.",
        )
        actual = Path("/proc/1/cmdline").read_bytes().removesuffix(b"\0").split(b"\0")
        require(actual == [argument.encode() for argument in COMMAND], "Wrong default process.")
        with httpx.Client(base_url="http://127.0.0.1:8080", trust_env=False, timeout=2) as client:
            deadline = monotonic() + 15
            while True:
                try:
                    with client.stream("GET", "/healthz"):
                        break
                except httpx.ConnectError:
                    require(monotonic() < deadline, "Mock source did not start.")
                    sleep(0.2)
            print(check_contract(client), flush=True)
    except CheckError as error:
        sys.exit(str(error))
    except (OSError, ValueError, httpx.HTTPError):
        sys.exit("Mock source runtime probe failed.")


def docker(*args, timeout=30, input_text=None):
    return subprocess.run(
        ["docker", *args],
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def checked(*args, **kwargs):
    try:
        result = docker(*args, **kwargs)
    except subprocess.TimeoutExpired:
        raise CheckError(f"Docker {args[0]} timed out.") from None
    require(result.returncode == 0, f"Docker {args[0]} failed with exit {result.returncode}.")
    return result.stdout.strip()


def check_image(image_id):
    require(IMAGE_ID.fullmatch(image_id), "Expected an immutable local image ID.")
    config = json.loads(checked("image", "inspect", "--format", IMAGE_CONFIG, image_id))
    platform = config.get("platform")
    require(
        config.get("id") == image_id
        and platform in {"linux/amd64", "linux/arm64"}
        and config.get("user") == "10001:10001"
        and not config.get("entrypoint")
        and config.get("cmd") == COMMAND
        and (config.get("healthcheck") or [])[:1] == ["CMD"],
        "Image does not have the standalone mock source runtime configuration.",
    )

    name = f"studio-mock-check-{uuid4().hex}"
    try:
        checked(
            "create",
            "--name",
            name,
            "--pull",
            "never",
            "--network",
            "none",
            "--read-only",
            # Emulated Linux needs temporary space even for the in-container probe.
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=32m",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            image_id,
        )
        checked("start", name)
        evidence = checked(
            "exec",
            "-i",
            name,
            "python",
            "-c",
            PROBE_COMMAND,
            input_text=Path(__file__).read_text(encoding="utf-8"),
            timeout=120,
        )
        require(
            EVIDENCE.fullmatch(evidence), "Mock source probe did not return qualification evidence."
        )
    finally:
        docker("rm", "-f", name)
        remaining = checked("container", "ls", "-aq", "--filter", f"name=^/{name}$")
        require(not remaining, "An owned mock source check container is still present.")
    return f"{platform}; {evidence}"


def interrupted(_signal, _frame):
    raise CheckError("Mock source image check interrupted.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image-id", required=True)
    args = parser.parse_args()
    if not IMAGE_ID.fullmatch(args.image_id):
        parser.error("--image-id must be an immutable local image ID (sha256:<64 lowercase hex>).")
    signal.signal(signal.SIGTERM, interrupted)
    try:
        evidence = check_image(args.image_id)
    except (CheckError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        message = str(error) if isinstance(error, CheckError) else type(error).__name__
        sys.exit(f"Mock source image check failed: {message}")
    print(f"Qualified mock source image {args.image_id} ({evidence}).")


if __name__ == "__main__":
    main()
