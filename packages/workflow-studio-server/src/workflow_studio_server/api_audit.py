"""Describe the synthetic API boundary and its dynamic schema limitations."""

from typing import Any

from fastapi import FastAPI
from workflow_studio_sdk.bundles import WorkflowBundle

from .api_models import runtime_capabilities
from .contracts import Workflow, digest
from .fixtures import operations, template

_METHODS = {"get", "post", "put", "delete", "patch"}
_ERRORS = {
    401: "The local session is absent or expired.",
    403: "The origin, fixture identity, permission, or CSRF token was denied.",
    404: "The requested record is unavailable in the current workspace.",
    409: "The requested state or retained evidence conflicts with the operation.",
    410: "The cursor position is before the earliest retained event boundary.",
    413: "The request or canonical JSON exceeds the endpoint limit.",
    422: "The request could not be accepted under its declared contract.",
    500: "The local service could not complete the request.",
}
_ERROR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["code", "message"],
    "properties": {"code": {"type": "string"}, "message": {"type": "string"}},
    "additionalProperties": False,
}
_STRICT_JSON_SCHEMA = {
    "type": "object",
    "required": ["detail"],
    "properties": {"detail": {"const": "invalid_request"}},
    "additionalProperties": False,
}
_DYNAMIC = {
    "/api/workflows/{workflow_id}/cases/compare": "Requires author, the draft's author grant and access to the active release. Runs both definitions on the selected synthetic requests in isolated stores. This optional comparison does not qualify a draft. Returns 409 release_inactive without an active release or 409 comparison_changed if the release changes during rehearsal.",
    "/api/releases/{release_id}/activation-replays": "Requires read and access to the release evidence. Lists the newest ten recorded synthetic activation receipts. Pass next_before as before for earlier receipts. Legacy totals have no case details.",
    "/api/workflow-types/{type_id}": "Requires read and the type's read grant. Returns the complete definition, its pin, form and observed field declarations, starting cases and access notes. Pricing starts with complete synthetic dossiers. Unknown types return 404 certified_type_unavailable.",
    "/api/workflow-types/{type_id}/workflows": "Requires author and the type's author grant. The optional array selects exactly one advertised variant by role names. Returns 201 with spec, revision and saved_at. Refusals include 404 certified_type_unavailable, 409 workflow_exists, 422 workflow_mismatch for a reserved ID, and 422 invalid_variant.",
    "/api/workflows/{workflow_id}/cases": "Requires read and the type's read grant. The revision query names the current draft. Returns cases, results, summary, confirmation, blockers and readiness. Pricing uses the existing pricing response. Refusals include 404 unavailable for a hidden or missing draft, 404 type_cases_unavailable, 409 draft_conflict and 422 invalid_workflow.",
    "/api/workflows/{workflow_id}/cases/test": "Requires author and the type's author grant. Send the revision and three to twelve named cases with form values or complete inputs, the review action, expected outcome and an expected value for every observed field. The server judges the results in a disposable rehearsal. A batch below three cases returns 422 invalid_request. Refusals include 422 type_invalid_cases or invalid_cases, 422 invalid_workflow, 409 type_rehearsal_failed or pricing_rehearsal_failed, 409 operation_revoked, 409 rule_unapproved and 409 draft_conflict. Pricing accepts its original request shape or complete ExampleCase inputs with an expected route.",
    "/api/workflows/{workflow_id}/cases/confirm": "Requires author and the type's author grant. Echo the revision, results_digest and summary_digest from the case state. Refused with 409 type_results_changed, type_summary_changed or type_cases_failing, or the corresponding pricing code. The publication gate requires three passing cases including an approval and a return, a matching confirmation, and no validation refusals.",
    "/api/releases/{release_id}/evidence": "Requires read and the type's read grant. Returns immutable cases, judged results, the confirmation, summary and access notes tied to the release digest. Absent evidence returns 404 type_evidence_unavailable or pricing_evidence_unavailable.",
    "/api/releases/{release_id}/requests": "Requires submit and the type's submit grant. Send form values as strings and an idempotency_key. The server completes the form with defaults. If no run has been accepted, it checks current submit access and activation before retaining new inputs or preparing the type's domain. It prepares the domain and returns the same 202 run shape as POST /api/submissions, with status queued for a newly accepted request. Refusals include 422 invalid_inputs, 409 idempotency_conflict, 409 release_unavailable when there is no certified form, 422 certified_type_unavailable if the pinned pack is missing, and the submission or type domain's normal refusals. Exact accepted retries can return their saved run while its release is suspended. A refusal during preparation or admission can leave a retained key without a run. Resend the identical form to the same release with the same key to resume. Use a new key for a changed form or another release. For the pricing review, abandon the key after the 30-minute source window.",
    "/api/workflows/{workflow_id}/pricing-cases": "Reads the cases and evidence for this pricing draft revision under the viewer's current Finance grant.",
    "/api/workflows/{workflow_id}/pricing-cases/test": "Runs the supplied synthetic cases against the current draft and approved operations.",
    "/api/workflows/{workflow_id}/pricing-cases/confirm": "Confirms the exact results and summary the analyst read.",
    "/api/releases/{release_id}/pricing-cases": "Reads the immutable case and summary evidence submitted with this release.",
    "/api/logic/approvals": "Lists approval status for each published version the caller can read. Request include_context for caller authorship and sharing status.",
    "/api/logic/definitions/{logic_id}/versions/{version}/approval": "Reads or records a second person's approval of the exact published digest. The first approval stands.",
    "/api/logic/definitions": "Returns the current author's drafts and published shared rule pointers.",
    "/api/logic/definitions/{logic_id}": "The definition is bounded JSON and may embed synthetic independent test cases.",
    "/api/logic/definitions/{logic_id}/guideline-preview": "Requires rule author rights. Validates one bounded pricing guideline CSV or loads a synthetic example as an editable definition. Writes no records.",
    "/api/logic/definitions/{logic_id}/test": "Runs retained or independently supplied cases against the exact revision and digest.",
    "/api/logic/definitions/{logic_id}/publish": "Publishes an immutable version after server evaluation, coverage and analysis.",
    "/api/logic/definitions/{logic_id}/versions": "Lists immutable versions accessible under current grants.",
    "/api/logic/definitions/{logic_id}/versions/{version}": "Returns the verified frozen definition on authorized reads.",
    "/api/logic/definitions/{logic_id}/usage": "Lists authorized workflow pointers for this rule identity.",
    "/api/logic/workflows/{workflow_id}": "Only schema version 4 uses this 16 MiB raw save envelope.",
    "/api/logic/validate": "Validates schema version 4 bindings using exact pinned definitions, the approved operation catalog, offered certified types and workspace rule approvals.",
    "/api/logic/import": "Bundle version 2 creates a new draft within the 16 MiB raw envelope.",
    "/api/logic/workflows/{workflow_id}/qualify": "Shows required case comparisons and qualifies staged definitions for the exact workflow revision.",
    "/api/logic/import/preview": "Validates a bundle version 2 without writing records.",
    "/api/logic/assistance/import": "Converts bounded CSV, JSON or a supported spreadsheet expression into a proposal without saving.",
    "/api/logic/assistance/test": "Tests proposal data without authorizing publication.",
    "/api/logic/assistance/compare": "Tests an independent case batch against the exact original definition digest and returns both canonical digests. The raw request and response envelopes each have a 2 MiB limit.",
    "/api/logic/parse": "Parses supported expression text into a bounded AST for editing.",
    "/api/catalog": "Each operation includes its own request and response JSON Schema. The advertised synthetic operation endpoints are metadata and are not HTTP routes.",
    "/api/operations": "Example and fixture values follow the operation's input and output field declarations.",
    "/api/connectors": "Nested operation fixtures follow their individual field declarations.",
    "/api/imports": "The document string contains portable workflow or bundle JSON, parsed separately under the 64 KiB boundary.",
    "/api/imports/preview": "The document string is parsed separately. Workflow examples, operation fixtures, and scenarios follow their embedded field declarations.",
    "/api/workflows": "Workflow example values follow each draft's input declarations.",
    "/api/workflows/{workflow_id}/authoring-surface": "Only an attributed author can resolve a historical draft without an owner. Match the revision and the originating editor. A resolved draft cannot change editors.",
    "/api/workflows/{workflow_id}": "Workflow example values follow the draft's input declarations.",
    "/api/workflows/{workflow_id}/bundle": "Examples, fixtures, and scenarios follow the bundled declarations; the bundle digest covers canonical content.",
    "/api/workflows/{workflow_id}/publish": "Pinned operation fixtures and workflow examples follow the embedded declarations; the release digest covers canonical material.",
    "/api/releases/{release_id}/contract": "Pinned operation fixtures and workflow examples follow the embedded declarations; the release digest covers canonical material. The compact canonical envelope is limited to 5 MiB for version 1 and 8 MiB for version 2.",
    "/api/releases/{release_id}/integration": "File names and text depend on the release and chosen language. The manifest matches consumer-lock.json.",
    "/api/validate": "Workflow validation resolves node and operation references against the current workspace catalog, offered certified types and workspace rule approvals.",
    "/api/runs": "Submission inputs and result fields follow the selected release. Run history contains summaries only and omits runs the caller cannot read.",
    "/api/submissions": "Submission inputs and result fields follow the selected release and are subject to the 16 KB payload limit.",
    "/api/runs/{run_id}": "Inputs and result fields follow the run's pinned release. Reads require its type's read grant, and result and review states require verified evidence.",
    "/api/runs/{run_id}/evidence/{receipt_id}": "Evidence payload and lineage are operation-dependent and checked against their stored digests.",
    "/api/reviews": "Proposal fields follow the pinned review bindings and are checked against the packet digest. Reviews denied by their type's read grant are omitted.",
    "/api/reviews/{review_id}": "Proposal fields follow the pinned review bindings and are checked against the packet digest. The version's type read grant also applies.",
    "/api/reviews/{review_id}/decisions": "Proposal fields follow the pinned review bindings. Decisions require the type's read grant, the current packet digest and an independent reviewer.",
    "/api/operations/{operation_id}/approve": "Example and fixture values follow the operation's input and output declarations.",
    "/api/finance/cases/{acr_id}": "Dossiers follow the pinned business release's dossier schema. Material updates use a compare-and-set generation and a durable request key.",
    "/api/finance/cases/{acr_id}/assignment": "The returned dossier follows the pinned business release schema. Assignment requires the current case generation and a supervisor.",
    "/api/finance/runs/{run_id}/consume": "Handoff fields follow the pinned release result schema. The current flag reports eligibility separately from historical acknowledgement.",
    "/api/finance/policy": "The policy object describes the pinned synthetic evaluator and unresolved owner decisions.",
}

