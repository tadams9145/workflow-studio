"""Version 2's checks: findings and a route, in two classes (BU-18).

Source rules read only source, request and guideline values. The one AI-assisted rule reads
AI-proposed values as well, and can only add a finding; no rule reads another's finding. When
an AI-assisted rule adds nothing, or there is no extraction to read, its check is "not
verified", never "passed".
"""

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from ..broker.pricing_source import restricted_attachment
from . import guideline as g


@dataclass(frozen=True)
class Facts:
    """What the source said, by read. Nothing here came from a model."""

    request: dict[str, Any]
    raiser: dict[str, Any]
    agreement: dict[str, Any]
    lines: list[dict[str, Any]]
    attachments: list[dict[str, Any]]
    prices: dict[str, dict[str, Any]]
    rates: dict[str, dict[str, Any]]
    open_changes: list[dict[str, Any]]
    approval_levels: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ProposalLinks:
    """Indices refer to the original request and document arrays within this packet."""

    by_line: dict[int, list[int]] = field(default_factory=dict)
    extra: list[int] = field(default_factory=list)
    ambiguous: list[int] = field(default_factory=list)


def proposal_links(facts: Facts, proposals: list[dict[str, Any]]) -> ProposalLinks:
    """Match once for both rule evaluation and display. Never join repeated items by order."""
    by_item: dict[str, list[int]] = defaultdict(list)
    by_value: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for index, line in enumerate(facts.lines):
        by_item[line["item"]].append(index)
        by_value[_key(line["item"], line["requested_price"], line["currency"])].append(index)
    links = ProposalLinks()
    for proposal_id, row in enumerate(proposals):
        item = row.get("item")
        if not item:
            links.ambiguous.append(proposal_id)
            continue
        candidates = by_item.get(item)
        if not candidates:
            links.extra.append(proposal_id)
            continue
        if len(candidates) != 1:
            # With repeated items, only a unique amount and currency identify the line.
            candidates = by_value.get(_key(item, row.get("price"), row.get("currency")), [])
            if len(candidates) != 1 or row.get("price_status", "value") != "value":
                links.ambiguous.append(proposal_id)
                continue
        links.by_line.setdefault(candidates[0], []).append(proposal_id)
    return links


# Fixed pack rules. Imported tables carry their own field names from their frozen operands.
_FIXED_FIELDS = {
    "scope.division": ("agreement.division",),
    "flight.open-change": ("open_changes.status",),
    "request.no-lines": ("lines",),
    "line.change-type": ("change_type",),
    "line.no-current-price": ("current_price",),
    "document.missing": ("change_type", "attachments.document_type"),
    "document.restricted": ("attachments.document_type", "attachments.restricted"),
    "raiser.not-authorised": ("raiser.authorized", "raiser.divisions", "agreement.division"),
    "price.zero": ("requested_price",),
    "price.below-floor": ("requested_price", "floor_price"),
    "price.decrease": ("requested_price", "current_price"),
    "machine.below-rate": ("requested_price", "machine_rate"),
    "line.senior-change-type": ("change_type",),
    "line.end-date": ("effective_to",),
    "price.approval-limit": ("requested_price",),
    "document.price-differs": ("item", "requested_price", "currency"),
}


@dataclass(frozen=True)
class Finding:
    rule_id: str
    rule_version: str
    rule_class: g.RuleClass
    label: str
    outcome: str
    route: str
    lines: tuple[str, ...] = ()
    source_fields: tuple[str, ...] | None = None
    proposal_ids: tuple[int, ...] = ()

    def wire(self) -> dict[str, Any]:
        return {
            "id": self.rule_id,
            "rule_version": self.rule_version,
            "class": self.rule_class,
            "label": self.label,
            "outcome": self.outcome,
            "route": self.route,
            "lines": list(self.lines),
            "source_fields": list(
                _FIXED_FIELDS.get(self.rule_id, ())
                if self.source_fields is None
                else self.source_fields
            ),
            "proposal_ids": list(self.proposal_ids),
        }


@dataclass(frozen=True)
class Evaluation:
    findings: tuple[Finding, ...]
    checks: tuple[dict[str, str], ...]
    outcome: str
    route: str

    def source_findings(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.rule_class == "source")

    def approval_level(self) -> str:
        return g.APPROVAL_LEVELS[self.route]


def _decimal(value: object) -> Decimal | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def _current(facts: Facts, line: dict[str, Any]) -> Decimal | None:
    price = facts.prices.get(line["item"], {}).get("current_price", line.get("current_price"))
    return _decimal(price)


