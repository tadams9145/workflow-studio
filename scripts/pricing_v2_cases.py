"""Run the 43 synthetic cases through pricing review version 2 and judge them against the key.

Two runs, both local and synthetic, with no network and no model:

- ``release``: in a throwaway workspace under ``.demo-tmp/``, an analyst creates a version 2
  workflow, runs and confirms its example cases and publishes it, and an independent release
  owner activates it, all through the Studio's normal routes. The 43 cases then run on that
  active release: its pinned, approved guideline table (9C), lane 9A's source and lane 9I's
  extraction (``cases.run_release``). This is PC-21's acceptance run.
- ``local``: the pack's own rules on the corpus source, with the scripted extraction, kept as
  the reference for the rules alone.

Prints one JSON object. Exits 1 unless both runs give 43 of 43.
"""

import json
import secrets
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "packages/workflow-studio-sdk/src"), str(ROOT)]

from fastapi.testclient import TestClient  # noqa: E402
from workflow_studio_server import demo_identities  # noqa: E402
from workflow_studio_server.api import create_app  # noqa: E402
from workflow_studio_server.pricing_v2 import cases  # noqa: E402
from workflow_studio_server.runtime import Studio  # noqa: E402
from workflow_studio_synthetic import answer_key_bytes  # noqa: E402

WORKFLOW = "pricing-v2-acceptance"


def _summary(results: list[cases.CaseResult]) -> dict[str, object]:
    return {
        "passed": sum(r.passed for r in results),
        "total": len(results),
        "failed": [
            {"case": r.ordinal, "expected": list(r.expected), "observed": list(r.observed)}
            for r in results
            if not r.passed
        ],
    }


def _activated(studio: Studio, stack: ExitStack) -> dict[str, str]:
    app = create_app(studio)

    def person(subject: str) -> TestClient:
        client = stack.enter_context(TestClient(app))
        token, _ = app.state.sessions.mint("lab", subject)
        client.cookies.set("studio_session", token)
        client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
        return client

    def ok(response, what: str):  # type: ignore[no-untyped-def]
        if response.status_code >= 300:
            raise SystemExit(f"{what} was refused: {response.text}")
        return response.json()

    analyst, owner = person("analyst"), person("release-owner")
    ok(
        analyst.post(
            "/api/workflow-types/pricing-review/workflows",
            params={"version": 2},
            json={
                "id": WORKFLOW,
                "name": "Pricing acceptance",
                "optional": ["extract", "summarise"],
            },
        ),
        "Creating the version 2 workflow",
    )
    path = f"/api/workflows/{WORKFLOW}/cases"
    panel = ok(analyst.get(path, params={"revision": 1}), "Reading its cases")
    state = ok(
        analyst.post(f"{path}/test", json={"revision": 1, "cases": panel["cases"]}),
        "Running its cases",
    )
    ok(
        analyst.post(
            f"{path}/confirm",
            json={
                "revision": 1,
                "results_digest": state["run"]["results_digest"],
                "summary_digest": state["summary"]["digest"],
            },
        ),
        "Confirming its cases",
    )
    release = ok(
        analyst.post(f"/api/workflows/{WORKFLOW}/publish", json={"revision": 1}), "Publishing"
    )
    ok(owner.post(f"/api/releases/{release['id']}/activate"), "Activating")
    return {"release_id": release["id"], "workflow_id": WORKFLOW}


def main() -> int:
    key = json.loads(answer_key_bytes())
    scratch = ROOT / ".demo-tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as folder, ExitStack() as stack:
        store_key = secrets.token_bytes(32)
        studio = Studio(Path(folder) / "cases.sqlite", key_provider=lambda: store_key)
        stack.callback(studio.close)
        demo_identities.seed_demo(studio, "lab")
        release = _activated(studio, stack)
        on_release = cases.judge(cases.run_release(studio, "lab", "release-owner", WORKFLOW), key)
    local = cases.judge(cases.run_corpus(), key)
    report = {
        "key": key["suite"],
        "release": {**_summary(on_release), **release},
        "local": _summary(local),
    }
    print(json.dumps(report, indent=2))
    return 0 if report["release"]["passed"] == 43 and report["local"]["passed"] == 43 else 1


if __name__ == "__main__":
    raise SystemExit(main())
