"""Version 2 on the other lanes' parts: lane 9A's source, lane 9I's attachments, 9C's table.

- The source is lane 9A's contract adapter, ``HttpContractSource``, in front of its synthetic
  mock. Locally the two are joined by an in-process transport, so nothing opens a socket.
- Extraction is lane 9I's ``AttachmentBroker``, which lists, fetches, parses and extracts by
  itself. Its file findings bind the run's attachment manifest at admission.
- The check is lane 9C's approved guideline table, evaluated line by line through
  ``guidelines.evaluate``. An unapproved table version refuses, and the run is held.

Around the table the pack keeps a few fixed checks the table's facts cannot express: the
agreement's division, a change in flight, a request with no lines, a missing current price, a
restricted document (read 4), and one AI-assisted check for a document that names an item the
request does not.

Model faults never change a route. A refused or malformed extraction leaves every AI-assisted
check "not verified". A price the document states as pending or not as a number is different:
lane 9I extracts it faithfully, at a location it verified, with its own status, and the table's
AI-assisted row for it can add a finding. That is the narrow reading of case 35 the owner ruled.
"""

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import asdict
from typing import Any

import httpx
from workflow_studio_sdk.logic_contract import LogicPin

from .. import custom_logic, guidelines
from ..broker.attachments import AttachmentBroker, Extraction, ScriptedAttachmentModel
from ..broker.source_http import HttpContractSource
from ..contracts import Denied
from ..interfaces.broker import OperationRef
from . import guideline as g
from . import pack, scheduling
from .broker import DirectExtractionBroker
from .pack import GUIDELINE_TABLE_ID as GUIDELINE_ID
from .pipeline import Calls, CallsExtractor, Extractor
from .rules import Evaluation, Facts, Finding, _source_hits, proposal_links

GUIDELINE_LABEL = "Synthetic pricing guidelines, version 2"
# The rule owner's synthetic table. The first eight rows are lane 9C's baseline; the rest
# carry the corpus's synthetic minimum price and senior approval limit, its change types, and
# the two AI-assisted document checks for currency and for a price not stated as a number.
GUIDELINE_CSV = guidelines.synthetic_csv() + (
    "price.below-minimum,requested_price,lt,100.00,senior-review,"
    "Requested price is below the synthetic minimum.\n"
    "price.approval-limit,requested_price,ge,400.00,senior-review,"
    "Requested price is at or above the senior approval limit.\n"
    "line.senior-change-type,change_type,eq,machine,senior-review,"
    "Machine changes need senior review.\n"
    "line.change-type,change_type,not_in,supply|machine|documented,return-to-preparer,"
    "The line's change type is not covered by this guideline.\n"
    "document.currency-differs,document_currency,ne,requested_currency,return-to-preparer,"
    "AI-proposed document currency differs from the source request.\n"
    "document.price-not-stated,document_price_status,ne,value,return-to-preparer,"
    "A document states no numeric price for a requested line.\n"
)
# The pack's fixed checks, from its own rule list.
STRUCTURAL = (
    "scope.division",
    "flight.open-change",
    "request.no-lines",
    "line.no-current-price",
    "document.restricted",
)
UNREQUESTED_ITEM = "document.unrequested-item"
_OUTCOME_FOR_ROUTE = {"senior-review": "additional_review", "return-to-preparer": "insufficient"}


# Lane 9A's mock, loaded on first use. A local test server may set its own subclass here first.
SyntheticPricingSource: Any = None


def mock_source(clock: Callable[[], str] | None = None) -> HttpContractSource:
    """Lane 9A's adapter and mock, joined in process. Every answer is marked synthetic.

    The mock lives in the synthetic data package, which no production image holds (06-SPECS
    section 12); without it this raises ``ModuleNotFoundError``, on every call: nothing of
    the package is kept here once loaded, so a Studio without it never has a mock."""
    synthetic = SyntheticPricingSource
    if synthetic is None:
        from ..mock_source import SyntheticPricingSource as synthetic
    return HttpContractSource(
        "http://synthetic-source.invalid",
        "synthetic",
        transport=httpx.MockTransport(synthetic(clock)),
    )


def attachment_broker(source: Any) -> AttachmentBroker:
    return AttachmentBroker(source, ScriptedAttachmentModel())


# Extraction (lane 9I).


