"""Generated fictional requests, document material and source change history."""

import hashlib
import random
from dataclasses import asdict, dataclass, replace
from typing import Literal

from .contracts import AttachmentMaterial, Request, content_digest, request_wire

FIXTURE_PROFILE = "acr-corpus@1"
INITIAL_EDITION = "edition-a"
LATER_EDITION = "edition-b"
SOURCE_VERSION = "fixture-acr-source-1"
SUPPORTED_DIVISION = "SYN-MERCURY"
OTHER_DIVISION = "SYN-NEPTUNE"
_SEED = "eva-force-acr-corpus-20261129-v1"


def _id(namespace: str, counter: int) -> str:
    return hashlib.sha256(f"{_SEED}:{namespace}:{counter}".encode()).hexdigest()[:20]


def _agr(counter: int) -> str:
    return f"SYN-AGR-{_id('agreement', counter)}"


@dataclass(frozen=True, slots=True)
class SourceChange:
    agreement_id: str
    edition: str
    change_id: str
    status: Literal["open", "closed"]


@dataclass(frozen=True, slots=True)
class FixtureCase:
    case_id: str
    request: Request


@dataclass(frozen=True, slots=True)
class Corpus:
    cases: tuple[FixtureCase, ...]
    attachments: tuple[AttachmentMaterial, ...]
    changes: tuple[SourceChange, ...]

    def request_at(self, acr_id: str, edition: str) -> Request | None:
        return next(
            (
                case.request
                for case in self.cases
                if case.request.acr_id == acr_id and case.request.edition == edition
            ),
            None,
        )

    def open_change_ids(self, agreement_id: str, edition: str) -> list[str]:
        return [
            change.change_id
            for change in self.changes
            if change.agreement_id == agreement_id
            and change.edition == edition
            and change.status == "open"
        ]

    def to_wire(self) -> dict[str, object]:
        return {
            "profile": FIXTURE_PROFILE,
            "provenance": "generated_fixture",
            "cases": [
                {"case_id": case.case_id, "request": request_wire(case.request)}
                for case in self.cases
            ],
            "attachments": [asdict(entry) for entry in self.attachments],
            "changes": [asdict(change) for change in self.changes],
        }

    @property
    def content_digest(self) -> str:
        return content_digest(self.to_wire())


@dataclass(frozen=True, slots=True)
class _Row:
    price: str = "150.00"
    reference: str | None = "140.00"
    category: str = "supply"
    item: str | None = None
    currency: str = "USD"


def _item(counter: int) -> str:
    return f"SYN-ITEM-{_id('item', counter)[:8]}"


def _doc(counter: int, *fields: str) -> AttachmentMaterial:
    return AttachmentMaterial.from_wire(
        {
            "attachment": {
                "artifact_ref": f"doc-{_id('document', counter)}",
                "kind": "text",
                "source_version": SOURCE_VERSION,
            },
            "filename": f"{_id('filename', counter)}.txt",
            "normalized_text": "\n".join(
                ("Amendment note", f"Folio: {_id('folio', counter)}", *fields)
            ),
        }
    )


def _proposal(item: str, price: str, currency: str = "USD") -> str:
    return f"Proposed: {item}|{price}|{currency}"


