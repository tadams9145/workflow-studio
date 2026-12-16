"""Resolve admission, roles and result fields from verified, immutable release data.

These are the targets a protocol permits. The installed generator and deployed server
must also support the target. Availability and grants are never part of a type pin.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal

from . import pricing_result
from .bundles import BundleContent
from .certified_types import (
    CertifiedType,
    PackDeclaration,
    TypeUnavailable,
    applicable,
    builtin,
    role_nodes,
)
from .contracts import FieldSpec, Operation, ReleaseRecord, TypePin, Workflow, digest
from .release_contract import ReleaseContract
from .validation import node_outputs, projection_fields

_TARGETS = ("python-local", "python-application", "typescript-local", "typescript-application")
PRICING = PackDeclaration(
    schema_version=1,
    admission_mode="pricing",
    scope="division",
    scope_resolver="agreement.division",
    reviewer="independent-of-requester-and-raiser",
    result_projection=pricing_result.PROJECTION,
    result_digest=digest(pricing_result.SavedResult.model_json_schema()),
    caller_targets=_TARGETS,
)
# A self-consistent digest is not evidence that the installed SDK knows this protocol.
# The two pre-correction definitions are read-only. Their summaries described the
# reviewed bindings instead of the projection used by the dedicated pricing pipeline.
_HISTORICAL = {
    2: "86eb81e87cca07268f3ffc9449f382fd4174df398b56645f9a72ab43bb743936",
    3: "a3f69b0c56c9eacfe1b56138f8a14adda3c9eb00c08877e1bdcfc8af688f072f",
}
_PRICING = {
    2: "d0da76ee6b9b9cf08e1457ceaeb9f22d62a14731ad6df15c2c49983a930649d5",
    3: "abd22310dc28595adc2438511a4a5f20bbc2d50dd875c0bad83ce7b235df0433",
}
_OPERATIONS = {
    "pricing-v2.read-request.v1": "0f17d5ee8094d563063580fc16502e8ac694d93ccf18004818549f443e2943f7",
    "pricing-v2.read-context.v1": "a072a74a514900a8053ebbd0132a6fe90a40fc84ac2feef23e62f434a8f47abf",
    "extract-from-attachments": "a4df290d81442469467c86ba35e13f1e2f7c7da865ce482dc46457c0fac60097",
    "pricing-summary-v2": "39711719d7a11083895589722f095b980804540725642b908248dd6bee184749",
}
_DISCREPANCY = (
    "The historical summary differs from the approved pricing result. "
    "Confirm the corrected summary and activate a new release before exporting."
)
_UNKNOWN = "The certified protocol is unavailable. Install a matching reviewed type and SDK."


@dataclass(frozen=True, kw_only=True)
class PackCapabilities:
    admission_mode: Literal["generic", "pricing"]
    scope: str | None
    scope_resolver: str | None
    reviewer: str
    result_projection: str
    caller_targets: tuple[str, ...]
    export_blocker: str | None
    variants: tuple[tuple[str, ...], ...]

    def require_codegen(self, language: str) -> None:
        """Standalone dossier clients can validate already registered inputs in either language."""
        if (
            self.scope_resolver == "dossier.division"
            and language == "typescript"
            and not self.export_blocker
        ):
            return
        self.require_target(language)

    def require_target(self, language: str, *, application: bool = False) -> None:
        if self.export_blocker:
            raise TypeUnavailable(self.export_blocker)
        target = f"{language}-{'application' if application else 'local'}"
        if target not in self.caller_targets:
            if self.scope_resolver == "dossier.division":
                raise TypeUnavailable(
                    "Only the local Python project can refresh and register a pricing v1 dossier. "
                    "Choose an active pricing v2 or v3 release for TypeScript or a "
                    "registered application."
                )
            raise TypeUnavailable(
                "Choose a supported language and caller profile for this release."
            )


@dataclass(frozen=True)
class RolePorts:
    node_id: str | None
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    ports: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class ReleaseCapabilities(PackCapabilities):
    roles: dict[str, RolePorts]
    optional: tuple[str, ...]
    result_fields: dict[str, list[FieldSpec]]
    result_schema: dict[str, Any]


def historical_pricing_pin(pin: TypePin) -> bool:
    """The two exact UAT-3 pricing definitions, independent of today's offered packs."""
    return pin.id == "pricing-review" and pin.digest == _HISTORICAL.get(pin.version)


