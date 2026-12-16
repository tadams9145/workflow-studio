"""The original Studio route can still read an approved UAT-3 resubmission."""

import pytest
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.contracts import digest
from workflow_studio_server import type_packs
from workflow_studio_server.pricing_v2 import admission, models, packet

from studio_tests.test_certified_journey import TEAM
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab

RUN = "pr2-" + "a" * 32
RELEASE = "rel_" + "a" * 24


def _approval(version, number):
    descriptor = type_packs.get("pricing-review", version).descriptor.document()
    descriptor.pop("capabilities")
    pin = CertifiedType.model_validate(descriptor).pin().model_dump()
    request = {"request_id": "SYN-OLD", "resubmission": number, "division": "SYN-MERCURY"}
    body = {
        "type": {"id": "pricing-review", "version": version},
        "request": request,
        "route": {"id": "standard-review"},
        "approval_level": "standard",
        "findings": [],
    }
    run = {
        "id": RUN,
        "type_id": pin["id"],
        "version": version,
        "submitter": "requester",
        "release": {"release_id": RELEASE, "type_pin": pin},
        "status": "approved",
        "decision": {"action": "approve", "packet_digest": digest(body)},
        "packet": {**body, "digest": digest(body)},
        **request,
    }
    result = {
        "request_id": request["request_id"],
        "resubmission": number,
        "route": "standard-review",
        "approval_level": "standard",
        "findings": [],
        "packet_digest": digest(body),
    }
    return run, result


@pytest.mark.parametrize("version", [2, 3])
@pytest.mark.parametrize("number", [-1, 2**53 + 1])
def test_only_old_studio_results_keep_the_original_integer_range(lab, version, number):
    run, result = _approval(version, number)
    studio = lab.studio

    def read(record, saved):
        with studio.lock, studio.store.write():
            studio.put(admission.RUNS, RUN, TEAM, record)
            studio.put(admission.RESULTS, RUN, TEAM, saved)
        return lab["requester"].get(
            f"/api/pricing-review/v2/runs/{RUN}/result", params={"release_id": RELEASE}
        )

    response = read(run, result)
    assert response.status_code == 200, response.text
    assert response.json() == result
    assert type(response.json()["resubmission"]) is int
    # Decisions and the application caller keep the current projection.
    with pytest.raises(ValueError):
        packet.approval_result(run)
    with pytest.raises(ValueError):
        packet.verified_result(run, result)
    with pytest.raises(ValueError):
        models.SavedResult.model_validate(result)

    current = type_packs.get("pricing-review", version).descriptor.pin().model_dump()
    old = run["release"]["type_pin"]
    for pin in (current, {**old, "id": "other"}, {**old, "digest": "0" * 64}):
        refusal = read({**run, "release": {**run["release"], "type_pin": pin}}, result)
        assert (refusal.status_code, refusal.json()["code"]) == (409, "integrity_failed")

    for record, saved in (
        ({**run, "version": 5 - version}, result),
        ({**run, "decision": {**run["decision"], "action": "return"}}, result),
        ({**run, "decision": {**run["decision"], "packet_digest": "b" * 64}}, result),
        ({**run, "packet": {**run["packet"], "extra": 1}}, result),
        ({**run, "resubmission": number + 1}, result),
        (run, {**result, "request_id": "SYN-OTHER"}),
        (run, {**result, "resubmission": True}),
        (run, {**result, "route": "return-to-preparer"}),
    ):
        refusal = read(record, saved)
        assert (refusal.status_code, refusal.json()["code"]) == (409, "integrity_failed")
