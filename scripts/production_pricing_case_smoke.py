"""Pricing review version 2's example cases on a production-shaped Studio (lane 9B).

A standalone check for the built image: it needs only the standard library and the packages
installed in the image, reads no repository file, opens no socket, and writes only a throwaway
store in the system's temporary folder. It refuses to import every module the production image
leaves out (the synthetic data package of 06-SPECS section 12, the fixture identities, the local
server and the developer tools), so the same run proves the same thing locally, where they exist.

The hosted API sees a disposable store with fixture identities disabled. Its deployment
identity registers shipped parts, which wait for the release owner. An offline synthetic
issuer signs separate analyst and release-owner tokens. The installed validator checks their
signatures and claims, and the API applies their real role permissions. The harness proves
local case execution and activation. Live service startup and tenant sign-in are separate.

In order, it checks:

1. the shipped type packs load and validate, and pricing review version 2 is offered with its
   installed case runner;
2. the release owner approves the shipped parts; an analyst creates a version 2 workflow and runs
   its example cases through the Studio's own routes: every case runs on the type's recorded
   examples and passes;
3. a changed expectation fails, with the route still worked out from the source answers;
4. a case naming a request with no recorded example fails with ``pricing_case_unrecorded``;
5. the analyst runs and confirms the passing cases and submits the version, and an independent
   release owner activates it, which runs the frozen cases again. Where activation needs a
   certification record, as the production profile does, the release owner enters a synthetic
   one first.

Prints one JSON object. Exits 0 when every check passes, 1 when a check fails, 2 when the
Studio cannot be loaded at all.

Run: ``python production_pricing_case_smoke.py`` (inside the image or a checkout).
"""

import base64
import hashlib
import importlib.abc
import json
import os
import random
import secrets
import sys
import tempfile
import traceback
from datetime import date
from pathlib import Path
from time import time
from typing import Any

# Every module the production image removes (scripts/prepare_hosted_dependencies.py).
EXCLUDED = (
    "workflow_studio_server.server",
    "workflow_studio_server.demo_identities",
    "workflow_studio_server.developer",
    "workflow_studio_server.developer_tools",
    "workflow_studio_server.offline",
    "workflow_studio_synthetic",
    "workflow_studio_synthetic.cases",
    "workflow_studio_synthetic.read_broker",
    "workflow_studio_server.mock_source",
    "workflow_studio_server.pricing_v2.fixture_source",
    "workflow_studio_server.pricing_v2.cases",
    "workflow_studio_sdk.cli",
)
WORKFLOW = "pricing-v2-production-smoke"
ANALYST = "00000000-0000-4000-8000-000000000001"
OWNER = "00000000-0000-4000-8000-000000000002"
TENANT = "00000000-0000-4000-8000-000000000003"
AUDIENCE = "00000000-0000-4000-8000-000000000004"
SCOPE = "Studio.Use"
HOST = "studio.example.invalid"
ORIGIN = f"https://{HOST}"
EXPONENT = 65537
KEY_ID = "pc13-smoke-key"
UNRECORDED_REQUEST = "SYN-ACR-000000000000000000ff"


class _Excluded(importlib.abc.MetaPathFinder):
    """Refuse each module the production image leaves out, as that image would."""

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> None:
        if any(name == module or name.startswith(module + ".") for module in EXCLUDED):
            raise ModuleNotFoundError(f"{name} is not part of the production image", name=name)
        return None


class Failed(Exception):
    pass


def _check(condition: bool, what: str) -> None:
    if not condition:
        raise Failed(what)


def _results(answer: dict[str, Any]) -> list[dict[str, Any]]:
    return list(answer["run"]["results"])


def _prime(rng: random.Random) -> int:
    # A fixed test seed keeps the synthetic signing key reproducible. Use the same
    # Miller-Rabin prime check as the offline Entra token tests.
    while True:
        value = (3 << 1022) | rng.getrandbits(1022) | 1
        if (value - 1) % EXPONENT == 0:
            continue
        odd = value - 1
        shifts = 0
        while not odd % 2:
            odd //= 2
            shifts += 1
        for _ in range(24):
            witness = pow(rng.randrange(2, value - 1), odd, value)
            if witness in (1, value - 1):
                continue
            for _ in range(shifts - 1):
                witness = pow(witness, 2, value)
                if witness == value - 1:
                    break
            else:
                break
        else:
            return value


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _signed_token(subject: str, role: str, modulus: int, private: int) -> str:
    now = int(time())
    header = {"alg": "RS256", "kid": KEY_ID}
    claims = {
        "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0",
        "tid": TENANT,
        "aud": AUDIENCE,
        "scp": SCOPE,
        "oid": subject,
        "roles": [role],
        "nbf": now - 10,
        "exp": now + 120,
    }
    message = ".".join(_b64(json.dumps(value).encode()) for value in (header, claims))
    suffix = bytes.fromhex("3031300d060960864801650304020105000420")
    suffix += hashlib.sha256(message.encode()).digest()
    size = modulus.bit_length() // 8
    encoded = b"\x00\x01" + b"\xff" * (size - len(suffix) - 3) + b"\x00" + suffix
    signature = pow(int.from_bytes(encoded, "big"), private, modulus).to_bytes(size, "big")
    return f"{message}.{_b64(signature)}"


