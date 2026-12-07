"""The certified workflow types this Studio offers, and what each needs beyond its definition.

A pack pairs a certified type with the operations and rules it uses, its starting example
cases, the form a requester or an example case fills in, and the values of a review packet
that a case may assert on. Every module in `studio_lab.packs` must define `PACK`; adding a
type adds a module and changes no other. A pack that does not fit its own type is refused
when the packs are loaded, so a type an analyst can choose can always complete its examples.

An analyst may build only certified types. Any other workflow is uncertified and needs the
separate right to author one.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
from importlib import import_module
from pkgutil import iter_modules
from typing import TYPE_CHECKING, Annotated, Any, Literal

from eva_workflow_sdk.certified_types import (
    CertifiedType,
    applicable,
    builtin,
    check_parts,
    structure,
)
from eva_workflow_sdk.contracts import TypePin
from eva_workflow_sdk.logic_contract import FrozenLogic
from eva_workflow_sdk.validation import validate_graph
from pydantic import Field, model_validator

from .contracts import Denied, Name, Operation, Wire, Workflow, check_payload, digest

if TYPE_CHECKING:
    from .runtime import Studio

Label = Annotated[str, Field(min_length=1, max_length=40)]


class PackFault(ValueError):
    """A shipped type pack is faulty, so the Studio must not start. The message names it."""


# Any moment will do for checking that a pack's own examples build valid requests.
_CHECKED_AT = "2026-01-01T00:00:00+00:00"


class Choice(Wire):
    value: Annotated[str, Field(min_length=1, max_length=80)]
    label: Label


class FormField(Wire):
    """One value a requester, or the author of an example case, fills in."""

    name: Name
    label: Label
    kind: Literal["text", "decimal", "choice"]
    default: Annotated[str, Field(max_length=80)]
    choices: Annotated[list[Choice], Field(max_length=12)] = Field(default_factory=list)


class ObservedField(Wire):
    """A value in the review packet that an example case may state an expectation for."""

    name: Name
    label: Label
    path: Annotated[list[Name], Field(min_length=1, max_length=4)]
    choices: Annotated[list[Choice], Field(max_length=12)] = Field(default_factory=list)


class ExampleCase(Wire):
    """A made-up request, the reviewer's action, and what the workflow should then do.

    A case normally keeps form values, so it can be edited later and its request is built
    fresh each time it is rehearsed. A case written as a complete request keeps that
    request instead, and is re-stamped for rehearsal by the pack's `refresh_input`.
    """

    name: Name
    form: Annotated[dict[Name, str], Field(max_length=12)] | None = None
    inputs: dict[str, Any] | None = None
    action: Literal["approve", "reject"]
    expected_outcome: Literal["approved", "returned"]
    expected: Annotated[dict[Name, str], Field(max_length=8)] = Field(default_factory=dict)

    @model_validator(mode="after")
    def one_request(self) -> "ExampleCase":
        if (self.form is None) == (self.inputs is None):
            raise ValueError("A case keeps form values or a complete request, never both.")
        return self


def _unchanged(inputs: dict[str, Any], now: str) -> dict[str, Any]:
    return inputs


def _nothing(service: "Studio", team: str, actor: str, inputs: dict[str, Any]) -> None:
    return None


def _anyone(service: "Studio", team: str, actor: str, permission: str) -> None:
    return None


@dataclass(frozen=True)
class TypePack:
    descriptor: CertifiedType
    operations: tuple[Operation, ...]
    cases: tuple[ExampleCase, ...]
    form: tuple[FormField, ...]
    observed: tuple[ObservedField, ...]
    # Turn complete form values into the workflow's inputs at the given moment. Raise
    # ValueError for a value the form does not allow. Called once for each request; a
    # retry of the request reuses the inputs built the first time.
    build_input: Callable[[Mapping[str, str], str], dict[str, Any]]
    # The rule versions the type ships, each to be approved by a second person before use.
    rules: tuple[FrozenLogic, ...] = ()
    # Recover form values from inputs built earlier, for a type that has stored requests.
    read_form: Callable[[dict[str, Any]], dict[str, str]] | None = None
    # Re-stamp time-sensitive inputs so a stored scenario can be rehearsed later.
    refresh_input: Callable[[dict[str, Any], str], dict[str, Any]] = _unchanged
    # Whatever the type's own domain needs in place before new inputs are first submitted.
    before_submit: Callable[["Studio", str, str, dict[str, Any]], None] = _nothing
    # Refuse a person the type's own domain does not entitle to this permission.
    authorize: Callable[["Studio", str, str, str], None] = _anyone
    # What a reviewer or reader needs beyond the general rights, said in plain words.
    access_notes: tuple[str, ...] = ()

    def observe(self, fields: Mapping[str, Any]) -> dict[str, str | None]:
        """Read each observed value from a review packet's fields; absent values are None."""
        seen: dict[str, str | None] = {}
        for item in self.observed:
            value: Any = fields
            for part in item.path:
                value = value.get(part) if isinstance(value, Mapping) else None
            seen[item.name] = value if isinstance(value, str) else None
        return seen