# Notes for routes whose responses are fully typed: governance states and refusals.
_TYPED_NOTES = {
    "/api/pricing-review/v2/workflows": "The workflows in this workspace that take version 2 requests now: each has an active release pinned to the offered version 2 type, with the guideline table that release pins.",
    "/api/pricing-review/v2/requests": "Pricing review versions 2 and 3 take a workflow ID, a source request ID and a request key. The workflow must have an active release pinned to an offered pricing type. A calling project can also supply its pinned release ID. A mismatch is refused before anything is written. A repeated key answers with its reference whatever the release's state now. The worker admits the request after the reference is returned. The listing shows only what this caller sent and includes a return reason when the caller remains entitled to the request. A missing record, a source refusal and a division outside the caller's scope all end in request_not_available. A temporary source outage leaves admission pending until recovery or the deadline, when it ends in source_wait_expired. In token sign-in a registered application may send only to its registered workflows. Without a configured pricing source the routes refuse with pricing_source_unavailable.",
    "/api/pricing-review/v2/requests/{reference}": "Only the caller who sent a reference may read it. Other callers are told it is unavailable. An expired source wait returns source_wait_expired. All other refusals share the same request_not_available code and message.",
    "/api/pricing-review/v2/guideline": "The pack's fixed checks, its routes and steps, and the guideline table version in use with whether it is approved. A run is held until its pinned table version is approved.",
    "/api/pricing-review/v2/inbox": "Requires review. Lists runs waiting for a decision whose content this reviewer may read: entitled and within scope.",
    "/api/pricing-review/v2/runs": "The 50 most recent pricing v2 run outlines in the workspace, for a person with read.",
    "/api/pricing-review/v2/runs/{run_id}": "A run outline with its frozen release, recommended route, step statuses and decision identity and time. Request fields, drafts and reasons are private.",
    "/api/pricing-review/v2/runs/{run_id}/packet": "Request content: only the submitter, a reviewer or an auditor within scope; content_not_permitted otherwise. Each read is recorded before the packet is returned. Opening a stale pending packet schedules a source reread and returns freshness.reading_again as its state. While the run's version takes no decision (for example, suspended or retired without remaining decision grace), a stale packet stays stale without a reread, and version_refusal explains the lifecycle restriction. Read again to see the source watermark, which steps read changed evidence, and before/current values for changed source lines. Decision eligibility describes only the current caller. Extracted values are labelled AI-proposed and the summary an AI draft.",
    "/api/pricing-review/v2/runs/{run_id}/decision": "Requires review and the request's scope. The submitter and the person the source names as having raised the record are refused with reviewer_not_independent; where the source names no identity, not_raiser_confirmed must be true. Send the digest of the packet read. A rechecked packet whose evidence changed requires that digest. Expired, stale and superseded packets cannot decide. Approval saves the request ID, route, approval level and findings, with no extracted value and no AI text. A return requires a reason of at most 500 characters and saves no result. Approval with a return reason is refused with approval_has_return_reason.",
    "/api/pricing-review/v2/runs/{run_id}/result": "The approved result for the requested release ID, after the reader's entitlement and current scope have been checked and the read recorded. A held, waiting or returned run has no result to read. Only this Studio route preserves the original integer resubmission range for approvals on the UAT-3 pricing type pins. Application results and new approvals require a nonnegative, JavaScript-safe integer.",
    "/api/pricing-review/v2/runs/{run_id}/attachments": "The attachment manifest bound to the run at admission, with each file's digest, for a reader entitled to the request's content.",
    "/api/pricing-review/v2/runs/{run_id}/attachments/{attachment_id}": "One pinned file as a binary download for an entitled reader. Its bytes must match the bound digest; the read is recorded and browser caching is disabled. A restricted document is never delivered.",
    "/api/reviews/{review_id}/attachments": "Lists the attachment metadata pinned to this review's source edition for a caller entitled to read the request.",
    "/api/reviews/{review_id}/attachments/{attachment_id}": "Delivers one pinned file as binary download for an entitled reader. A successful read is recorded and browser caching is disabled.",
    "/api/workflow-types": "Requires read. Each offered type lists id, version, workflow_id (the reserved workflow ID or null), label, noun, description and pin.",
    "/api/releases/{release_id}/activate": "Requires the activate permission. Editors and the first submitter receive 403 independent_activator_required before case evidence is read. The frozen case confirmer receives the same refusal. This applies again after restore. Otherwise activation refuses a suspended version with release_state, missing or mismatched case evidence with 404 type_evidence_unavailable or pricing_evidence_unavailable, and unreadable stored evidence with 409 integrity_failed.",
    "/api/releases/{release_id}/quarantine": "Suspends a published or active version; requires manage_releases. New requests and review decisions are refused with release_inactive until it is restored and activated. Past runs and evidence stay readable. Refusal: release_state when already suspended.",
    "/api/releases/{release_id}/restore": "Returns a suspended version to published; requires manage_releases. It runs again only after an independent activation. Refusal: release_state when the version is not suspended.",
    "/api/releases": "Each summary includes the version's status: published, active or quarantined (shown as suspended). status is omitted for a version whose governance record is missing or cannot be verified; every route that starts a run on, records a new decision on, activates, suspends or restores that version refuses it. An identical retry of a decision that was already recorded still returns that decision, and GET /api/releases/{release_id}/pricing-cases still returns the case evidence of that version.",
    "/api/review-status": "Lists the status of the reviews GET /api/reviews returns to the caller, each evaluated at its checked_at. A review whose visibility to the caller cannot be established, such as one whose Finance run cannot be read, is left out and every other entry is still returned. An entry whose evidence or release record cannot be verified is still listed, with can_decide false, blocker null and null for each field that could not be established.",
    "/api/review-status/{review_id}": "Uses the access rule of GET /api/reviews/{review_id}. can_decide and blocker describe whether a correct decision by an entitled reviewer would be accepted at checked_at; blocker reports the first of not_pending, release_inactive, review_expired and evidence_stale; evidence_stale covers evidence that is too old or dated after checked_at. expires_at is the expiry stored in the packet; decide_by is the effective deadline while the review is pending and can be earlier.",
    "/api/audit": "Requires read_audit. Lists chained audit metadata for the caller's workspace, newest first. Filter by start, end, actor, action or object. Use before for the next page; limit is 1 to 100 and defaults to 50.",
}
_UNCERTIFIED = "Saving or importing a workflow that is not a certified type also requires author_uncertified. Refused with uncertified_workflow and no draft, operation or release is written. In hosted mode the sign-in layer may first refresh the caller's role and Finance grant records; that is not part of the request."
_REFUSAL_NOTES = {
    (
        "post",
        "/api/reviews/{review_id}/decisions",
    ): "Refused with release_inactive when the run's version is not active; an identical replay of a recorded decision still returns it.",
    (
        "post",
        "/api/submissions",
    ): "An exact retry of an accepted request (same caller, key, release and inputs) returns its saved run, even when the version is no longer active. Any other request for a version that is not active is refused with release_inactive before a run, request or request-ownership record is written. In hosted mode the sign-in layer still refreshes the caller's role record; that is not part of the request.",
    (
        "post",
        "/api/runs",
    ): "An exact retry of an accepted request (same caller, key, release and inputs) returns its saved run, even when the version is no longer active. Any other request for a version that is not active is refused with release_inactive before a run, request or request-ownership record is written. In hosted mode the sign-in layer still refreshes the caller's role record; that is not part of the request.",
    **{
        route: _UNCERTIFIED
        for route in (
            ("put", "/api/workflows/{workflow_id}"),
            ("put", "/api/logic/workflows/{workflow_id}"),
            ("post", "/api/imports"),
            ("post", "/api/logic/import"),
        )
    },
    (
        "post",
        "/api/workflows/{workflow_id}/publish",
    ): "Publishing a workflow that is not a certified type also requires author_uncertified. Refused with uncertified_workflow and no draft, operation or release is written. In hosted mode the sign-in layer may first refresh the caller's role and Finance grant records; that is not part of the request.",
}


