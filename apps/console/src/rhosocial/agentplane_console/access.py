# apps/console/src/rhosocial/agentplane_console/access.py

"""Who may do what in the console, as one policy object.

A token answers the question in two vocabularies: the scopes Keycloak issues to
the console's clients, and the realm role that marks an operator. Both are read
here and nowhere else, so a page asks ``can(principal, ...)`` instead of
repeating the claim shape.

The policy is deliberately closed: a permission the console does not know is not
granted, and an administrator (scope or realm role) holds the whole set.
"""

from __future__ import annotations

from typing import Any

from rhosocial.agentplane.security.base import Principal


class ConsolePermissions:
    """The console's permissions, one per page family and one per write.

    They are also the scopes a machine client receives from Keycloak; the REST
    routes check exactly these names.
    """

    APPS_READ = "console.apps:read"
    USERS_READ = "console.users:read"
    USERS_WRITE = "console.users:write"
    ROLES_READ = "console.roles:read"
    GROUPS_READ = "console.groups:read"
    GROUPS_WRITE = "console.groups:write"
    AUDIT_READ = "console.audit:read"
    #: The service token a business app reads the directory snapshot with.
    #: Not a page permission: it is what the control plane issues to machines.
    DIRECTORY_READ = "directory:read"
    ADMIN = "console.admin:admin"

    #: Every permission a principal can hold. An administrator holds all of them.
    ALL = frozenset(
        {
            APPS_READ,
            USERS_READ,
            USERS_WRITE,
            ROLES_READ,
            GROUPS_READ,
            GROUPS_WRITE,
            AUDIT_READ,
            DIRECTORY_READ,
            ADMIN,
        }
    )


class AccessPolicy:
    """Decide what a principal may do, from its scopes and its realm roles."""

    def __init__(self, *, admin_scope: str = "", admin_role: str = "") -> None:
        self._admin_scope = admin_scope
        self._admin_role = admin_role

    def is_admin(self, principal: Principal | None) -> bool:
        """An administrator carries the admin scope or the admin realm role."""
        if principal is None:
            return False
        if self._admin_scope and self._admin_scope in principal.scopes:
            return True
        claims = dict(getattr(principal, "claims", None) or {})
        roles = (claims.get("realm_access") or {}).get("roles") or ()
        return bool(self._admin_role) and self._admin_role in roles

    def permissions(self, principal: Principal | None) -> frozenset[str]:
        """The console permissions this principal holds."""
        if principal is None:
            return frozenset()
        if self.is_admin(principal):
            return ConsolePermissions.ALL
        return frozenset(principal.scopes) & ConsolePermissions.ALL

    def can(self, principal: Principal | None, permission: str) -> bool:
        """Whether *principal* holds *permission*."""
        return permission in self.permissions(principal)

    def detail(self, principal: Principal | None) -> dict[str, Any]:
        """What a template needs: the set and whether writes are allowed."""
        permissions = self.permissions(principal)
        return {
            "permissions": permissions,
            "can_write": ConsolePermissions.USERS_WRITE in permissions,
        }
