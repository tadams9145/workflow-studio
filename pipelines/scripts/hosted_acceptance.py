"""Validate synthetic evidence offline or perform an explicit read-only development check."""

import argparse
import json
import re
import sys
from http.client import HTTPException
from pathlib import Path

from . import pipeline_support as support
from .platform_plan import require, unique
from .rehearsal_readback import readback_decisions

ORIGIN = re.compile(
    r"https://[a-z][a-z0-9-]{0,30}[a-z0-9]\.[a-z0-9-]+\.[a-z0-9-]+\.azurecontainerapps\.io"
)


def validate(origin, evidence):
    """Check the complete record before even the first anonymous GET."""
    require(ORIGIN.fullmatch(origin), "development Studio origin")
    require(evidence.keys() == {"pricing", "invoice"}, "pair")
    for kind, pair in evidence.items():
        require(pair.keys() == {"release_id", "release_digest", "approved", "returned"}, "release")
        require(re.fullmatch("rel_[a-f0-9]{24}", pair["release_id"]), "release")
        require(re.fullmatch("[a-f0-9]{64}", pair["release_digest"]), "release digest")
        if kind == "pricing":
            formats = {
                "run_id": "pr2-[a-f0-9]{32}",
                "reference": "adm-[a-f0-9]{32}",
                "request_id": "SYN-ACR-[a-f0-9]{20}",
            }
        else:
            formats = {"run_id": "run_[a-f0-9]{24}", "invoice_id": "INV-10[0-9]"}
        for field in formats:
            require(pair["approved"][field] != pair["returned"][field], "distinct samples")
        for decision in ("approved", "returned"):
            keys = dict(formats)
            if decision == "approved":
                keys["result_sha256"] = "[a-f0-9]{64}"
            item = pair[decision]
            require(item.keys() == keys.keys(), "fields")
            for key, pattern in keys.items():
                require(re.fullmatch(pattern, item[key]), "field format")


def verify(origin, evidence, smoke, registered, read):
    validate(origin, evidence)
    require(
        smoke != registered
        and all(
            isinstance(t, str) and re.fullmatch("[A-Za-z0-9._~-]+", t) for t in (smoke, registered)
        ),
        "separate credentials",
    )
    count = 0

    def get(url, token):
        nonlocal count
        require(url.startswith(origin + "/"), "origin changed")
        count += 1
        return read(url, token)

    for path in ("/healthz", "/healthz?probe=ready"):
        require(get(origin + path, None) == (200, ""), "probe")
    path = origin + "/api/capabilities"
    anon = get(path, None)
    require(anon[0] == 401, "anonymous refusal")
    require(
        not support.smoke_problems(anon, get(path, smoke), "application_not_registered", 403),
        "identity refusal",
    )
    readback_decisions(origin, registered, evidence, request=get)
    require(count == 10, "incomplete readback")
    return {"passed": True, "reads": count, "decisions_checked": 4}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", required=True, type=Path)
    parser.add_argument("--read-development", action="store_true")
    parser.add_argument("--expected-origin", help="Independently verified development origin.")
    args = parser.parse_args(argv)
    try:
        record = json.loads(args.record.read_text(), object_pairs_hook=unique)
        require(
            record.keys() == {"environment", "origin", "decisions"}
            and record["environment"] == "development",
            "record",
        )
        origin = record["origin"]
        validate(origin, record["decisions"])
        if not args.read_development:
            require(args.expected_origin is None, "unexpected flag")
            print("Evidence format checked offline. No hosted checks performed.")
            return 0
        require(
            args.expected_origin == origin and not sys.stdin.isatty(),
            "verified origin and private input required",
        )
        credentials = json.loads(sys.stdin.buffer.read(65537), object_pairs_hook=unique)
        require(credentials.keys() == {"smoke", "registered"}, "credential fields")
        report = verify(
            origin,
            record["decisions"],
            credentials["smoke"],
            credentials["registered"],
            support._request,
        )
    except (
        OSError,
        HTTPException,
        KeyError,
        AttributeError,
        ValueError,
        TypeError,
        RecursionError,
    ):
        print(
            "Acceptance incomplete. Check the private record, origin, roles and endpoint status.",
            file=sys.stderr,
        )
        return 1
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