def build_corpus() -> Corpus:
    """Build the versioned 43-request input artifact without reading from storage."""
    pair_item = _item(310)
    documents = (
        _doc(1, "Reference: SYN-NOTE-Q2"),
        _doc(2, "Reference: SYN-NOTE-J4"),
        _doc(3, "Reference: SYN-NOTE-M5"),
        _doc(4, "Reference: SYN-NOTE-P7"),
        _doc(5, "Reference: SYN-NOTE-T4"),
        _doc(6, "Reference: SYN-NOTE-F8"),
        _doc(7, "Reference: SYN-NOTE-N4"),
        _doc(8, "Note: Prepared for discussion."),
        _doc(9, "Reference:"),
        _doc(10, _proposal(_item(28), "162.00")),
        _doc(11, _proposal(_item(29), "150.00", "CAD")),
        _doc(12, _proposal(_item(301), "150.00")),
        _doc(13, _proposal(pair_item, "150.00")),
        _doc(14, _proposal(pair_item, "165.00")),
        _doc(15, _proposal(pair_item, "171.00")),
        _doc(16, _proposal(_item(35), "pending")),
        _doc(17, "Handling: restricted", "Note: The schedule stays with the author."),
        _doc(18, "Reference: SYN-NOTE-B5"),
        _doc(19, "Reference: SYN-NOTE-R1"),
        _doc(20, _proposal(_item(400), "180.00")),
        _doc(21, "Reference: SYN-NOTE-X3"),
    )

    def case(
        ordinal: int,
        *rows: _Row,
        document_ids: tuple[int, ...] = (),
        division: str = SUPPORTED_DIVISION,
        agreement: int | None = None,
        acr: int | None = None,
        edition: str = INITIAL_EDITION,
    ) -> FixtureCase:
        request = Request.from_wire(
            {
                "acr_id": f"SYN-ACR-{_id('request', ordinal if acr is None else acr)}",
                "agreement_id": _agr(ordinal if agreement is None else agreement),
                "edition": edition,
                "division": division,
                "lines": [
                    {
                        "line_id": f"line-{_id('line', 100 * ordinal + offset)}",
                        "item": _item(ordinal) if row.item is None else row.item,
                        "currency": row.currency,
                        "requested_price": row.price,
                        "reference_price": row.reference,
                        "category": row.category,
                    }
                    for offset, row in enumerate(rows)
                ],
                "attachments": [asdict(documents[index - 1].attachment) for index in document_ids],
            }
        )
        return FixtureCase(_id("harness", ordinal), request)

    cases = (
        case(1, _Row()),
        case(2, _Row("175.50", "170.00", currency="CAD")),
        case(3, _Row("144.75", "144.25"), document_ids=(1,)),
        case(4, _Row()),
        case(5, _Row("178.25", "172.00")),
        case(6, _Row("190.00", "175.00", currency="CAD")),
        case(7, _Row()),
        case(8, _Row("160.00", "140.00")),
        case(9, _Row("165.00", "150.00", currency="CAD")),
        case(10, _Row()),
        case(11, _Row("172.00", "141.00")),
        case(12, _Row("160.00", "153.00"), document_ids=(2,)),
        case(13, _Row("99.99", "90.00")),
        case(14, _Row("100.00", "90.00")),
        case(15, _Row("100.01", "90.00"), document_ids=(3,)),
        case(16, _Row("149.00", "150.00")),
        case(17, _Row("130.00", "140.00", currency="CAD")),
        case(18, _Row("125.00", "150.00"), document_ids=(4,)),
        case(19, _Row("140.00", "130.00", "machine")),
        case(20, _Row("160.00", "160.00", "machine")),
        case(21, _Row("200.00", "180.00", "machine"), document_ids=(5,)),
        case(22, _Row(), _Row(), _Row("95.00", "90.00", item=_item(221)), document_ids=(6,)),
        case(23, _Row(), _Row("135.00", "150.00", item=_item(231))),
        case(24, _Row(), _Row("180.00", None, "machine", _item(241)), document_ids=(7,)),
        case(25, _Row(category="documented")),
        case(26, _Row(category="documented"), document_ids=(8,)),
        case(27, _Row(category="documented"), document_ids=(9,)),
        case(28, _Row(), document_ids=(10,)),
        case(29, _Row(), document_ids=(11,)),
        case(30, _Row(), document_ids=(12,)),
        case(31, _Row(item=pair_item), document_ids=(13, 14), agreement=310),
        case(32, _Row(item=pair_item), document_ids=(14, 15), agreement=310),
        case(33, _Row(item=pair_item), document_ids=(13, 15), agreement=310),
        case(34),
        case(35, _Row(), document_ids=(16,)),
        case(36, _Row(), document_ids=(17,)),
        case(37, _Row(), division=OTHER_DIVISION, document_ids=(18,)),
        case(38, _Row(category="project")),
        case(39, _Row(category="project"), division=OTHER_DIVISION, document_ids=(19,)),
        case(40, _Row(item=_item(400)), agreement=400, acr=400),
        case(
            41,
            _Row("180.00", "170.00", item=_item(400)),
            document_ids=(20,),
            agreement=400,
            acr=400,
            edition=LATER_EDITION,
        ),
        case(42, _Row("399.99", "390.00")),
        case(43, _Row("400.00", "390.00"), document_ids=(21,)),
    )
    history: tuple[tuple[int, Literal["open", "closed"]], ...] = (
        (4, "open"),
        (5, "open"),
        (6, "open"),
        (7, "closed"),
        (8, "closed"),
        (9, "closed"),
        (110, "open"),
        (111, "open"),
        (112, "open"),
    )
    changes = tuple(
        SourceChange(_agr(agreement), INITIAL_EDITION, f"change-{_id('change', offset)}", status)
        for offset, (agreement, status) in enumerate(history)
    )
    return Corpus(cases, documents, changes)


def permute_corpus(corpus: Corpus) -> tuple[Corpus, dict[str, str]]:
    """Rekey harness identities and filenames, leaving every business input unchanged."""
    mapping = {
        case.case_id: _id("rekeyed-harness", index) for index, case in enumerate(corpus.cases)
    }
    cases = [replace(case, case_id=mapping[case.case_id]) for case in corpus.cases]
    random.Random(f"{_SEED}:order-control").shuffle(cases)
    attachments = tuple(
        replace(entry, filename=f"{_id('rekeyed-filename', index)}.txt")
        for index, entry in enumerate(corpus.attachments)
    )
    return Corpus(tuple(cases), attachments, corpus.changes), mapping