class _DirectExtractor(CallsExtractor):
    """Put the native attachment broker behind the same attempt boundary as the service."""

    def __init__(self, broker: AttachmentBroker):
        self.broker = broker

    def bind(self, calls: Calls) -> Extractor:
        def extract(
            request_id: str, edition: str | None, facts: Facts, notes: list[str]
        ) -> dict[str, Any] | None:
            if not facts.attachments:
                return None
            if self.broker.model is None:
                return extraction_lines(Extraction("skipped"), notes)
            text = facts.request.get("notes", "")
            pinned = {a["attachment_id"]: a.get("bytes_digest") for a in facts.attachments}
            if calls.journal is None:
                # Isolated corpus and evaluation calls do not use a deployment's model budget.
                execution = (
                    calls.broker.execution
                    if isinstance(calls.broker, scheduling.LeasedBroker)
                    else scheduling.current.get()
                )
                result = self.broker.extract(
                    request_id,
                    edition=edition,
                    notes=text,
                    pinned=pinned,
                    before_dispatch=execution.check_dispatch if execution else None,
                )
                if execution:
                    execution.check_dispatch()
                return extraction_lines(result, notes)
            inputs = {
                "request_id": request_id,
                "edition": edition,
                "notes": text,
                "pinned": pinned,
            }
            operation = OperationRef(pack.EXTRACT, calls.journal.models[pack.EXTRACT], "generate")
            assert calls.clock is not None
            adapter = DirectExtractionBroker(self.broker, calls.clock, calls.journal.check_dispatch)
            answer = calls.call("extract", operation, inputs, direct=adapter.invoke)
            return extraction_lines(
                Extraction.from_wire(answer.output)
                if answer.status == "ok"
                else Extraction(answer.status),
                notes,
            )

        return extract


def extractor(broker: AttachmentBroker) -> CallsExtractor:
    return _DirectExtractor(broker)


def extraction_lines(result: Any, notes: list[str]) -> dict[str, Any]:
    """Lane 9I's ``Extraction`` as the packet's proposed lines and file findings, whichever
    broker made it, with a note for each file not read and for an extraction not made."""
    files = [asdict(finding) for finding in result.files]
    for finding in result.files:
        if finding.reason is not None:
            notes.append(f"Attachment {finding.name} was not read: {finding.reason}.")
    if result.status != "ok":
        notes.append(
            {
                "refused": "The model declined to read the documents.",
                "malformed": "The model's answer did not fit.",
                "skipped": "Extraction was not run.",
            }.get(result.status, "The model was not available.")
            + " Document prices are not verified."
        )
        return {"lines": None, "files": files}
    # Item, price and currency at one verified location are one proposal.
    grouped: dict[tuple[Any, ...], dict[str, Any]] = defaultdict(dict)
    for value in result.values:
        where = asdict(value.location)
        row = grouped[tuple(where.values())]
        row.update({value.field: value.value, "where": where})
        if value.field == "requested_price":
            row["price_status"] = value.status
    lines = [
        {
            "item": row.get("item"),
            "price": row.get("requested_price"),
            "price_status": row.get("price_status"),
            "currency": row.get("currency"),
            "where": row["where"],
        }
        for row in grouped.values()
    ]
    return {"lines": lines, "files": files}