def _unique(values: list[Any]) -> bool:
    return len(set(values)) == len(values)


def form_values(pack: TypePack, form: Mapping[str, str]) -> dict[str, str]:
    """Complete form values with the form's defaults, refusing what the form does not allow."""
    fields = {field.name: field for field in pack.form}
    if not set(form) <= set(fields):
        raise ValueError("The form has no such field.")
    values = {name: form.get(name, field.default) for name, field in fields.items()}
    for name, value in values.items():
        if fields[name].kind == "choice" and value not in {c.value for c in fields[name].choices}:
            raise ValueError("The form does not offer that choice.")
    return values


def build(pack: TypePack, case: ExampleCase, now: str) -> dict[str, Any]:
    """The request a case stands for at the given moment; raise ValueError if it has none."""
    if case.inputs is not None:
        return pack.refresh_input(case.inputs, now)
    return pack.build_input(form_values(pack, case.form or {}), now)


def check(pack: TypePack) -> None:
    """Refuse a pack whose operations, rules, form or cases do not fit its type."""
    kind = pack.descriptor
    parts: list[tuple[str, Any]] = [
        *((f"the operation {item.id}", item) for item in pack.operations),
        *((f"version {item.version} of the rule {item.id}", item) for item in pack.rules),
        *((f"the case {json.dumps(item.name)}", item) for item in pack.cases),
        *((f"the form field {json.dumps(item.name)}", item) for item in pack.form),
        *((f"the observed value {json.dumps(item.name)}", item) for item in pack.observed),
    ]
    for label, item in parts:
        try:
            # A copy made with changed fields skips validation; what is shipped must still hold.
            type(item).model_validate(item.model_dump(mode="json"))
        except ValueError:
            raise ValueError(f"The {kind.id} pack ships {label}, which is not valid.") from None
    for field in pack.form:
        for choice in field.choices:
            if choice.value != choice.value.strip():
                raise ValueError(
                    f"The {kind.id} pack's form field {field.name} offers the choice "
                    f"{json.dumps(choice.value)}, which has leading or trailing whitespace."
                )
    operations = {operation.id: operation for operation in pack.operations}
    used = {role.operation for role in kind.roles if role.kind == "operation"}
    pinned_rules = {
        (node.logic.id, node.logic.version, node.logic.digest)
        for variant in kind.templates()
        for node in variant.nodes
        if node.logic is not None
    }
    if len(operations) != len(pack.operations) or set(operations) != used:
        raise ValueError(f"The {kind.id} pack must supply exactly the operations its type uses.")
    shipped = [(rule.id, rule.version, rule.digest) for rule in pack.rules]
    if not _unique(shipped) or set(shipped) != pinned_rules:
        raise ValueError(f"The {kind.id} pack must supply exactly the rule versions its type pins.")
    if check_parts(kind, operations):
        raise ValueError(f"The {kind.id} type must mark exactly its AI operations as drafts.")
    for variant in kind.templates():
        present = {node.operation for node in variant.nodes if node.operation}
        catalog = {name: operations[name] for name in present}
        # Judged by this pack's own definition, never by a shipped copy of the same type.
        if (
            validate_graph(variant, catalog)
            or structure(variant, kind)
            or check_parts(kind, catalog)
        ):
            raise ValueError(f"A variant of the {kind.id} type is not valid for its operations.")
    observed = {item.name: item for item in pack.observed}
    if not _unique([field.name for field in pack.form]) or len(observed) != len(pack.observed):
        raise ValueError(f"The {kind.id} pack repeats a form field or an observed value.")
    if not _unique([case.name for case in pack.cases]) or not 3 <= len(pack.cases) <= 12:
        raise ValueError(f"The {kind.id} pack needs three to twelve differently named cases.")
    agrees = {"approve": "approved", "reject": "returned"}
    if any(agrees[case.action] != case.expected_outcome for case in pack.cases):
        raise ValueError(f"The {kind.id} pack has a case whose outcome its action cannot give.")
    if {case.expected_outcome for case in pack.cases} != {"approved", "returned"}:
        # The starting cases must be able to pass the gate: one approved, one returned.
        raise ValueError(f"The {kind.id} pack needs a case that is approved and one returned.")
    for case in pack.cases:
        try:
            for name, value in case.expected.items():
                choices = {choice.value for choice in observed[name].choices}
                if choices and value not in choices:
                    raise ValueError("A case expects a value the workflow cannot report.")
            check_payload(list(kind.templates()[0].inputs), build(pack, case, _CHECKED_AT))
        except ValueError:
            raise ValueError(f"The {kind.id} pack's example cases do not fit its type.") from None
        except (KeyError, TypeError) as error:
            # A lookup or type failure, possibly in the pack's own code: say which.
            raise ValueError(
                f"The {kind.id} pack's example cases do not fit its type ({_error_type(error)})."
            ) from None


