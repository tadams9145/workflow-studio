"""Data-only contracts for immutable published workflow releases."""

from typing import Literal

from pydantic import model_validator
from typing_extensions import TypedDict

from .bundles import BundleContent, WorkflowBundle
from .contracts import (
    Name,
    Wire,
    digest,
    encoded,
    loads_document,
)
from .contracts import (
    ReleaseDigest as ReleaseDigest,
)
from .contracts import (
    ReleaseId as ReleaseId,
)
from .contracts import (
    ReleaseMaterial as ReleaseMaterial,
)
from .contracts import (
    ReleaseRecord as ReleaseRecord,
)
from .contracts import (
    ReleaseVersion as ReleaseVersion,
)
from .contracts import (
    WireTimestamp as WireTimestamp,
)
from .logic_contract import (
    LOGIC_ARTIFACT_MAX_BYTES,
    LOGIC_MANIFEST_MAX_BYTES,
    EvaluatorVersion,
    LanguageVersion,
    ProfileVersion,
)

# A release can contain operations registered in separate 64 KiB requests.
# Canonical JSON can triple the UTF-8 representation of non-ASCII characters.
RELEASE_CONTRACT_MAX_BYTES = 5 * 1024 * 1024


class _ManifestBase(TypedDict):
    workflow_id: Name
    release_id: ReleaseId
    release_digest: ReleaseDigest
    release_version: ReleaseVersion
    operation_digests: dict[Name, ReleaseDigest]
    generator_version: str


class ReleaseManifestV1(_ManifestBase):
    schema_version: Literal[1]


class LogicManifestEntry(TypedDict):
    id: Name
    version: ReleaseVersion
    language: LanguageVersion
    evaluator: EvaluatorVersion
    profile: ProfileVersion


class ReleaseManifestV2(_ManifestBase):
    schema_version: Literal[2]
    logic_digests: dict[ReleaseDigest, LogicManifestEntry]


ReleaseManifest = ReleaseManifestV1 | ReleaseManifestV2


class ReleaseContract(Wire):
    schema_version: Literal[1, 2]
    release: ReleaseRecord

    @model_validator(mode="after")
    def bounded_contract(self) -> "ReleaseContract":
        if (self.schema_version == 2) != (self.release.material.spec.schema_version == 4):
            raise ValueError("Workflow and release contract versions do not match.")
        maximum = (
            LOGIC_ARTIFACT_MAX_BYTES if self.schema_version == 2 else RELEASE_CONTRACT_MAX_BYTES
        )
        if len(encoded(self).encode()) > maximum:
            raise ValueError("Release contract is too large.")
        if self.schema_version == 2:
            material = self.release.material
            WorkflowBundle.build(
                material.spec,
                list(material.operations.values()),
                certified_type=material.certified_type,
            )
        return self

    @classmethod
    def load(cls, text: str | bytes) -> "ReleaseContract":
        try:
            document = loads_document(text, max_bytes=LOGIC_ARTIFACT_MAX_BYTES, max_depth=64)
            if (
                document.get("schema_version") != 2
                and len(text if isinstance(text, bytes) else text.encode())
                > RELEASE_CONTRACT_MAX_BYTES
            ):
                raise ValueError("Release contract is too large.")
            return cls.model_validate(document)
        except (ValueError, TypeError, RecursionError):
            raise ValueError(
                "Invalid release contract. Check its version, material and digest."
            ) from None

    def dumps(self) -> str:
        return encoded(self.model_validate(self))

    def manifest(self, generator_version: str) -> ReleaseManifest:
        release = self.model_validate(self).release
        common: _ManifestBase = {
            "workflow_id": release.workflow_id,
            "release_id": release.id,
            "release_digest": release.digest,
            "release_version": release.version,
            "operation_digests": {
                key: digest(release.material.operations[key])
                for key in sorted(release.material.operations)
            },
            "generator_version": generator_version,
        }
        if self.schema_version == 1:
            # Preserve the generated Python literal order for legacy releases.
            return {"schema_version": 1, **common}
        workflows = release.material.spec.transitive_workflows()
        logic = {key: pin for spec in workflows for key, pin in spec.logic_definitions.items()}
        manifest: ReleaseManifestV2 = {
            "schema_version": 2,
            "workflow_id": common["workflow_id"],
            "release_id": common["release_id"],
            "release_digest": common["release_digest"],
            "release_version": common["release_version"],
            "operation_digests": common["operation_digests"],
            "generator_version": common["generator_version"],
            "logic_digests": {
                key: {
                    "id": frozen.id,
                    "version": frozen.version,
                    "language": frozen.definition["language"],
                    "evaluator": frozen.definition["evaluator"],
                    "profile": frozen.definition["profile"],
                }
                for key, frozen in sorted(logic.items())
            },
        }
        if len(encoded(manifest).encode()) > LOGIC_MANIFEST_MAX_BYTES:
            raise ValueError("Release manifest is too large.")
        return manifest

    def bundle(self) -> BundleContent:
        """Adapt pinned definitions to codegen without using the portable bundle size limit."""
        from .capabilities import for_type, verify_operations
        from .certified_types import TypeUnavailable

        material = self.model_validate(self).release.material
        protocol = for_type(material.certified_type)
        if protocol.export_blocker:
            raise TypeUnavailable(protocol.export_blocker)
        verify_operations(protocol, material.operations)
        return BundleContent(
            workflow=material.spec,
            operations=[material.operations[key] for key in sorted(material.operations)],
            certified_type=material.certified_type,
        )