def _request_examples() -> dict[str, Any]:
    from .finance_domain import example_dossier
    from .pricing_demo import example_cases

    workflow = template().model_dump(mode="json")
    operation = (
        operations()[0]
        .model_copy(
            update={
                "id": "example.lookup.v1",
                "schema_version": 2,
                "connection": "synthetic-fixture",
            }
        )
        .model_dump(mode="json")
    )
    draft = template().model_copy(update={"id": "example-service-brief"})
    submission = {
        "release_id": "rel_" + "a" * 24,
        "inputs": workflow["example_input"],
        "idempotency_key": "example-request-key",
    }
    definition = {
        "id": "present",
        "label": "Flag present count",
        "description": "",
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": [{"name": "count", "type": "integer"}],
        "output_fields": [{"name": "present", "type": "boolean"}],
        "constraints": {},
        "derived": [],
        "table": None,
        "outputs": {"present": {"id": "yes", "op": "literal", "type": "boolean", "value": True}},
        "cases": [
            {
                "id": "count-case",
                "inputs": {"count": 2},
                "expect": {"kind": "output", "outputs": {"present": True}},
            }
        ],
    }
    pin = {"id": "present", "version": 1, "digest": digest(definition)}
    logic_workflow = Workflow.model_validate(
        {
            "id": "count-check",
            "name": "Count check",
            "schema_version": 4,
            "inputs": definition["inputs"],
            "example_input": {"count": 2},
            "nodes": [
                {
                    "id": "check",
                    "kind": "logic",
                    "label": "Check count",
                    "logic": pin,
                    "bindings": {"count": {"source": "input", "field": "count"}},
                },
                {
                    "id": "output",
                    "kind": "publish",
                    "label": "Publish flag",
                    "bindings": {"present": {"source": "check", "field": "present"}},
                },
            ],
            "edges": [{"source": "check", "target": "output"}],
            "logic_definitions": {pin["digest"]: {**pin, "definition": definition}},
        }
    )
    import_base = {
        **definition,
        "derived": [
            {
                "id": "derived-count",
                "name": "adjusted",
                "expr": {
                    "id": "adjusted-base",
                    "op": "ref",
                    "name": "count",
                },
            }
        ],
    }
    import_example = {"document": WorkflowBundle.build(logic_workflow, []).model_dump(mode="json")}
    return {
        "/api/workflow-types/{type_id}/workflows": {
            "id": "finance-acr-demo-v1",
            "name": "Pricing change review",
            "optional": ["summary"],
        },
        "/api/workflows/{workflow_id}/cases/test": {
            "revision": 1,
            "cases": [
                {
                    "name": case.name,
                    "inputs": case.inputs,
                    "action": case.action,
                    "expected_outcome": case.expected_outcome,
                    "expected": {"route": case.expected_route},
                }
                for case in example_cases()
            ],
        },
        "/api/workflows/{workflow_id}/cases/confirm": {
            "revision": 1,
            "results_digest": "a" * 64,
            "summary_digest": "b" * 64,
        },
        "/api/releases/{release_id}/requests": {
            "form": {"requested": "120.00", "opa_status": "none"},
            "idempotency_key": "example-form-request",
        },
        "/api/workflows/{workflow_id}/pricing-cases/test": {
            "revision": 1,
            "cases": [c.model_dump(mode="json") for c in example_cases()],
        },
        "/api/workflows/{workflow_id}/pricing-cases/confirm": {
            "revision": 1,
            "results_digest": "a" * 64,
            "summary_digest": "b" * 64,
        },
        "/api/pricing-review/example-input": {"requested": "120.00", "opa_status": "none"},
        "/api/releases/{release_id}/decline": {"reason": "Synthetic: add a case for the edge."},
        "/api/certifications": {
            "type_id": "supplier-onboarding",
            "version": 1,
            "process_owner": "00000000-0000-4000-8000-000000000001",
            "security_reviewer": "00000000-0000-4000-8000-000000000002",
            "signed_on": "2026-12-10",
            "filed_at": "Synthetic review folder, item 1",
        },
        "/api/pricing-review/v2/requests": {
            "workflow_id": "example-pricing-review",
            "request_id": "SYN-ACR-0000000000000000example",
            "key": "example-request-key",
        },
        "/api/pricing-review/v2/runs/{run_id}/decision": {
            "action": "approve",
            "not_raiser_confirmed": False,
        },
        "/api/logic/assistance/import": {
            "definition": import_base,
            "format": "spreadsheet_formula",
            "source": "=A1+1",
            "mapping": {"cells": {"A1": "count"}, "target": "adjusted"},
        },
        "/api/logic/assistance/test": {"definition": definition},
        "/api/logic/assistance/compare": {
            "definition": definition,
            "digest": pin["digest"],
            "cases": [
                {
                    "id": "another-count",
                    "inputs": {"count": 8},
                    "expect": {"kind": "output", "outputs": {"present": True}},
                }
            ],
        },
        "/api/logic/parse": {"source": "1 + 2", "id_prefix": "sum"},
        "/api/logic/definitions/{logic_id}": {
            "revision": 0,
            "visibility": "private",
            "workflow_id": "count-check",
            "definition": definition,
            "case_reasons": {},
        },
        "/api/logic/definitions/{logic_id}/versions/{version}/approval": {"digest": pin["digest"]},
        "/api/logic/definitions/{logic_id}/guideline-preview": {
            "label": "Synthetic pricing guidelines",
            "sample": "baseline",
        },
        "/api/logic/definitions/{logic_id}/test": {"revision": 1, "digest": pin["digest"]},
        "/api/logic/definitions/{logic_id}/publish": {"revision": 1, "digest": pin["digest"]},
        "/api/logic/workflows/{workflow_id}": {
            "revision": 0,
            "spec": logic_workflow.model_dump(mode="json"),
        },
        "/api/logic/validate": logic_workflow.model_dump(mode="json"),
        "/api/logic/workflows/{workflow_id}/qualify": {"revision": 1},
        "/api/logic/import": import_example,
        "/api/logic/import/preview": import_example,
        "/api/session/identity": {"access_code": "replace-with-local-fixture-code"},
        "/api/reviews/{review_id}/decisions": {
            "packet_digest": "a" * 64,
            "decision": "approve",
            "reason": "Checked the synthetic proposal and source evidence.",
            "idempotency_key": "example-review-key",
        },
        "/api/operations": operation,
        "/api/connectors": {"id": "example-pack", "version": "1.0.0", "operations": [operation]},
        "/api/imports/preview": {"document": draft.model_dump_json()},
        "/api/imports": {"document": draft.model_dump_json()},
        "/api/workflows/{workflow_id}": {"spec": workflow, "revision": 1},
        "/api/workflows/{workflow_id}/authoring-surface": {"revision": 1, "surface": "python"},
        "/api/workflows/{workflow_id}/publish": {"revision": 1},
        "/api/validate": workflow,
        "/api/runs": submission,
        "/api/submissions": submission,
        "/api/submissions/by-key/give-up": {"key": "example-request-key"},
        "/api/finance/cases/{acr_id}": {
            "dossier": example_dossier(),
            "expected_generation": 0,
            "request_key": "example-source-key",
        },
        "/api/finance/runs/{run_id}/consume": {"request_key": "example-claim-key"},
        "/api/finance/cases/{acr_id}/assignment": {
            "assignee": "author",
            "expected_generation": 1,
            "request_key": "example-assignment-key",
        },
        "/api/finance/cases/{acr_id}/events": {
            "event_id": "demo-event-1",
            "sequence": 1,
            "revision": 1,
            "status": "submitted",
            "source_time": "2026-11-16T12:00:00Z",
            "request_key": "example-event-key",
        },
        "/api/access/scope-grants/{type_id}/{grantee}": {"values": ["*"]},
        "/api/access/applications/{object_id}": {
            "display_name": "Synthetic calling application",
            "workflow_ids": ["synthetic-workflow"],
        },
    }


