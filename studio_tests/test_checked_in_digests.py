"""No stored bundle, release or workflow changed when the format gained its certified-type entry."""

import json
from pathlib import Path
from typing import Any

import pytest
from workflow_studio_sdk import ReleaseContract, WorkflowBundle
from workflow_studio_sdk.contracts import ReleaseMaterial, ReleaseRecord, digest
from workflow_studio_server import finance_domain, fixtures, pricing_demo

from examples.supplier_approval.build_bundle import make_bundle

ROOT = Path(__file__).resolve().parents[1]
SEARCHED = (
    "examples",
    "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates",
    "studio_tests",
    "qualification",
)
# The bundles checked in before the entry existed. Each is stored in the SDK's own exact form.
KNOWN = {
    "examples/finance_review/workflow.breaking.bundle.json",
    "examples/finance_review/workflow.bundle.json",
    "examples/finance_review/workflow.business.bundle.json",
    "examples/finance_review/workflow.v2.bundle.json",
    "examples/human_approval/workflow.bundle.json",
    "examples/service_brief.bundle.json",
    "examples/supplier_approval/workflow.bundle.json",
    "examples/supplier_review/workflow.bundle.json",
    "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/human-review/branch-workflow.bundle.json",
    "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/human-review/workflow.bundle.json",
    "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/pricing-review/workflow.bundle.json",
}
_RELEASE = {"id", "workflow_id", "version", "digest", "material", "created_at"}