def run(work: Path, steps: list[dict[str, Any]]) -> None:
    from fastapi.testclient import TestClient
    from workflow_studio_server import entra, hosted, type_packs
    from workflow_studio_server.profiles import read_profile
    from workflow_studio_server.runtime import Studio

    def step(name: str, **detail: Any) -> None:
        steps.append({"step": name, "ok": True, **detail})

    # 1. The shipped packs, as the server checks them before it opens a workspace.
    type_packs.validate()
    pack = type_packs.get("pricing-review", 2)
    _check(pack is not None and pack.case_runner is not None, "version 2 has no case runner")
    assert pack is not None
    step("packs-validated", type_pin=pack.descriptor.pin().digest, cases=len(pack.cases))

    key = secrets.token_bytes(32)
    studio = Studio(work / "smoke.sqlite", key_provider=lambda: key, fixtures=False)
    try:
        team = entra.TEAM
        _check(studio.get("principal", ANALYST, team, required=False) is None, "seeded people")
        # Exercise the installed hosted API with a disposable store and independently
        # signed tokens. The real production dependency loader has a separate check.
        rng = random.Random("production-pricing-smoke-tokens")
        first, second = _prime(rng), _prime(rng)
        modulus = first * second
        private = pow(EXPONENT, -1, (first - 1) * (second - 1))
        config = hosted.HostedConfig(
            sign_in_mode="entra-token",
            listen_host="127.0.0.1",
            port=8080,
            allowed_hosts=(HOST,),
            public_origin=ORIGIN,
            database=None,
            model_adapter="none",
            token=hosted.TokenSettings(TENANT, AUDIENCE, SCOPE, AUDIENCE, False),
            profile=read_profile(os.environ, "STUDIO_PROFILE"),
        )
        ui = work / "ui"
        ui.mkdir()
        (ui / "index.html").write_text("<title>Synthetic pricing smoke</title>")
        app = hosted.create_hosted_app(
            config,
            studio,
            ui_directory=ui,
            worker=False,
            signing_keys=lambda: {KEY_ID: (modulus, EXPONENT)},
        )
        clients: list[TestClient] = []

        def person(subject: str, role: str) -> TestClient:
            client = TestClient(app, base_url=ORIGIN)
            clients.append(client)
            client.headers["Authorization"] = (
                f"Bearer {_signed_token(subject, role, modulus, private)}"
            )
            return client

        def ok(response: Any, what: str) -> Any:
            _check(response.status_code < 300, f"{what}: {response.status_code} {response.text}")
            return response.json()

        try:
            analyst, owner = person(ANALYST, "Analyst"), person(OWNER, "ReleaseOwner")
            valid = analyst.headers["Authorization"]
            signed, signature = valid.rsplit(".", 1)
            changed = ("A" if signature[0] != "A" else "B") + signature[1:]
            refused = analyst.get("/api/catalog", headers={"Authorization": f"{signed}.{changed}"})
            _check(refused.status_code == 401, "a changed token signature was accepted")
            # 2. The release owner approves the shipped operations and rule versions that wait
            # for a person, then the analyst's normal path, through the Studio's own routes.
            approved = 0
            for record in ok(owner.get("/api/catalog"), "read the catalog"):
                if record["status"] == "draft":
                    operation = record["operation"]["id"]
                    ok(owner.post(f"/api/operations/{operation}/approve"), f"approve {operation}")
                    approved += 1
            for rule in ok(owner.get("/api/logic/approvals"), "read the rule approvals"):
                if rule["status"] != "approved":
                    ok(
                        owner.post(
                            f"/api/logic/definitions/{rule['logic_id']}/versions/"
                            f"{rule['version']}/approval",
                            json={"digest": rule["digest"]},
                        ),
                        f"approve {rule['logic_id']}",
                    )
                    approved += 1
            _check(approved > 0, "no shipped part was waiting for a release owner")
            step("shipped-parts-approved", count=approved)
            ok(
                analyst.post(
                    "/api/workflow-types/pricing-review/workflows",
                    params={"version": 2},
                    json={
                        "id": WORKFLOW,
                        "name": "Pricing production smoke",
                        "optional": ["extract", "summarise"],
                    },
                ),
                "create the version 2 workflow",
            )
            path = f"/api/workflows/{WORKFLOW}/cases"
            panel = ok(analyst.get(path, params={"revision": 1}), "read its example cases")
            cases = panel["cases"]
            _check(len(cases) == len(pack.cases), "the example cases are not the pack's")
            tested = ok(
                analyst.post(f"{path}/test", json={"revision": 1, "cases": cases}),
                "run the example cases",
            )
            results = _results(tested)
            _check(all(r["passed"] for r in results), f"an example case failed: {results}")
            step(
                "analyst-cases-pass",
                routes={r["name"]: r["observed"]["route"] for r in results},
            )

            # 3. A changed expectation fails; the route is still the one the answers give.
            changed = json.loads(json.dumps(cases))
            first = changed[0]
            seen = results[0]["observed"]["route"]
            wrong = next(
                route
                for route in ("senior-review", "standard-review", "return-to-preparer")
                if route != seen
            )
            first["expected"]["route"] = wrong
            judged = _results(
                ok(
                    analyst.post(f"{path}/test", json={"revision": 1, "cases": changed}),
                    "run a changed expectation",
                )
            )
            _check(not judged[0]["passed"], "a changed expectation passed")
            _check(judged[0]["observed"]["route"] == seen, "the observed route changed")
            _check(all(r["passed"] for r in judged[1:]), "an unchanged case failed")
            step("changed-expectation-fails", case=first["name"], expected=wrong, observed=seen)

            # 4. A request with no recorded example is not run, and says why.
            unrecorded = json.loads(json.dumps(cases))
            unrecorded[0]["form"] = {"request_id": UNRECORDED_REQUEST}
            judged = _results(
                ok(
                    analyst.post(f"{path}/test", json={"revision": 1, "cases": unrecorded}),
                    "run an unrecorded request",
                )
            )
            reasons = json.dumps(judged[0])
            _check(not judged[0]["passed"], "an unrecorded request passed")
            _check("pricing_case_unrecorded" in reasons, f"no unrecorded code: {reasons}")
            step("unrecorded-request-fails", case=judged[0]["name"])

            # 5. Confirm, submit, and an independent release owner activates. Confirmation is of
            # the latest results, so the passing cases run once more first.
            tested = ok(
                analyst.post(f"{path}/test", json={"revision": 1, "cases": cases}),
                "run the example cases again",
            )
            _check(all(r["passed"] for r in _results(tested)), "an example case failed")
            ok(
                analyst.post(
                    f"{path}/confirm",
                    json={
                        "revision": 1,
                        "results_digest": tested["run"]["results_digest"],
                        "summary_digest": tested["summary"]["digest"],
                    },
                ),
                "confirm the cases",
            )
            release = ok(
                analyst.post(f"/api/workflows/{WORKFLOW}/publish", json={"revision": 1}),
                "submit the version",
            )
            # The production profile activates a certified type only with a full certification
            # record, which a release owner enters; elsewhere none is needed.
            setting = ok(owner.get("/api/certifications"), "read the certification setting")
            if setting["mode"] != "off":
                ok(
                    owner.post(
                        "/api/certifications",
                        json={
                            "type_id": "pricing-review",
                            "version": 2,
                            "process_owner": "Synthetic process owner",
                            "security_reviewer": "Synthetic security reviewer",
                            "signed_on": date.today().isoformat(),
                            "filed_at": "Synthetic smoke record, not a real certification",
                        },
                    ),
                    "enter the type's certification record",
                )
            activated = ok(owner.post(f"/api/releases/{release['id']}/activate"), "activate")
            _check(activated.get("status") == "active", f"not active: {activated}")
            step("activated", release=release["id"], certification=setting["mode"])
        finally:
            for client in clients:
                client.close()
    finally:
        studio.close()


def main() -> int:
    sys.meta_path.insert(0, _Excluded())
    steps: list[dict[str, Any]] = []
    report: dict[str, Any] = {"passed": False, "steps": steps, "excluded": list(EXCLUDED)}
    code = 1
    try:
        with tempfile.TemporaryDirectory(prefix="workflow-studio-smoke-") as folder:
            run(Path(folder), steps)
        report["passed"] = True
        code = 0
    except Failed as failure:
        report["failure"] = str(failure)[:2000]
    except Exception as error:  # The Studio itself could not load or run.
        report["error"] = f"{type(error).__name__}: {error}"[:2000]
        report["where"] = traceback.format_exc(limit=-4)[-2000:]
        code = 2
    print(json.dumps(report, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
