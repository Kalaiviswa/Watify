"""What an API key may do.

Every data route declares the scope it needs with
`dependencies=[Depends(scope("groups:read"))]`. A route that declares none is
usable only from a browser login: a key is refused there (default deny), so a
new route can never be reached by a key by accident.

Scope "*" means any valid key (for example /api/whoami).
"""

from __future__ import annotations

from collections.abc import Callable

from starlette.requests import Request
from starlette.routing import Match

SCOPES: dict[str, str] = {
    "groups:read": "List and view groups (phone numbers are hidden unless contacts:read is also given)",
    "contacts:read": "See full phone numbers",
    "groups:write": "Create and rename groups",
    "groups:delete": "Delete groups",
    "contacts:write": "Add, change, remove and sync contacts",
    "send:create": "Ask to send a message to a group. It waits until you approve it on the website",
    "optout:write": "Add a number to the do-not-message list",
    "jobs:read": "List jobs and see delivery results",
    "jobs:cancel": "Cancel jobs created by the same key",
    "wa:read": "See the WhatsApp connection state",
    "wa:control": "Reconnect or disconnect the saved WhatsApp session, send a test to yourself",
}
# Scopes that cannot be granted yet.
NOT_YET: frozenset[str] = frozenset()
GRANTABLE = frozenset(SCOPES) - NOT_YET
DEFAULT_SCOPES = ("groups:read", "jobs:read", "wa:read")
ANY_KEY = "*"


def scope(name: str) -> Callable[[], None]:
    """A no-op dependency that records the scope a route needs."""

    def _declares_scope() -> None:
        return None

    _declares_scope.required_scope = name  # type: ignore[attr-defined]
    return _declares_scope


def route_scope(request: Request) -> tuple[bool, str | None]:
    """(route_found, scope_the_route_declares). A route with no declared scope
    returns (True, None): session only."""
    for route in request.app.routes:
        match, _ = route.matches(request.scope)
        if match == Match.FULL:
            for dep in getattr(route, "dependencies", []):
                name = getattr(dep.dependency, "required_scope", None)
                if name:
                    return True, name
            return True, None
    return False, None


def parse_scopes(raw: str) -> frozenset[str]:
    return frozenset(s for s in raw.split(",") if s)