def for_type(kind: CertifiedType | None) -> PackCapabilities:
    """Select a reviewed implementation, never executable data from a carried definition."""
    variants = kind.optional_variants() if kind else ((),)
    if kind is not None and kind.id == "pricing-review" and kind.version != 1:
        pin = kind.pin()
        historical = historical_pricing_pin(pin)
        if not historical and (
            pin.digest != _PRICING.get(pin.version) or kind.capabilities != PRICING
        ):
            raise TypeUnavailable(_UNKNOWN)
        return PackCapabilities(
            admission_mode=PRICING.admission_mode,
            scope=PRICING.scope,
            scope_resolver=PRICING.scope_resolver,
            reviewer=PRICING.reviewer,
            result_projection=PRICING.result_projection,
            caller_targets=() if historical else PRICING.caller_targets,
            export_blocker=_DISCREPANCY if historical else None,
            variants=variants,
        )
    if kind is not None and (
        kind.capabilities is not None
        or any(role.guideline_operation is not None for role in kind.roles)
    ):
        raise TypeUnavailable(_UNKNOWN)
    finance = kind is not None and kind.id == "pricing-review"
    if kind is not None and finance and kind.pin() not in {entry.pin() for entry in builtin()}:
        raise TypeUnavailable(_UNKNOWN)
    return PackCapabilities(
        admission_mode="generic",
        scope="division" if finance else None,
        scope_resolver="dossier.division" if finance else None,
        reviewer="independent-of-requester" if kind else "workflow",
        result_projection="publish-bindings-v1",
        caller_targets=("python-local",) if finance else _TARGETS,
        export_blocker=None,
        variants=variants,
    )


def verify_operations(protocol: PackCapabilities, operations: Mapping[str, Operation]) -> None:
    """The dedicated executor can only implement the reviewed pricing operations."""
    if protocol.admission_mode == "pricing" and any(
        _OPERATIONS.get(name) != digest(op) for name, op in operations.items()
    ):
        raise TypeUnavailable(_UNKNOWN)


def _resolve(
    spec: Workflow, catalog: dict[str, Operation], carried: CertifiedType | None
) -> ReleaseCapabilities:
    kind = carried if carried is not None else applicable(spec, builtin())
    protocol = for_type(kind)
    verify_operations(protocol, catalog)
    pricing = protocol.admission_mode == "pricing"
    # Export embeds the complete immutable contract, including the draft's example.
    # Replacing only example-input.json would still distribute an unreviewed source ID.
    if (
        pricing
        and not protocol.export_blocker
        and (
            kind is None or not any(spec.example_input == v.example_input for v in kind.templates())
        )
    ):
        protocol = replace(
            protocol,
            caller_targets=(),
            export_blocker=(
                "Restore the certified synthetic example input and activate a new release "
                "before exporting this pricing workflow."
            ),
        )
    published = {
        node.id: pricing_result.result_fields()
        if pricing
        else projection_fields(spec, catalog, node)
        for node in sorted(spec.nodes, key=lambda n: n.id)
        if node.kind == "publish"
    }
    schema = (
        pricing_result.SavedResult.model_json_schema()
        if pricing
        else {
            "branches": {
                node_id: [field.model_dump(mode="json") for field in fields]
                for node_id, fields in published.items()
            }
        }
    )
    assigned = role_nodes(spec, kind) if kind else {}
    roles = {}
    for role_id, node in assigned.items():
        outputs = (
            published[node.id] if node.kind == "publish" else node_outputs(spec, catalog, node)
        )
        roles[role_id] = RolePorts(
            node.id,
            tuple(sorted(node.bindings)),
            tuple(field.name for field in outputs),
            tuple(sorted(edge.port for edge in spec.edges if edge.source == node.id)),
        )
    if pricing:
        # The request form and the open-change check are part of the pricing pipeline.
        # Neither corresponds to an editable node in these definitions.
        roles["request"] = RolePorts(None, (), tuple(f.name for f in spec.inputs), ("next",))
        roles["in-flight"] = RolePorts(None, ("open_changes",), ("route",), ("next",))
    optional = (
        tuple(r.role for r in kind.roles if not r.required and r.role in assigned) if kind else ()
    )
    return ReleaseCapabilities(
        **vars(protocol),
        roles=roles,
        optional=optional,
        result_fields=published,
        result_schema=schema,
    )


def for_bundle(content: BundleContent) -> ReleaseCapabilities:
    """Resolve generator fields from a validated portable workflow or frozen release bundle."""
    try:
        checked = BundleContent.model_validate(content)
    except (ValueError, TypeError, RecursionError):
        raise ValueError(
            "Invalid workflow bundle. Check the pinned definition and operations."
        ) from None
    return _resolve(
        checked.workflow, {op.id: op for op in checked.operations}, checked.certified_type
    )


def for_release(
    release: ReleaseContract | ReleaseRecord | Mapping[str, Any],
) -> ReleaseCapabilities:
    """Recheck both digests, including mutable nested fields of in-memory models."""
    try:
        if isinstance(release, ReleaseContract) or (
            isinstance(release, Mapping) and "release" in release
        ):
            material = ReleaseContract.model_validate(release).release.material
        else:
            material = ReleaseRecord.model_validate(release).material
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Invalid release. Check its material and digest.") from None
    return _resolve(material.spec, material.operations, material.certified_type)