def _error_type(error: BaseException) -> str:
    """The name of an exception's type, without running anything the exception defines."""
    try:
        name = type.__getattribute__(type(error), "__name__")
    except Exception:
        return "an exception"
    return name if isinstance(name, str) else "an exception"


def _type_id(pack: Any) -> str | None:
    """A pack's certified type ID when it can be read safely, else None."""
    try:
        kind = object.__getattribute__(pack, "descriptor")
        value = kind.__dict__.get("id")
    except Exception:
        return None
    return value if type(value) is str else None


def _named(error: BaseException, kind: str | None) -> str | None:
    """The message of a refusal check() made for this pack, which already names its type.

    Nothing the message defines is run: it counts only when it is plain text, so reading it
    cannot itself fail.
    """
    if kind is None or type(error) is not ValueError:
        return None
    try:
        message = error.args[0] if len(error.args) == 1 else None
    except Exception:
        return None
    if type(message) is not str or not str.startswith(message, f"The {kind} "):
        return None
    return message


def _fault(
    module: str | None, pack: Any, error: BaseException, *, loading: bool = False
) -> PackFault:
    """A fault for one pack module that names it, and its type when that can be read."""
    if isinstance(error, PackFault):
        return error
    what = _error_type(error)
    if module is None:
        return PackFault(f"The shipped certified types could not be compared ({what}).")
    if loading:
        return PackFault(f"The module packs.{module} could not be loaded ({what}).")
    kind = _type_id(pack)
    named = _named(error, kind)
    if named is not None:
        # check()'s own refusal names the type; the module is added so both are always given.
        return PackFault(f"packs.{module}: {named}")
    if kind is None:
        return PackFault(f"The module packs.{module} failed its check ({what}).")
    return PackFault(f"The {kind} pack in packs.{module} failed its check ({what}).")


def _load(package: Any, module: str) -> TypePack:
    """Import one pack module and check its pack; any failure is a fault naming it."""
    pack: Any = None
    try:
        loaded = import_module(f"{package.__name__}.{module}")
    except Exception as error:
        raise _fault(module, None, error, loading=True) from None
    try:
        pack = getattr(loaded, "PACK", None)
        if not isinstance(pack, TypePack):
            raise PackFault(f"The module packs.{module} must define PACK as a type pack.")
        check(pack)
        # The registry reads these for every pack; read them here so a failure is named.
        kind = pack.descriptor
        kind.pin()
        for operation in pack.operations:
            digest(operation)
    except Exception as error:
        raise _fault(module, pack, error) from None
    return pack