def manifest(facts: Facts, extraction: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The attachment list as read, each file with the digest the extraction saw."""
    digests = {
        f["attachment_id"]: f.get("bytes_digest") for f in (extraction or {}).get("files", [])
    }
    return [
        {**entry, "bytes_digest": digests.get(entry["attachment_id"])}
        for entry in facts.attachments
    ]


# The check (lane 9C).


def line_facts(facts: Facts, line: dict[str, Any]) -> dict[str, Any]:
    price = facts.prices.get(line["item"], {})
    source: dict[str, Any] = {"requested_price": line["requested_price"]}
    current = price.get("current_price", line.get("current_price"))
    if current is not None:
        source["current_price"] = current
    if price.get("floor_price") is not None:
        source["floor_price"] = price["floor_price"]
    if line["change_type"] == "machine":
        source["machine_price"] = line["requested_price"]
        rate = facts.rates.get(line["item"], {}).get("rate")
        if rate is not None:
            source["machine_rate"] = rate
    source["requested_currency"] = line["currency"]
    source["change_type"] = line["change_type"]
    source["end_date_changed"] = line.get("effective_to") is not None
    division = facts.agreement.get("division")
    source["raiser_authorized"] = bool(facts.raiser.get("authorized")) and division in (
        facts.raiser.get("divisions") or []
    )
    filed = {a.get("document_type") for a in facts.attachments}
    source["required_document_present"] = (
        g.REQUIRED_DOCUMENTS.get(line["change_type"], frozenset()) <= filed
    )
    return source


def checker(
    service: Any, team: str, actor: str, pin: LogicPin, *, workflow_id: str | None = None
) -> Callable[[Facts, dict[str, Any] | None], Evaluation]:
    """Check one run against the exact approved table. With the release's workflow, the table
    is loaded once for the run through 9C's ``load_approved_table`` and only that snapshot is
    used; without one (the corpus replay on an explicit pin) each line uses 9C's exact-pin
    ``evaluate``. Either way an unapproved or different table refuses."""

    def check(facts: Facts, extraction: dict[str, Any] | None) -> Evaluation:
        if workflow_id is not None:
            approved = guidelines.load_approved_table(
                service, team, actor, pin, workflow_id=workflow_id
            )

            def evaluate_line(source: dict[str, Any], ai: dict[str, Any]) -> dict[str, Any]:
                return approved.evaluate(source=source, ai_proposed=ai)

            table_rows = [dict(row) for row in approved.rows]
        else:

            def evaluate_line(source: dict[str, Any], ai: dict[str, Any]) -> dict[str, Any]:
                return guidelines.evaluate(service, team, actor, pin, source=source, ai_proposed=ai)

            table_rows = guidelines.rows(_definition(service, team, actor, pin))
        hits = {k: v for k, v in _source_hits(facts).items() if k in STRUCTURAL}
        # Each proposal a document makes for an item, as AI-proposed facts. A price whose
        # verified slot holds "pending" or no number gives its status and no price.
        proposals = (extraction or {}).get("lines") or []
        links = proposal_links(facts, proposals)
        table: dict[str, dict[str, Any]] = {}
        unverified: set[str] = set()
        for index, line in enumerate(facts.lines):
            source = line_facts(facts, line)
            # Run the source checks even when there is no unique proposal for this line.
            selected: Sequence[int | None] = links.by_line.get(index) or (None,)
            for proposal_id in selected:
                ai: dict[str, str] = {}
                if proposal_id is not None:
                    proposed = proposals[proposal_id]
                    if proposed.get("price_status"):
                        ai["document_price_status"] = str(proposed["price_status"])
                    if (
                        proposed.get("price") is not None
                        and proposed.get("price_status", "value") == "value"
                    ):
                        ai["document_price"] = str(proposed["price"])
                    if proposed.get("currency"):
                        ai["document_currency"] = str(proposed["currency"])
                result = evaluate_line(source, ai)
                unverified.update(result["unverified"])
                for found in result["findings"]:
                    entry = table.setdefault(
                        found["rule_id"], {**found, "lines": [], "proposals": []}
                    )
                    if line["line_id"] not in entry["lines"]:
                        entry["lines"].append(line["line_id"])
                    if found["classification"] == "ai-assisted" and proposal_id is not None:
                        entry["proposals"].append(proposal_id)
        rows = table_rows
        findings: list[Finding] = []
        checks: list[dict[str, str]] = []
        for rule in g.RULES:
            if rule.id in STRUCTURAL:
                fired = rule.id in hits
                checks.append(
                    {"rule": rule.id, "class": "source", "status": "fired" if fired else "passed"}
                )
                if fired:
                    findings.append(
                        Finding(
                            rule.id,
                            rule.version_id,
                            "source",
                            rule.label,
                            rule.outcome,
                            rule.route,
                            hits[rule.id],
                        )
                    )
        for row in rows:
            rule_id = row["rule_id"]
            assisted = guidelines.rule_class(row) == "ai-assisted"
            found = table.get(rule_id)
            if found is not None:
                status = "fired"
                findings.append(
                    Finding(
                        rule_id,
                        f"{pin.id}@{pin.version}/{rule_id}",
                        "ai-assisted" if assisted else "source",
                        found["finding"],
                        _OUTCOME_FOR_ROUTE.get(found["route"], "eligible"),
                        found["route"],
                        tuple(found["lines"]),
                        source_fields=tuple(
                            name
                            for name in (row["left"], guidelines._right_fact(row))
                            if name is not None and guidelines.FACTS[name][1] == "source"
                        ),
                        proposal_ids=tuple(found["proposals"]),
                    )
                )
            elif assisted:
                status = "not-verified"
            elif rule_id in unverified and facts.lines:
                status = "not-applicable"
            else:
                status = "passed"
            checks.append(
                {
                    "rule": rule_id,
                    "class": "ai-assisted" if assisted else "source",
                    "status": status,
                }
            )
        unrequested = links.extra
        checks.append(
            {
                "rule": UNREQUESTED_ITEM,
                "class": "ai-assisted",
                "status": "fired" if unrequested else "not-verified",
            }
        )
        if unrequested:
            findings.append(
                Finding(
                    UNREQUESTED_ITEM,
                    f"{g.GUIDELINE_ID}/{UNREQUESTED_ITEM}@1",
                    "ai-assisted",
                    "A document names an item that is not on the request",
                    "insufficient",
                    "return-to-preparer",
                    source_fields=("item",),
                    proposal_ids=tuple(unrequested),
                )
            )
        outcome = next(
            (o for o in g.OUTCOME_ORDER if any(f.outcome == o for f in findings)), "eligible"
        )
        route = max((f.route for f in findings), key=g.rank, default="standard-review")
        return Evaluation(tuple(findings), tuple(checks), outcome, route)

    return check


def _definition(service: Any, team: str, actor: str, pin: LogicPin) -> dict[str, Any]:
    frozen = custom_logic.version(service, team, actor, pin.id, pin.version)
    return dict(frozen["definition"])


# Publishing and approving the table, as a rule owner and a release owner do.


# Text rows' matching examples, written apart from the table they test.
_TEXT_EXAMPLES = {
    "line.senior-change-type": {"left_text": "machine"},
    "line.change-type": {"left_text": "project"},
    "document.currency-differs": {"left_text": "CAD", "right_text": "USD"},
    "document.price-not-stated": {"left_text": "pending"},
}


def _cases(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    cases = []
    for row in rows:
        kind = guidelines.FACTS[row["left"]][0]
        inputs = guidelines._inputs(row["rule_id"])
        if kind == "boolean":
            flag = row["right"] == "TRUE"
            inputs.update(left_flag=flag, right_flag=flag)
        elif kind in guidelines.TEXT:
            inputs.update(_TEXT_EXAMPLES[row["rule_id"]])
        elif row["operator"] in ("lt", "ne"):
            inputs.update(left_price="1.00", right_price="2.00")
        elif row["operator"] == "ge":
            inputs.update(left_price="2.00", right_price="1.00")
        cases.append(
            {
                "id": f"example-{row['rule_id']}",
                "inputs": inputs,
                "expect": {"kind": "output", "outputs": {"matched": True, "route": row["route"]}},
            }
        )
    cases.append(
        {
            "id": "example-no-matching-rule",
            "inputs": guidelines._inputs("no-matching-rule"),
            "expect": {"kind": "output", "outputs": {"matched": False, "route": "standard-review"}},
        }
    )
    return cases


def publish_table(service: Any, team: str, owner: str, source: str = GUIDELINE_CSV) -> LogicPin:
    """Import the CSV as a rule draft, test it and publish a version. It is not yet approved."""
    rows = guidelines.parse(source)
    definition = guidelines._definition(
        GUIDELINE_ID, GUIDELINE_LABEL, "Synthetic pricing guideline table", rows, _cases(rows)
    )
    current = service.get("logic_draft", GUIDELINE_ID, team, required=False)
    revision = current["revision"] if current else 0
    saved = custom_logic.save(
        service,
        team,
        owner,
        GUIDELINE_ID,
        custom_logic.SaveLogic(
            revision=revision,
            visibility="shared",
            workflow_id=None,
            definition=definition,
            case_reasons={},
        ),
    )
    stamp = {"revision": saved["revision"], "digest": saved["digest"]}
    tested = custom_logic.test(service, team, owner, GUIDELINE_ID, custom_logic.TestLogic(**stamp))
    if not tested.get("passed"):
        raise Denied("guideline_cases_failed", "The guideline table's cases did not pass.", 409)
    published = custom_logic.publish(
        service, team, owner, GUIDELINE_ID, custom_logic.PublishLogic(**stamp)
    )
    return LogicPin.model_validate({k: published[k] for k in ("id", "version", "digest")})


def approve_table(service: Any, team: str, approver: str, pin: LogicPin) -> None:
    custom_logic.approve(service, team, approver, pin.id, pin.version, pin.digest)


def latest_pin(service: Any, team: str, actor: str) -> LogicPin | None:
    versions = custom_logic.versions(service, team, actor, GUIDELINE_ID)
    if not versions:
        return None
    newest = max(versions, key=lambda v: v["version"])
    return LogicPin.model_validate({k: newest[k] for k in ("id", "version", "digest")})


def run_corpus(
    service: Any, team: str, actor: str, pin: LogicPin, *, with_model: bool = True
) -> list[Any]:
    """The 43 cases as case runs on these parts. Returns ``cases.CaseOutcome`` values."""
    from workflow_studio_synthetic.cases import build_corpus

    from .broker import InProcessPricingBroker
    from .cases import CaseOutcome
    from .pipeline import Calls, run_review

    source = mock_source()
    extract = extractor(attachment_broker(source) if with_model else AttachmentBroker(source, None))
    check = checker(service, team, actor, pin)
    outcomes = []
    for ordinal, fixture in enumerate(build_corpus().cases, start=1):
        request = fixture.request
        result = run_review(
            Calls(InProcessPricingBroker(source), team, f"case-{fixture.case_id}", "case"),
            request.acr_id,
            edition=request.edition,
            extractor=extract,
            checker=check,
        )
        if result.evaluation is None:
            raise RuntimeError(f"Case {ordinal} was held on {result.held_on}.")
        evaluation = result.evaluation
        outcomes.append(
            CaseOutcome(
                fixture.case_id,
                ordinal,
                evaluation.outcome,
                evaluation.route,
                tuple(f.rule_id for f in evaluation.source_findings()),
                tuple(c for c in evaluation.checks if c["class"] == "ai-assisted"),
            )
        )
    return outcomes