def _kind(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    if value.get("format") == "workflow-studio.bundle" and isinstance(value.get("content"), dict):
        return "bundle"
    release = value.get("release")
    if isinstance(release, dict) and _RELEASE <= set(release):
        return "contract"
    if _RELEASE <= set(value) and isinstance(value["material"], dict):
        return "release"
    return None


def _find(value: Any, where: str, found: dict[str, tuple[str, Any]]) -> None:
    """Collect every bundle, release contract and release record, wherever a file holds one."""
    kind = _kind(value)
    if kind is not None:
        found[where] = (kind, value)  # what it contains is checked as part of it
    elif isinstance(value, dict):
        for key, item in value.items():
            _find(item, f"{where}#{key}", found)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _find(item, f"{where}#{index}", found)


def _checked_in() -> dict[str, tuple[str, Any]]:
    found: dict[str, tuple[str, Any]] = {}
    for base in SEARCHED:
        for path in sorted((ROOT / base).rglob("*.json")):
            if "node_modules" in path.parts:
                continue
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            _find(document, path.relative_to(ROOT).as_posix(), found)
    return found


DOCUMENTS = _checked_in()


def _typed(value: Any, where: str = "") -> set[str]:
    """Every place in a document that holds a certified-type entry."""
    if isinstance(value, dict):
        here = {where} if "certified_type" in value else set()
        return here.union(*(_typed(item, f"{where}/{key}") for key, item in value.items()))
    if isinstance(value, list):
        return set().union(*(_typed(item, f"{where}/{index}") for index, item in enumerate(value)))
    return set()


def test_the_search_finds_every_bundle_that_was_checked_in_before_the_entry_existed():
    assert KNOWN <= set(DOCUMENTS)
    assert {DOCUMENTS[name][0] for name in KNOWN} == {"bundle"}


@pytest.mark.parametrize("name", sorted(DOCUMENTS))
def test_a_checked_in_document_keeps_its_recorded_digest_and_gains_no_type_entry(name):
    kind, stored = DOCUMENTS[name]
    text = json.dumps(stored)
    if kind == "bundle":
        bundle = WorkflowBundle.load(text)
        recorded, computed = stored["digest"], digest(bundle.content)
        again = bundle.dumps()
        workflow = bundle.content.workflow
        carried = bundle.content.certified_type
    else:
        release = (
            ReleaseContract.load(text).release
            if kind == "contract"
            else ReleaseRecord.model_validate(stored)
        )
        recorded = stored["release"]["digest"] if kind == "contract" else stored["digest"]
        computed = digest(release.material)
        again = (
            ReleaseContract.load(text).dumps()
            if kind == "contract"
            else json.dumps(release.model_dump(mode="json"))
        )
        workflow = release.material.spec
        carried = release.material.certified_type
    assert recorded == computed
    # Stored again, it holds a certified-type entry exactly where it held one before.
    assert _typed(json.loads(again)) == _typed(stored)
    assert (workflow.certified_type is None) == (carried is None)
    if name in KNOWN:
        assert _typed(stored) == set() and workflow.certified_type is None and carried is None
        assert "certified_type" not in again
        assert again == (ROOT / name).read_text(encoding="utf-8")


# Digests recorded on the commit before the workflow format gained its certified-type entry.
RECORDED = {
    "service-brief": (
        "dcbe55d639203200af5e5d486edf09050dba1727ff3dce2c4c3138b00a59fb53",
        "0d06a11cf3c831b3c7ab78ca0f76d382904fe167e77d4b427eae114cfdb8417b",
        "0410cefa7fe6b3709314c1eaa95be2cc7398f1f7cf4b5b0494131ab3f4834ea5",
    ),
    "pricing-with-summary": (
        "7ced2bb5fee829d8ede3ce3d3a239bde800ab6928ae927de4defb0facf75f8ab",
        "9232b0d650494050b478b166b460412c0d84bf3c103e93e3a2a4b8aedb93694a",
        "f6b9c8c510ceb686a9cfcc71fa0f3cce570c1a74554d32ff22ab2d57b7eccd50",
    ),
    "pricing-without-summary": (
        "4bf0e38ce22d8f73a1b457fe9ecea2add072a414479262d9acf4c9d85017ec48",
        "760663ef83d890b8fa2eaa1f18b0e1fb717547c9d65303d2381651ca693f2f72",
        "25b62b97e8616516addfe8e5d2fa043d2720a457de948034bbd5676b75ee5dd1",
    ),
    "finance-business": (
        "643805b7b44e03b0b503b4cbc3bb8e66f92fe63a3d46cf2b3dacb33e5b182abd",
        "b80ac6ed77f870831501b93ef6cb2774fa87db549ef5142cb021e650edefec01",
        "42ee3f2af2d104284510806059e4cd4a747595c9d9da73c607f138c033ce1037",
    ),
    "supplier-approval": (
        "99fb5c145c683c7c255d396fc98c30c86b315b0e6ef66279a355630b78c49dc5",
        "8613f929bcb2d6f807b9537a366fb76ef5bb8cf8ec677931a4241963025a6152",
        "a41b112878a2f173f03612beb45d8a57c2d89d7588adbf61529c34bea9859e8a",
    ),
}


def _built(name: str) -> tuple[Any, list[Any]]:
    template = fixtures.template()
    used = {node.operation for node in template.nodes}
    supplier = make_bundle().content
    return {
        "service-brief": (template, [op for op in fixtures.operations() if op.id in used]),
        "pricing-with-summary": (pricing_demo.workflow(), pricing_demo.operations()),
        "pricing-without-summary": (
            pricing_demo.workflow(include_summary=False),
            pricing_demo.operations()[:2],
        ),
        "finance-business": (
            finance_domain.business_workflow(),
            finance_domain.business_operations(),
        ),
        "supplier-approval": (supplier.workflow, supplier.operations),
    }[name]


@pytest.mark.parametrize("name", sorted(RECORDED))
def test_a_workflow_built_by_code_keeps_the_digests_it_had_before_the_entry_existed(name):
    spec, operations = _built(name)
    material = ReleaseMaterial(spec=spec, operations={op.id: op for op in operations}, team="lab")
    bundle = WorkflowBundle.build(spec, list(operations))
    assert (digest(spec), bundle.digest, digest(material)) == RECORDED[name]
    for stored in (spec, bundle, material):
        assert _typed(stored.model_dump(mode="json")) == set()