@cache
def _registry() -> tuple[tuple[TypePack, ...], dict[TypePin, TypePack]]:
    """Load and check every shipped pack; raise PackFault naming the pack, or both packs."""
    from . import packs as package

    found: list[tuple[str, TypePack]] = []
    for module in sorted(iter_modules(package.__path__), key=lambda item: item.name):
        found.append((module.name, _load(package, module.name)))
    current: tuple[str | None, Any] = (None, None)
    try:
        by_id: dict[str, str] = {}
        by_workflow: dict[str, str] = {}
        for name, pack in found:
            current = (name, pack)
            kind = pack.descriptor
            if kind.id in by_id:
                raise PackFault(
                    f"The modules packs.{by_id[kind.id]} and packs.{name} both define the "
                    f"certified type {kind.id}."
                )
            by_id[kind.id] = name
            if kind.workflow_id is not None:
                if kind.workflow_id in by_workflow:
                    raise PackFault(
                        f"The {by_workflow[kind.workflow_id]} and {kind.id} types both reserve "
                        f"the workflow ID {kind.workflow_id}."
                    )
                by_workflow[kind.workflow_id] = kind.id
        current = (None, None)
        shipped = {kind.workflow_id: kind.pin() for kind in builtin()}
        for name, pack in found:
            current = (name, pack)
            kind = pack.descriptor
            if kind.workflow_id is not None and shipped.get(kind.workflow_id) != kind.pin():
                raise PackFault(
                    f"The {kind.id} type differs from the copy the SDK ships, so run "
                    "scripts/build_certified_types.py to regenerate that copy."
                )
        documents: dict[Any, tuple[str, str]] = {}
        for name, pack in found:
            current = (name, pack)
            kind = pack.descriptor
            for operation in pack.operations:
                first, seen = documents.setdefault(operation.id, (kind.id, digest(operation)))
                if seen != digest(operation):
                    raise PackFault(
                        f"The {first} and {kind.id} types define the operation {operation.id} "
                        "differently."
                    )
            for rule in pack.rules:
                key = (rule.id, rule.version)
                first, seen = documents.setdefault(key, (kind.id, rule.digest))
                if seen != rule.digest:
                    raise PackFault(
                        f"The {first} and {kind.id} types define version {rule.version} of the "
                        f"rule {rule.id} differently."
                    )
        offered = tuple(pack for _name, pack in found)
        pins: dict[TypePin, TypePack] = {}
        for name, pack in found:
            current = (name, pack)
            pins[pack.descriptor.pin()] = pack
    except Exception as error:
        raise _fault(current[0], current[1], error) from None
    return offered, pins


def validate() -> None:
    """Check the shipped packs before a workspace is opened or seeded.

    Every way the Studio starts calls this first. A faulty pack stops the start with a
    PackFault that names it; no pack is skipped, so what is offered never changes silently.
    """
    _registry()


def packs() -> tuple[TypePack, ...]:
    """Every certified type this Studio offers, each checked against its own definition."""
    return _registry()[0]


def get(type_id: str) -> TypePack:
    """Return the pack for a certified type ID; raise KeyError for an unknown one."""
    for pack in packs():
        if pack.descriptor.id == type_id:
            return pack
    raise KeyError(type_id)


def pinned(pin: TypePin) -> TypePack | None:
    """Return the offered pack with exactly this pin, or None."""
    return _registry()[1].get(pin)


def for_workflow(spec: Workflow) -> TypePack | None:
    """Return the pack of the certified type a workflow belongs to, or None.

    A workflow that names a certified type this Studio does not offer raises
    `certified_types.TypeUnavailable`; it is never treated as uncertified.
    """
    available = packs()
    kind = applicable(spec, [pack.descriptor for pack in available])
    return next((pack for pack in available if pack.descriptor is kind), None)


def certified_type_of(spec: Workflow) -> str | None:
    """Return the ID of the certified type this workflow belongs to, or None."""
    pack = for_workflow(spec)
    return None if pack is None else pack.descriptor.id


def install(service: "Studio", team: str, pack: TypePack, *, author: str, approver: str) -> None:
    """Register and approve a pack's operations and rule versions, as two different people.

    All or nothing: every part is written in one transaction, so a refusal at any step
    leaves the workspace exactly as it was and no reader sees a part-installed pack.
    """
    if author == approver:
        raise Denied(
            "independent_approver_required",
            "A second person must approve the parts of a certified type.",
            403,
        )
    with service.joined():
        _install(service, team, pack, author=author, approver=approver)


def _install(service: "Studio", team: str, pack: TypePack, *, author: str, approver: str) -> None:
    from . import custom_logic

    for operation in pack.operations:
        record = service.get("operation", operation.id, team, required=False)
        if record is None:
            service.register(team, operation, actor=author)
        elif digest(record["operation"]) != digest(operation):
            raise Denied("operation_exists", "The workspace contains a different operation.", 409)
        ownership = service.get("operation_governance", operation.id, team)
        if (
            record is None
            or record["status"] != "approved"
            or ownership.get("approved_by") != approver
        ):
            service.approve(team, operation.id, actor=approver)
    for rule in pack.rules:
        custom_logic.install_version(service, team, rule, author=author, approver=approver)
