"""Build and install the separate fictional ACR business workflow."""

import argparse
from pathlib import Path

from workflow_studio_sdk import Client, ReleaseResponse, Scenario, WorkflowBundle
from workflow_studio_server.finance_domain import business_operations as operations
from workflow_studio_server.finance_domain import business_workflow as workflow
from workflow_studio_server.finance_domain import example_dossier


def _scenario(
    name: str,
    acr_id: str,
    *,
    requested: str = "120.00",
    opa_status: str = "none",
    kind: str = "machine_price",
) -> Scenario:
    dossier = example_dossier()
    document = dossier["documents"][0]
    document["text"] = (
        document["text"]
        .replace(f"|{dossier['acr_id']}|", f"|{acr_id}|")
        .replace("|120.00|", f"|{requested}|")
        .replace("|none\n", f"|{opa_status}\n")
        .replace("|machine_price|", f"|{kind}|")
    )
    dossier["acr_id"] = acr_id
    dossier["opa_status"] = opa_status
    dossier["changes"][0].update(requested=requested, kind=kind)
    return Scenario(
        name=name,
        inputs={"generation": 1, "dossier": dossier},
        status="awaiting_review",
    )


def make_bundle() -> WorkflowBundle:
    """Build a data-only bundle with sample dossiers that pause for review."""
    return WorkflowBundle.build(
        workflow(),
        operations(),
        [
            _scenario("route-awaits-review", "ACR-5101"),
            _scenario("return-awaits-review", "ACR-5102", requested="105.00"),
            _scenario("opa-hold-awaits-review", "ACR-5103", opa_status="in_flight"),
            _scenario(
                "opa-simple-add-awaits-review",
                "ACR-5104",
                opa_status="in_flight",
                kind="simple_add",
            ),
        ],
    )


def install(client: Client, *, approver: Client, activator: Client) -> ReleaseResponse:
    """Import, explicitly approve the operations, and publish in a fresh workspace."""
    bundle = make_bundle()
    draft = client.import_bundle(bundle)
    for operation in bundle.content.operations:
        approver.approve(operation.id)
    release = client.publish(bundle.content.workflow.id, draft["revision"])
    activator.activate(release["id"])
    return release


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    make_bundle().write(args.output)


if __name__ == "__main__":
    main()
