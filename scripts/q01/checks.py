"""Q01's independent expectations. Only public dimension names and hashes enter the report."""

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from itertools import product
from pathlib import Path


@dataclass(frozen=True)
class Cell:
    kind: str
    version: int
    optional: tuple[str, ...]
    language: str
    profile: str

    @property
    def pricing(self):
        return self.kind == "pricing-review"

    @property
    def label(self):
        variant = "+".join(self.optional) or "base"
        return f"{self.kind}-v{self.version}/{variant}/{self.profile}/{self.language}"


def cells():
    variants = ((), ("extract",), ("summarise",), ("extract", "summarise"))
    definitions = [("pricing-review", v, opt) for v, opt in product((2, 3), variants)]
    definitions.extend([("supplier-onboarding", 1, ()), ("sales-movers-review", 1, ())])
    for definition, profile, language in product(
        definitions, ("local", "application"), ("python", "typescript")
    ):
        yield Cell(*definition, language, profile)


def complete(rows):
    expected = {cell.label: cell for cell in cells()}
    if sorted(row["cell"] for row in rows) != sorted(expected):
        return False
    for row in rows:
        cell = expected[row["cell"]]
        effects = {"approved": 1, "returned": 0}
        hashes = ["release_digest", "project_sha256"]
        refusals = ["python-edit", "python-import"]
        if cell.pricing:
            refusals.extend(["canvas-edit", "canvas-import"])
            effects["expired"] = 0
            hashes.append("equivalent_digest")
            if not cell.optional:
                hashes.append("successor_digest")
        route = "pricing" if cell.pricing else "generic"
        if (
            row.get("passed") is not True
            or row.get("phase") != "complete"
            or row.get("authoring_verified") is not True
            or row.get("cross_surface_refusals") != refusals
            or (cell.pricing and row.get("pending_recovered_by_key") is not True)
            or row.get("recovered_by_key") is not True
            or row.get("second_caller_denied") != list(effects)
            or row.get("rejected_responses")
            != (["malformed", "wrong-digest"] if cell.pricing else [])
            or any(key.endswith("failure") for key in row)
            or not 3 <= row.get("cases", 0) <= 12
            or any(not re.fullmatch("[a-f0-9]{64}", row.get(name, "")) for name in hashes)
            or len({row[name] for name in hashes}) != len(hashes)
            or canonical(row.get("effects")) != canonical(effects)
            or row.get("submissions") != [{"route": route, "status": 202}] * len(effects)
        ):
            return False
    return True


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def check_projection(saved, packet):
    expected = {
        "request_id": packet["request"]["request_id"],
        "resubmission": packet["request"]["resubmission"],
        "route": packet["route"]["id"],
        "approval_level": packet["approval_level"],
        "packet_digest": packet["digest"],
        "findings": [
            {
                "rule_version": finding["rule_version"],
                "label": {"source": "source", "ai-assisted": "AI-assisted"}[finding["class"]],
            }
            for finding in packet["findings"]
        ],
    }
    # JSON comparison distinguishes an integer resubmission from a boolean or a float.
    assert type(expected["resubmission"]) is int
    assert canonical(saved) == canonical(expected)


def query(db: Path, sql: str, args=()):
    with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        return conn.execute(sql, args).fetchall()


def check_effects(db, run_id, fields, *, caller="fixture"):
    rows = query(db, "SELECT run_id, fields FROM effects")
    markers = query(db, "SELECT consumer, run_id FROM consumed")
    assert markers == ([] if run_id is None else [(caller, run_id)])
    if run_id is None:
        assert fields is None and not rows
    else:
        assert len(rows) == 1 and rows[0][0] == run_id
        assert canonical(json.loads(rows[0][1])) == canonical(fields)
    return len(rows)


def check_recovery(db, key, run_id, reference):
    assert query(db, "SELECT request_key, run_id FROM intents") == [(key, run_id)]
    references = query(db, "SELECT request_key, reference FROM admission_refs")
    assert references == ([] if reference is None else [(key, reference)])


def check_summary(summary):
    text = " ".join(summary["saves"])
    fields = re.findall(r"\b([a-z_]+) \((string|integer|array|boolean|number|object)\)", text)
    assert sorted(fields) == sorted(
        [
            ("request_id", "string"),
            ("resubmission", "integer"),
            ("route", "string"),
            ("approval_level", "string"),
            ("findings", "array"),
            ("packet_digest", "string"),
        ]
    )
    assert "rule_version" in text and "label" in text