def _source_hits(facts: Facts) -> dict[str, tuple[str, ...]]:
    """Each source rule that fires, with the lines it fired on."""
    hits: dict[str, tuple[str, ...]] = {}

    def when(rule_id: str, lines: Iterable[dict[str, Any]] | bool) -> None:
        if isinstance(lines, bool):
            if lines:
                hits[rule_id] = ()
            return
        ids = tuple(line["line_id"] for line in lines)
        if ids:
            hits[rule_id] = ids

    division = facts.agreement.get("division")
    when("scope.division", division not in g.DIVISIONS)
    when("flight.open-change", any(c.get("status") == "open" for c in facts.open_changes))
    when("request.no-lines", not facts.lines)
    when("line.change-type", (ln for ln in facts.lines if ln["change_type"] not in g.CHANGE_TYPES))
    when("line.no-current-price", (ln for ln in facts.lines if _current(facts, ln) is None))
    filed = {a.get("document_type") for a in facts.attachments}
    when(
        "document.missing",
        (
            ln
            for ln in facts.lines
            if not g.REQUIRED_DOCUMENTS.get(ln["change_type"], frozenset()) <= filed
        ),
    )
    restricted = any(
        restricted_attachment(a.get("document_type"), a.get("restricted"))
        for a in facts.attachments
    )
    when("document.restricted", restricted)
    when(
        "raiser.not-authorised",
        not facts.raiser.get("authorized") or division not in facts.raiser.get("divisions", []),
    )
    when("price.zero", (ln for ln in facts.lines if _decimal(ln["requested_price"]) == 0))
    when(
        "price.below-floor",
        (
            ln
            for ln in facts.lines
            if (floor := _decimal(facts.prices.get(ln["item"], {}).get("floor_price"))) is not None
            and Decimal(ln["requested_price"]) < floor
        ),
    )
    when(
        "price.decrease",
        (
            ln
            for ln in facts.lines
            if (current := _current(facts, ln)) is not None
            and Decimal(ln["requested_price"]) < current
        ),
    )
    when(
        "machine.below-rate",
        (
            ln
            for ln in facts.lines
            if ln["change_type"] == "machine"
            and (rate := _decimal(facts.rates.get(ln["item"], {}).get("rate"))) is not None
            and Decimal(ln["requested_price"]) < rate
        ),
    )
    when(
        "line.senior-change-type",
        (ln for ln in facts.lines if ln["change_type"] in g.SENIOR_CHANGE_TYPES),
    )
    when("line.end-date", (ln for ln in facts.lines if ln.get("effective_to") is not None))
    when(
        "price.approval-limit",
        (
            ln
            for ln in facts.lines
            if Decimal(ln["requested_price"]) >= Decimal(g.SENIOR_APPROVAL_FROM)
        ),
    )
    return hits


def _key(item: object, price: object, currency: object) -> tuple[str, str, str]:
    parsed = _decimal(price)
    shown = format(parsed.normalize(), "f") if parsed is not None else f"unparsed:{price}"
    return (str(item), shown, str(currency))


def _document_price_hits(
    facts: Facts, extraction: dict[str, Any] | None
) -> tuple[tuple[str, ...], tuple[int, ...]] | None:
    """Local pack's aggregate comparison, with unambiguous references on each side."""
    if not extraction or not extraction.get("lines"):
        return None
    stated = [_key(p.get("item"), p.get("price"), p.get("currency")) for p in extraction["lines"]]
    requested = [_key(ln["item"], ln["requested_price"], ln["currency"]) for ln in facts.lines]
    if Counter(stated) == Counter(requested):
        return None
    # A count mismatch among otherwise identical rows does not identify which
    # occurrence differs. Keep the finding, but do not guess at a link.
    in_request, in_document = set(requested), set(stated)
    lines = tuple(
        line["line_id"]
        for line, key in zip(facts.lines, requested, strict=True)
        if key not in in_document
    )
    proposals = tuple(index for index, key in enumerate(stated) if key not in in_request)
    return lines, proposals


def evaluate(facts: Facts, *, extraction: dict[str, Any] | None) -> Evaluation:
    hits = _source_hits(facts)
    ai = _document_price_hits(facts, extraction)
    findings: list[Finding] = []
    checks: list[dict[str, str]] = []
    for rule in g.RULES:
        if rule.rule_class == "source":
            fired = rule.id in hits
            lines = hits.get(rule.id, ())
            status = "fired" if fired else "passed"
        else:
            fired = ai is not None
            lines = ai[0] if ai is not None else ()
            status = "fired" if fired else "not-verified"
        checks.append({"rule": rule.id, "class": rule.rule_class, "status": status})
        if fired:
            findings.append(
                Finding(
                    rule.id,
                    rule.version_id,
                    rule.rule_class,
                    rule.label,
                    rule.outcome,
                    rule.route,
                    lines,
                    proposal_ids=ai[1]
                    if rule.rule_class == "ai-assisted" and ai is not None
                    else (),
                )
            )
    outcome = next(
        (o for o in g.OUTCOME_ORDER if any(f.outcome == o for f in findings)), "eligible"
    )
    route = max((f.route for f in findings), key=g.rank, default="standard-review")
    return Evaluation(tuple(findings), tuple(checks), outcome, route)
