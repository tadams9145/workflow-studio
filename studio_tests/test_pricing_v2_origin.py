"""An AI-proposed value keeps its origin and label wherever it is kept or shown.

The extraction step is declared with a synthetic connection, because the type metadata has no
kind for AI-proposed values. Nothing it returns may therefore reach a field the graph would
classify as a source: no block binds its output, the packet marks every extracted value with
an origin the shared check never trusts, and the saved result keeps no extracted value.
"""

from workflow_studio_sdk.origins import classify_origin
from workflow_studio_server.packs import pricing_review_v2 as v2
from workflow_studio_server.pricing_v2 import packet
from workflow_studio_server.pricing_v2.broker import InProcessPricingBroker
from workflow_studio_server.pricing_v2.fixture_source import CorpusPricingSource
from workflow_studio_server.pricing_v2.pipeline import Calls, run_review
from workflow_studio_synthetic.cases import build_corpus


def test_no_block_in_any_variant_reads_the_extraction():
    for variant in v2.DESCRIPTOR.templates():
        extract = {node.id for node in variant.nodes if node.operation == v2.EXTRACT.id}
        for node in variant.nodes:
            assert not {binding.source for binding in node.bindings.values()} & extract, node.id


def test_the_ai_origin_is_never_trusted():
    assert classify_origin(origins=[packet.AI_ORIGIN]) == "ai_draft"
    assert classify_origin(v2.EXTRACT.connection) == "synthetic_source"  # hence the rule above


def test_every_extracted_value_in_a_stored_packet_carries_its_origin_and_label():
    request = build_corpus().cases[27].request  # case 28: a document price differs
    result = run_review(
        Calls(InProcessPricingBroker(CorpusPricingSource()), "lab", "origin-28", "case"),
        request.acr_id,
        edition=request.edition,
    )
    extracted = [value for row in result.packet["comparison"] for value in row["extracted"]]
    assert extracted
    assert {(v["origin"], v["label"]) for v in extracted} == {(packet.AI_ORIGIN, "AI-proposed")}
    saved = packet.saved_result(result.packet)
    assert "162" not in repr(saved) and "comparison" not in saved
    assert {f["label"] for f in saved["findings"]} <= {"source", "AI-assisted"}