def _audit_operation(
    method: str, path: str, operation: dict[str, Any], request_example: Any
) -> dict[str, Any]:
    request = operation.get("requestBody", {}).get("content", {}).get("application/json")
    if request is not None and request_example is not None:
        request["example"] = request_example
    responses = operation["responses"]
    has_example = request is not None and request_example is not None
    if path == "/api/capabilities":
        responses["200"]["content"]["application/json"]["example"] = (
            runtime_capabilities().model_dump(mode="json")
        )
        has_example = True
    run_events = path == "/api/runs/{run_id}/events"
    finance_events = path == "/api/finance/cases/{acr_id}/events" and method == "get"
    if run_events:
        identity = {
            "run_id": "run_" + "a" * 24,
            "release_id": "rel_" + "b" * 24,
            "release_digest": "c" * 64,
        }
        responses["200"]["content"]["application/json"]["example"] = {
            "schema_version": 1,
            **identity,
            "events": [
                {
                    **identity,
                    "event_id": "evt_" + "d" * 24,
                    "sequence": 1,
                    "time": "2026-11-12T00:00:00+00:00",
                    "type": "submitted",
                    "status": "queued",
                }
            ],
            "next_cursor": "example-cursor-issued-by-runtime",
            "has_more": False,
        }
        has_example = True
    statuses = {403, 413, 500}
    if run_events or finance_events:
        statuses.add(410)
    if path != "/api/session":
        statuses.add(401)
        security: dict[str, list[str]] = {"StudioSession": []}
        if method != "get":
            security["StudioCsrf"] = []
        operation["security"] = [security]
    if "{" in path:
        statuses.add(404)
    if request is not None or operation.get("parameters"):
        statuses.add(422)
    if path not in {"/api/session", "/api/session/identity", "/api/capabilities"}:
        statuses.add(409)
    for status in sorted(statuses):
        schema = _ERROR_SCHEMA
        if status == 422 and request is not None:
            typed_error = _ERROR_SCHEMA
            if path.startswith("/api/logic/"):
                typed_error = {
                    **_ERROR_SCHEMA,
                    "properties": {
                        **_ERROR_SCHEMA["properties"],
                        "field": {"type": "string"},
                        "clause_id": {"type": "string"},
                    },
                }
            schema = {"oneOf": [typed_error, _STRICT_JSON_SCHEMA]}
        responses[str(status)] = {
            "description": (
                "The request exceeds the 64 KiB limit."
                if status == 413 and not path.startswith("/api/logic/")
                else _ERRORS[status]
            ),
            "content": {"application/json": {"schema": schema}},
        }
    if run_events or finance_events:
        responses["410"]["content"]["application/json"]["example"] = {
            "code": "cursor_expired" if run_events else "finance_cursor_expired",
            "message": (
                "Read the current run, then restart at the retained events."
                if run_events
                else "Read the current case snapshot, then restart at retained events."
            ),
        }
    notes = [_DYNAMIC[path]] if path in _DYNAMIC else []
    if path in _TYPED_NOTES:
        notes.append(_TYPED_NOTES[path])
    if (method, path) in _REFUSAL_NOTES:
        notes.append(_REFUSAL_NOTES[method, path])
    if run_events:
        notes.append(
            "The runtime retains 1000 events per run. Persist next_cursor after processing the full page. On HTTP 410, read the current snapshot and explicitly restart without a cursor."
        )
    if finance_events:
        notes.append(
            "The simulator retains 100 events per case. A cursor stays bound to the workspace and case. On HTTP 410, read the current case and explicitly restart without the expired cursor."
        )
    if request is not None:
        notes.append(
            "Strict JSON failures use a detail field; other validation errors use code and message."
        )
    dynamic_response = path in _DYNAMIC and path not in {"/api/validate", "/api/connectors"}
    if method == "get" and path == "/api/runs":
        dynamic_response = False
    return {
        "method": method.upper(),
        "path": path,
        "request": "typed" if request is not None or operation.get("parameters") else "none",
        "response": "workflow_dependent" if dynamic_response else "typed",
        "example": "synthetic" if has_example else "none",
        "notes": notes,
    }


class AuditedAPI(FastAPI):
    """FastAPI application with offline documentation for the actual runtime routes."""

    def openapi(self) -> dict[str, Any]:
        document = super().openapi()
        if "x-workflow-studio-schema-audit" in document:
            return document
        examples = _request_examples()
        examples["/api/workflows/{workflow_id}/cases/compare"] = examples[
            "/api/workflows/{workflow_id}/cases/test"
        ]
        document.setdefault("components", {})["securitySchemes"] = {
            "StudioSession": {"type": "apiKey", "in": "cookie", "name": "studio_session"},
            "StudioCsrf": {"type": "apiKey", "in": "header", "name": "x-studio-csrf"},
        }
        document["x-workflow-studio-schema-audit"] = {
            "schema_version": 1,
            "operations": [
                _audit_operation(method, path, operation, examples.get(path))
                for path, methods in sorted(document["paths"].items())
                for method, operation in sorted(methods.items())
                if method in _METHODS
            ],
        }
        return document
