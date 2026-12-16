"""The canonical attachment operations: one reference each, alternates refused before any read.

Synthetic only: the type's recorded examples through lane 9I's broker and wire forms.
"""

from hashlib import sha256
from typing import Any

import pytest
from workflow_studio_server.broker import attachment_operations as ops
from workflow_studio_server.broker.attachments import (
    EFFECTS,
    AttachmentBroker,
    Download,
    Extraction,
    ScriptedAttachmentModel,
)
from workflow_studio_server.contracts import digest
from workflow_studio_server.interfaces.broker import OperationRef
from workflow_studio_server.pricing_v2 import pack
from workflow_studio_server.pricing_v2.case_source import RecordedPricingSource, recorded_requests


class Counting(RecordedPricingSource):
    def __init__(self) -> None:
        super().__init__()
        self.reads = 0

    def read(self, operation: str, **params: Any) -> Any:
        self.reads += 1
        return super().read(operation, **params)


def dispatch(ref: OperationRef, broker: AttachmentBroker, request_id: str, edition: str | None):
    """The order the broker's dispatch keeps: resolve the reference, then read."""
    kind = ops.canonical(ref)
    manifest, _ = broker.manifest(request_id, edition=edition)
    if kind == "fetch":
        return manifest, broker.fetch(request_id, manifest[0], edition=edition)
    return manifest, broker.extract(request_id, edition=edition)


def recorded_with_attachments() -> tuple[str, str | None]:
    probe = AttachmentBroker(RecordedPricingSource(), None)
    for request_id, edition in recorded_requests().items():
        if probe.manifest(request_id, edition=edition)[0]:
            return request_id, edition
    pytest.fail("expected a recorded pricing attachment")


ALTERNATES = [
    # The digest pricing v2 releases pin today: another prompt and the older shape.
    OperationRef(pack.EXTRACT, pack.OPERATION_DIGESTS[pack.EXTRACT], "generate"),
    OperationRef(ops.EXTRACT_REF.id, ops.EXTRACT_REF.digest, "read"),
    OperationRef(ops.FETCH_REF.id, ops.FETCH_REF.digest, "generate"),
    OperationRef(ops.EXTRACT_REF.id, "0" * 64, "generate"),
    OperationRef(ops.FETCH_REF.id, digest({"id": ops.FETCH_REF.id}), "read"),
    OperationRef("source:attachment", ops.FETCH_REF.digest, "read"),
]


def test_one_reference_each_named_as_the_specification_names_them():
    assert (ops.EXTRACT_REF.id, ops.EXTRACT_REF.effect) == ("extract-from-attachments", "generate")
    assert (ops.FETCH_REF.id, ops.FETCH_REF.effect) == ("fetch-attachment", "read")
    assert ops.canonical(ops.EXTRACT_REF) == "extract"
    assert ops.canonical(ops.FETCH_REF) == "fetch"
    assert ops.EXTRACT_REF.digest != pack.OPERATION_DIGESTS[pack.EXTRACT]
    # The same effects lane 9I's broker declares for its two operations.
    assert {ref.id: ref.effect for ref in ops.CANONICAL.values()} == EFFECTS


@pytest.mark.parametrize("alternate", ALTERNATES)
def test_an_alternate_reference_is_refused_before_any_source_read(alternate):
    source = Counting()
    broker = AttachmentBroker(source, ScriptedAttachmentModel())
    request_id, edition = recorded_with_attachments()
    with pytest.raises(ops.AttachmentOperationRefused) as refused:
        dispatch(alternate, broker, request_id, edition)
    assert refused.value.code == "operation_unknown"
    assert source.reads == 0


def test_the_canonical_references_reach_the_source_and_round_trip_through_9is_wire_forms():
    source = Counting()
    broker = AttachmentBroker(source, ScriptedAttachmentModel())
    request_id, edition = recorded_with_attachments()

    manifest, file = dispatch(ops.FETCH_REF, broker, request_id, edition)
    assert source.reads > 0
    pin = manifest[0]
    expected = pin.bytes_digest or sha256(file.data).hexdigest()
    again = Download.from_wire(
        file.to_wire(),
        observation=file.observation,
        expected_digest=expected,
        expected_size=pin.size,
        expected_media_type=pin.media_type,
    )
    assert again.data == file.data

    _manifest, extraction = dispatch(ops.EXTRACT_REF, broker, request_id, edition)
    assert Extraction.from_wire(extraction.to_wire()) == extraction
    assert ops.served_as_approved(extraction.prompt_digest)
    assert not ops.served_as_approved(digest(pack.EXTRACT_PROMPT))


def test_todays_releases_do_not_run_remote_extraction_until_a_pack_version_pins_it():
    pinned_today = dict(pack.OPERATION_DIGESTS)
    assert not ops.release_allows(pinned_today, ops.EXTRACT_REF)
    assert ops.release_allows(
        {**pinned_today, pack.EXTRACT: ops.EXTRACT_REF.digest}, ops.EXTRACT_REF
    )
    # A download is a contract read that no release pins.
    assert ops.release_allows(pinned_today, ops.FETCH_REF)
    with pytest.raises(ops.AttachmentOperationRefused):
        ops.release_allows(pinned_today, ALTERNATES[0])


def test_the_reference_moves_with_the_prompt_it_approves():
    changed = digest(
        {
            "id": ops.EXTRACT_REF.id,
            "prompt_digest": "f" * 64,
            "shape": ops.EXTRACTION_SHAPE,
            "fields": {"item": "identifier", "requested_price": "amount", "currency": "currency"},
        }
    )
    assert changed != ops.EXTRACT_REF.digest


@pytest.mark.parametrize(
    ("profile", "pinned", "seen", "allowed"),
    [
        ("development", None, "synthetic", True),
        ("development", None, "live", False),
        ("development", "synthetic", "live", False),
        ("production", None, "live", True),
        ("production", None, "synthetic", True),
        ("production", "live", "synthetic", False),
        ("production", "synthetic", "live", False),
        ("production", "live", "live", True),
    ],
)
def test_studio_checks_the_data_mark_from_its_own_profile_and_the_admission_pin(
    profile, pinned, seen, allowed
):
    assert ops.source_mark_allowed(profile, pinned, seen) is allowed


def test_the_one_response_limit_is_9is_and_fits_the_remote_answer_cap():
    from workflow_studio_server.broker import remote
    from workflow_studio_server.broker.attachment_wire import ENVELOPE_BYTES, download_encoded_limit
    from workflow_studio_server.broker.pricing_source import FILE_LIMIT

    largest = download_encoded_limit()
    assert largest == 4 * ((FILE_LIMIT + 2) // 3) + ENVELOPE_BYTES == 7_056_044
    assert largest <= remote._MOST
    # A setting may lower the file limit, never raise the bound past the largest file's.
    assert download_encoded_limit(1024) < largest
    assert download_encoded_limit(FILE_LIMIT * 2) == largest
