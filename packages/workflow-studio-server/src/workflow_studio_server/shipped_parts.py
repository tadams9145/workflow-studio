"""Shipped parts outside local mode (`06-SPECS.md` section 3.4; principle 5).

When a deployment brings a type pack, its operations and rule versions are registered under the
deployment's own identity, and each waits for a release owner to approve it in the Studio. No
fixture person is created and nothing is approved automatically. A workflow that uses an
unapproved part is refused, as it is everywhere.

The deployment's identity is a system caller. Its name is not an object ID, so no token can
name it, and its stored rights are switched off again in the transaction that used them.
"""

from typing import TYPE_CHECKING

from . import authority, custom_logic, finance, type_packs
from .contracts import Denied, digest

if TYPE_CHECKING:
    from .runtime import WorkflowRuntime

DEPLOYMENT = "deployment"
_RIGHTS = ["author", "author_rule", "read"]


def register_pending(service: "WorkflowRuntime", team: str) -> None:
    """Register every shipped part not yet registered. Approved parts stay approved."""
    with finance.transaction(service):
        _deployment_rights(service, team, enabled=True)
        for pack in type_packs.packs():
            for operation in pack.operations:
                record = service.get("operation", operation.id, team, required=False)
                if record is None:
                    # Built-in operations too, which no caller may register: each is a draft
                    # that a release owner approves.
                    service.register(team, operation, actor=DEPLOYMENT, shipped=True)
                elif digest(record["operation"]) != digest(operation):
                    raise Denied(
                        "operation_exists", "The workspace contains a different operation.", 409
                    )
            for rule in pack.rules:
                custom_logic.install_version(
                    service, team, rule, author=DEPLOYMENT, approver=None, actor_kind="system"
                )
        _deployment_rights(service, team, enabled=False)


def _deployment_rights(service: "WorkflowRuntime", team: str, *, enabled: bool) -> None:
    body = {"enabled": enabled, "permissions": _RIGHTS}
    if service.get("principal", DEPLOYMENT, team, required=False) != body:
        authority.record(
            service,
            team,
            DEPLOYMENT,
            "deployment_rights",
            "principal",
            DEPLOYMENT,
            body,
            actor_kind="system",
        )
