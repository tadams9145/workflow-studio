from dataclasses import replace

import pytest
from workflow_studio_synthetic.cases import (
    ExtractionInput,
    LineFacts,
    Request,
    build_corpus,
    canonical_bytes,
    content_digest,
    permute_corpus,
    project_extraction,
    request_wire,
    scripted_extract,
)


def test_fixture_source_is_replayable_and_covers_the_allocated_document_pool():
    corpus = build_corpus()
    assert corpus.content_digest == build_corpus().content_digest
    assert len(corpus.cases) == len({case.case_id for case in corpus.cases}) == 43
    assert len({(case.request.acr_id, case.request.edition) for case in corpus.cases}) == 43
    assert len(corpus.attachments) == len({entry.filename for entry in corpus.attachments}) == 21
    refs = [ref for case in corpus.cases for ref in case.request.attachments]
    assert len(refs) == 24
    assert set(refs) == {entry.attachment for entry in corpus.attachments}
    assert all(len(case.request.attachments) == 2 for case in corpus.cases[30:33])

    original, changed = (case.request for case in corpus.cases[39:41])
    assert original.acr_id == changed.acr_id
    assert original.agreement_id == changed.agreement_id
    assert original.edition != changed.edition
    assert original.lines[0].requested_price != changed.lines[0].requested_price
    assert corpus.request_at(original.acr_id, original.edition) == original
    assert corpus.request_at(changed.acr_id, changed.edition) == changed
    assert corpus.request_at(original.acr_id, "missing-edition") is None
    open_request = corpus.cases[3].request
    closed_request = corpus.cases[6].request
    other_request = corpus.cases[9].request
    assert len(corpus.open_change_ids(open_request.agreement_id, open_request.edition)) == 1
    assert corpus.open_change_ids(closed_request.agreement_id, closed_request.edition) == []
    assert corpus.open_change_ids(other_request.agreement_id, other_request.edition) == []


def test_projection_identity_and_typed_responses_survive_presentation_changes():
    original = build_corpus()
    changed, mapping = permute_corpus(original)
    assert changed.content_digest != original.content_digest
    assert all(source != destination for source, destination in mapping.items())
    assert list(mapping.values()) != [case.case_id for case in changed.cases]
    assert {entry.filename for entry in original.attachments}.isdisjoint(
        entry.filename for entry in changed.attachments
    )
    changed_cases = {case.case_id: case for case in changed.cases}
    for case in original.cases:
        corresponding = changed_cases[mapping[case.case_id]]
        baseline = project_extraction(case.request, original.attachments)
        same = project_extraction(corresponding.request, changed.attachments)
        assert canonical_bytes(same.to_wire()) == canonical_bytes(baseline.to_wire())
        assert canonical_bytes(scripted_extract(same).to_wire()) == canonical_bytes(
            scripted_extract(baseline).to_wire()
        )


def test_closed_source_fields_and_attachment_version_checks():
    corpus = build_corpus()
    request = corpus.cases[2].request
    wire = request_wire(request)
    assert Request.from_wire(wire) == request
    with pytest.raises(ValueError, match="fixture_object_fields"):
        Request.from_wire({**wire, "extra": True})
    with pytest.raises(ValueError, match="fixture_duplicate_id"):
        Request.from_wire({**wire, "lines": wire["lines"] * 2})
    with pytest.raises(ValueError, match="fixture_material_unbound"):
        project_extraction(request, ())
    wrong_version = replace(request.attachments[0], source_version="other-version")
    with pytest.raises(ValueError, match="fixture_material_unbound"):
        project_extraction(replace(request, attachments=(wrong_version,)), corpus.attachments)
    with pytest.raises(ValueError, match="fixture_object_fields"):
        ExtractionInput.from_wire(
            {
                **project_extraction(request, corpus.attachments).to_wire(),
                "acr_id": request.acr_id,
            }
        )


@pytest.mark.parametrize("amount", [1.2, "1e2", "1.0123456", "NaN"])
def test_line_facts_require_closed_exact_decimal_strings(amount):
    with pytest.raises(ValueError, match="fixture_field_format"):
        LineFacts.from_wire(
            {
                "agreement_id": "SYN-AGR-A",
                "lines": [{"item": "SYN-A", "price": amount, "currency": "USD"}],
            }
        )


def test_extractor_derives_multiple_document_rows_and_locates_exact_normalized_spans():
    source = {
        "agreement_id": "SYN-AGR-A",
        "lines": [{"item": "SYN-A", "price": "3.00", "currency": "USD"}],
        "attachments": [
            "Folio: Décembre\nProposed: SYN-A|2.05|CAD\nNotes follow.",
            "Proposed: SYN-A|2.05|CAD\nProposed: SYN-A|2.06|CAD",
        ],
    }
    projection = ExtractionInput.from_wire(source)
    result = scripted_extract(projection)
    assert result.issue is None
    assert result.value is not None
    assert result.value.to_wire() == {
        "agreement_id": "SYN-AGR-A",
        "lines": [
            {"item": "SYN-A", "price": "2.05", "currency": "CAD"},
            {"item": "SYN-A", "price": "2.05", "currency": "CAD"},
            {"item": "SYN-A", "price": "2.06", "currency": "CAD"},
        ],
    }
    assert result.output_digest == content_digest(result.value.to_wire())
    assert result.input_digest == content_digest(source)
    for span, expected in zip(result.spans[1:], ("2.05", "2.05", "2.06"), strict=True):
        attachment = projection.attachments[int(span.source_path.rsplit("/", 1)[1])]
        assert attachment[span.start : span.end] == f"SYN-A|{expected}|CAD"
        assert span.source_digest == content_digest(attachment)
    modified = replace(projection, attachments=("Proposed: SYN-B|5.05|USD",))
    changed = scripted_extract(modified)
    assert changed.value is not None
    assert [(line.item, line.price) for line in changed.value.lines] == [("SYN-B", "5.05")]
    assert changed.output_digest != result.output_digest


def test_empty_malformed_and_refused_have_disjoint_typed_responses():
    wire = {"agreement_id": "SYN-AGR-A", "lines": [], "attachments": []}
    empty = scripted_extract(ExtractionInput.from_wire(wire))
    assert empty.value is not None
    assert empty.value.to_wire() == {"agreement_id": "SYN-AGR-A", "lines": []}
    assert empty.issue is None
    invalid = scripted_extract(
        ExtractionInput.from_wire(
            {
                **wire,
                "attachments": ["Proposed: SYN-A|pending|USD"],
            }
        )
    )
    refused = scripted_extract(
        ExtractionInput.from_wire(
            {
                **wire,
                "attachments": ["Handling: restricted"],
            }
        )
    )
    assert (invalid.value, invalid.issue) == (None, "extract_schema_invalid")
    assert (refused.value, refused.issue) == (None, "model_refused")
    assert len({empty.output_digest, invalid.output_digest, refused.output_digest}) == 3
