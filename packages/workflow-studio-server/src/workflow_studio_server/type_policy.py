"""Server-reviewed admission and scope declarations for certified workflow types.

The two installed domain adapters keep their historical pins. A scoped generic pack
binds its policy, observation paths and operation digests to its portable type pin.
"""

import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Literal

from .contracts import Binding, Operation, digest, fields_map

if TYPE_CHECKING:
    from .type_packs import ObservedField, TypePack


@dataclass(frozen=True)
class ScopeKind:
    name: str
    values: tuple[str, ...]


@dataclass(frozen=True)
class FixtureRecord:
    """Look up a single input ID in an approved synthetic read, never in caller data."""

    operation: str
    key: str
    unique: bool = False


@dataclass(frozen=True)
class PackPolicy:
    admission: Literal["generic", "finance", "source"] = "generic"
    scope: ScopeKind | None = None
    record: FixtureRecord | None = None

    def fingerprint(
        self, operations: tuple[Operation, ...], observed: tuple["ObservedField", ...]
    ) -> str:
        return digest(
            {
                "version": 1,
                "policy": asdict(self),
                "operations": {op.id: digest(op) for op in operations},
                "observations": {field.name: field.model_dump(mode="json") for field in observed},
            }
        )


def check_policy(pack: "TypePack") -> None:
    from . import finance, type_packs

    policy = pack.policy
    scope, record = policy.scope, policy.record
    if scope is not None and (
        not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", scope.name)
        or not isinstance(scope.values, tuple)
        or not scope.values
        or len(set(scope.values)) != len(scope.values)
        or any(not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,31}", value) for value in scope.values)
    ):
        raise ValueError(
            "Declare distinct named scope values. The wildcard is reserved for grants."
        )
    # A declaration cannot opt another type into the built-in domain adapters or
    # send a domain workflow through generic admission by dropping its declaration.
    if (policy.admission == "finance") != finance.protected_id(pack.descriptor.workflow_id):
        raise ValueError("Finance admission requires the installed Finance adapter.")
    # The reserved Finance pack must be checkable against its own definition before
    # regenerating the SDK copy. The registry separately verifies that shipped pin.
    if policy.admission != "finance" and (
        (policy.admission == "source") != type_packs.requires_case_runner(pack.descriptor)
    ):
        raise ValueError("Source admission requires an installed source adapter.")
    if policy.admission in ("finance", "source"):
        if scope is None or record is not None:
            raise ValueError("A domain admission declares its own scope and resolver.")
    elif policy.admission != "generic" or (scope is None) != (record is None):
        raise ValueError("A scoped generic admission needs both a scope and a record lookup.")
    if pack.descriptor.policy_digest is not None or record is not None:
        if pack.descriptor.policy_digest != policy.fingerprint(pack.operations, pack.observed):
            raise ValueError(
                "The certified type must pin its current policy, reads and observations."
            )
    if record is None or scope is None:
        return
    op = next((item for item in pack.operations if item.id == record.operation), None)
    if (
        op is None
        or op.connection != "synthetic-fixture"
        or not op.fixture_cases
        or len(op.inputs) != 1
        or op.inputs[0].name != record.key
        or op.inputs[0].type != "string"
        or not op.inputs[0].required
        or op.inputs[0].nullable
        or type(record.unique) is not bool
    ):
        raise ValueError("Resolve a record through one synthetic read keyed by a required string.")
    output = fields_map(op.outputs).get(scope.name)
    if (
        output is None
        or output.type != "string"
        or not output.required
        or output.nullable
        or any(
            not case.inputs[record.key]
            or case.response is None
            or case.response.get(scope.name) not in scope.values
            for case in op.fixture_cases
        )
    ):
        raise ValueError("Each approved record must identify one declared scope value.")
    for spec in pack.descriptor.templates():
        node = next((item for item in spec.nodes if item.operation == op.id), None)
        if (
            node is None
            or node.bindings.get(record.key) != Binding(source="input", field=record.key)
            or fields_map(spec.inputs).get(record.key) != op.inputs[0]
        ):
            raise ValueError("Each variant must read the scoped record using the request ID.")


def scopes(packs: Iterable["TypePack"]) -> dict[str, ScopeKind]:
    """Grants apply across versions. Combine their values only within one scope kind."""
    kinds: dict[str, ScopeKind] = {}
    unscoped: set[str] = set()
    records: dict[str, tuple[str, bool] | None] = {}
    for pack in packs:
        name = pack.descriptor.id
        kind = pack.policy.scope
        record = pack.policy.record
        identity = (record.key, record.unique) if record is not None else None
        if records.setdefault(name, identity) != identity:
            raise ValueError("All versions must agree on a record's identity and duplicate policy.")
        if kind is None:
            unscoped.add(name)
        else:
            previous = kinds.get(name, kind)
            if previous.name != kind.name:
                raise ValueError("All versions of a type must agree on its scope kind.")
            kinds[name] = ScopeKind(kind.name, tuple(dict.fromkeys(previous.values + kind.values)))
    if unscoped.intersection(kinds):
        raise ValueError("A type cannot mix scoped and unscoped versions.")
    return kinds
