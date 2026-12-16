"""The broker's operation table (``06-SPECS.md`` 4.2, rule 1; 4.4).

The broker performs only operations in its table. The table holds the operations the type packs
and the built-in operations in this image ship, at their shipped digests, for every workspace.
An unknown operation, or one whose digest differs from every shipped version of it, is refused.
An operation whose effect is ``write`` cannot be registered in Release 1.

An operation that a workspace authored is in the table only for that workspace, and only once
``studio`` has checked that workspace's approval of it at that digest and added it with
``approve``: a definition that arrives with a call is never trusted by itself. The table forgets
it again with ``revoke``. Only the in-process form takes such approvals; the service has no
route for them, so it answers shipped operations only, and so does the production profile.
"""

import threading
from collections.abc import Iterable

from ..contracts import Operation, digest
from ..interfaces.broker import WRITE_EFFECT_REFUSED, Effect, OperationRef
from ..model_adapter import MODEL_CONNECTION


class WriteEffectRefused(ValueError):
    code = WRITE_EFFECT_REFUSED

    def __init__(self) -> None:
        super().__init__("An operation that writes cannot be registered in Release 1.")


def effect_of(operation: Operation) -> Effect:
    """Every Release 1 operation is a model call or a source read."""
    return "generate" if operation.connection == MODEL_CONNECTION else "read"


def reference(operation: Operation) -> OperationRef:
    return OperationRef(operation.id, digest(operation), effect_of(operation))


class OperationTable:
    def __init__(self, operations: Iterable[Operation] = (), *, workspace_operations: bool):
        self._shipped: dict[str, dict[str, Operation]] = {}
        self._approved: dict[tuple[str, str, str], Operation] = {}
        self._lock = threading.Lock()
        self.workspace_operations = workspace_operations
        for operation in operations:
            self.register(operation)

    def register(self, operation: Operation, effect: Effect | None = None) -> OperationRef:
        """Add a shipped operation, for every workspace."""
        ref = self._checked(operation, effect)
        self._shipped.setdefault(operation.id, {})[ref.digest] = operation
        return ref

    @staticmethod
    def _checked(operation: Operation, effect: Effect | None) -> OperationRef:
        ref = reference(operation)
        if effect == "write" or ref.effect == "write":
            raise WriteEffectRefused()
        if effect is not None and effect != ref.effect:
            raise ValueError("An operation's effect follows from its connection.")
        return ref

    def shipped(self, operation_id: str) -> bool:
        return operation_id in self._shipped

    def approve(self, workspace: str, operation: Operation) -> bool:
        """Add one workspace's approved operation, after ``studio`` has checked the approval.

        Refused, and nothing added, for a shipped ID, a ``write`` effect, or a table that takes
        no workspace operations (the production profile)."""
        ref = self._checked(operation, None)
        if not self.workspace_operations or self.shipped(operation.id) or not workspace:
            return False
        with self._lock:
            self._approved[(workspace, ref.id, ref.digest)] = operation
        return True

    def revoke(self, workspace: str, operation_id: str) -> None:
        with self._lock:
            for key in [k for k in self._approved if k[:2] == (workspace, operation_id)]:
                del self._approved[key]

    def resolve(self, ref: OperationRef, workspace: str) -> Operation | None:
        """The operation to perform, or ``None`` when the broker must refuse the call."""
        if ref.effect == "write":
            return None
        versions = self._shipped.get(ref.id)
        if versions is not None:
            # A shipped ID is answered only at a shipped digest, and only under the effect that
            # follows from its connection: a read named as a model call is not this operation.
            shipped = versions.get(ref.digest)
            return shipped if shipped is not None and reference(shipped) == ref else None
        with self._lock:
            approved = self._approved.get((workspace, ref.id, ref.digest))
        if approved is None or reference(approved) != ref:
            return None
        return approved


def shipped_operations() -> tuple[Operation, ...]:
    """The built-in operations and every operation of every type pack in this image."""
    from .. import finance_domain, fixtures, type_packs

    found: list[Operation] = [*fixtures.operations(), *finance_domain.business_operations()]
    for pack in type_packs.packs():
        found.extend(pack.operations)
    return tuple(found)


def shipped_table(*, workspace_operations: bool) -> OperationTable:
    return OperationTable(shipped_operations(), workspace_operations=workspace_operations)
