"""What each route declares (`06-SPECS.md` section 3.1), read through the shared contract.

Every route passes `declare(...)` as its `openapi_extra`; `required(route)` reads it back and
fails closed for a route that declares nothing or an unknown value. The values and the gate's
two decisions, `admits_without_sign_in` and `allows`, are `workflow_studio_server.interfaces.access`.
"""

from collections.abc import Mapping
from typing import Any

from starlette.routing import BaseRoute

from .interfaces import access
from .interfaces.access import (
    PUBLIC,
    PUBLIC_ASSET,
    SIGNED_IN,
    admits_without_sign_in,
    allows,
    declared_right,
    route_right,
)

FINANCE_ASSIGN = "finance_assign"
# Routes the framework itself adds, which cannot carry a declaration of their own. The API
# reference is read like any other API document: every gate requires a role for it.
FRAMEWORK_ROUTES: Mapping[str, access.Declaration] = {"/api/openapi.json": "read"}

declare = route_right


def declared(openapi_extra: Mapping[str, Any] | None) -> str:
    """What a route's definition declares. Raises LookupError if it declared nothing."""
    return declared_right(openapi_extra)


def required(route: BaseRoute) -> str:
    """What a matched route needs. A route with no declaration raises LookupError."""
    path: object = getattr(route, "path", None)
    extra: Mapping[str, Any] | None = getattr(route, "openapi_extra", None)
    if extra is None and isinstance(path, str) and path in FRAMEWORK_ROUTES:
        return FRAMEWORK_ROUTES[path]
    return declared(extra)


__all__ = [
    "PUBLIC",
    "PUBLIC_ASSET",
    "SIGNED_IN",
    "FINANCE_ASSIGN",
    "FRAMEWORK_ROUTES",
    "admits_without_sign_in",
    "allows",
    "declare",
    "declared",
    "required",
]
