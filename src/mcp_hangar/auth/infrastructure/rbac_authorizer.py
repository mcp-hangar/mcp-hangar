"""RBAC (Role-Based Access Control) authorization implementation.

Provides authorizer and in-memory role store for role-based access control.
"""

import threading
from collections.abc import Iterable
from typing import Any

import structlog

from mcp_hangar.auth.roles import BUILTIN_ROLES
from mcp_hangar.domain.contracts.authorization import (
    AuthorizationRequest,
    AuthorizationResult,
    IAuthorizer,
    IRoleStore,
    assigner_rank,
    validate_role_scope,
)
from mcp_hangar.domain.value_objects import Permission, Principal, Role

logger = structlog.get_logger(__name__)


class RBACAuthorizer(IAuthorizer):
    """Role-Based Access Control authorizer.

    Checks authorization based on:
    1. System principal - always allowed
    2. Direct role assignments to principal
    3. Role assignments to principal's groups

    Multiple scopes are supported (global, tenant, namespace).
    """

    def __init__(self, role_store: IRoleStore):
        """Initialize the RBAC authorizer.

        Args:
            role_store: Storage backend for roles and assignments.
        """
        self._role_store = role_store

    def authorize(self, request: AuthorizationRequest) -> AuthorizationResult:
        """Check if principal is authorized for the action.

        Args:
            request: Authorization request with principal, action, and resource.

        Returns:
            AuthorizationResult with allowed status and reason.
        """
        principal = request.principal
        bindings = [] if principal.is_system() else self._collect_roles(principal)
        result = self._decide(principal, bindings, request.resource_type, request.action, request.resource_id)

        if result.allowed:
            logger.debug(
                "authorization_granted_system" if principal.is_system() else "authorization_granted",
                principal_id=principal.id.value,
                role=result.matched_role,
                grant_scope=result.grant_scope,
                action=request.action,
                resource_type=request.resource_type,
                resource_id=request.resource_id,
            )
            return result

        logger.warning(
            "authorization_denied",
            principal_id=principal.id.value,
            action=request.action,
            resource_type=request.resource_type,
            resource_id=request.resource_id,
            roles_checked=[role.name for _scope, role in bindings],
        )
        return result

    def decide_quietly(
        self,
        principal: Principal,
        permissions: Iterable[tuple[str, str]],
        resource_id: str,
    ) -> dict[tuple[str, str], AuthorizationResult]:
        """What :meth:`authorize` would answer for each ``(resource_type, action)``, recording nothing.

        For a question that is not an access attempt: which of these may the
        principal do (the management tools a caller is shown, #2345). The roles
        are collected once rather than once per permission, and nothing is
        logged, because a permission the caller lacks is the expected answer
        here, not a refusal. Each answer comes from the same decision step
        :meth:`authorize` takes, scope included, so the two cannot disagree.
        """
        bindings = [] if principal.is_system() else self._collect_roles(principal)
        return {
            (resource_type, action): self._decide(principal, bindings, resource_type, action, resource_id)
            for resource_type, action in permissions
        }

    def _decide(
        self,
        principal: Principal,
        bindings: list[tuple[str, Role]],
        resource_type: str,
        action: str,
        resource_id: str,
    ) -> AuthorizationResult:
        """The decision on *bindings*, side-effect free.

        The system principal is allowed everything, fleet-wide. Otherwise the
        first binding whose role holds the permission decides, and bindings come
        global first, so a permission held both fleet-wide and within the tenant
        is reported at the wider scope.
        """
        if principal.is_system():
            return AuthorizationResult.allow(reason="system_principal", scope="global")

        for scope, role in bindings:
            if role.has_permission(resource_type, action, resource_id):
                # The scope travels with the decision. A tenant binding is a
                # grant within that tenant, and only the caller knows whether
                # what it guards is tenant data or the whole fleet.
                return AuthorizationResult.allow(
                    reason=f"granted_by_role:{role.name}",
                    permission=self._find_matching_permission(role, resource_type, action, resource_id),
                    role=role.name,
                    scope=scope,
                )
        return AuthorizationResult.deny(reason="no_matching_permission")

    def role_bindings(self, principal: Principal) -> list[tuple[str, Role]]:
        """The ``(scope, role)`` bindings :meth:`authorize` decides *principal* on.

        Public so a caller can be shown the roles it is judged by (``hangar_whoami``,
        #1363) from this lookup rather than from a second one that could drift.
        """
        return self._collect_roles(principal)

    def _collect_roles(self, principal: Principal) -> list[tuple[str, Role]]:
        """Collect every role binding that applies to a principal, with its scope.

        Includes, in this order:
        - Direct role assignments (global scope)
        - Group-based role assignments (global scope)
        - Tenant-scoped assignments if principal has tenant_id, direct then group

        The scope is kept rather than flattened away. A role bound at
        ``tenant:<id>`` grants its permissions within that tenant only, and
        every caller that authorizes against ``resource_id="*"`` needs to know
        which kind of grant it got.

        Args:
            principal: The principal to collect roles for.

        Returns:
            ``(scope, role)`` pairs, global bindings first.
        """
        bindings: list[tuple[str, Role]] = []

        # Direct assignments - global scope only
        for role in self._role_store.get_roles_for_principal(principal.id.value, scope="global"):
            bindings.append(("global", role))

        # Group-based assignments - global scope only
        for group in principal.groups:
            for role in self._role_store.get_roles_for_principal(f"group:{group}", scope="global"):
                bindings.append(("global", role))

        # Tenant-scoped assignments (only if principal has tenant_id)
        if principal.tenant_id:
            tenant_scope = f"tenant:{principal.tenant_id}"
            # Direct tenant-scoped roles
            for role in self._role_store.get_roles_for_principal(principal.id.value, scope=tenant_scope):
                bindings.append((tenant_scope, role))
            # Group-based tenant-scoped roles
            for group in principal.groups:
                for role in self._role_store.get_roles_for_principal(f"group:{group}", scope=tenant_scope):
                    bindings.append((tenant_scope, role))

        return bindings

    def _find_matching_permission(
        self,
        role: Role,
        resource_type: str,
        action: str,
        resource_id: str,
    ) -> Permission | None:
        """Find the specific permission that matched.

        Args:
            role: Role to search.
            resource_type: Resource type to match.
            action: Action to match.
            resource_id: Resource ID to match.

        Returns:
            The matching Permission, or None if not found.
        """
        for permission in role.permissions:
            if permission.matches(resource_type, action, resource_id):
                return permission
        return None


class InMemoryRoleStore(IRoleStore):
    """In-memory role store for development/testing.

    WARNING: Data is lost on restart. Use a persistent store
    for production.

    This implementation is thread-safe using a reentrant lock.
    """

    def __init__(self) -> None:
        """Initialize with built-in roles."""
        self._lock = threading.RLock()
        # role_name -> Role
        self._roles: dict[str, Role] = dict(BUILTIN_ROLES)
        # principal_id -> scope -> set of role names
        self._assignments: dict[str, dict[str, set[str]]] = {}
        # (principal_id, scope, role_name) -> who the assignment is recorded against
        self._assigned_by: dict[tuple[str, str, str], str | None] = {}

    def get_role(self, role_name: str) -> Role | None:
        """Get role by name.

        Args:
            role_name: Name of the role to retrieve.

        Returns:
            Role if found, None otherwise.
        """
        with self._lock:
            return self._roles.get(role_name)

    def add_role(self, role: Role) -> None:
        """Add a custom role.

        Args:
            role: Role to add.
        """
        with self._lock:
            self._roles[role.name] = role
            logger.info("role_added", role_name=role.name)

    def get_roles_for_principal(
        self,
        principal_id: str,
        scope: str = "*",
    ) -> list[Role]:
        """Get all roles assigned to a principal.

        Args:
            principal_id: ID of the principal.
            scope: Filter by scope ('*' for all, 'global' for global only,
                   'tenant:X' for that specific scope only, etc.).

        Returns:
            List of roles assigned to the principal for the specified scope.

        Note:
            When scope is specific (not '*'), only roles in that exact scope
            are returned. The caller is responsible for aggregating roles
            from multiple scopes if needed.
        """
        with self._lock:
            if principal_id not in self._assignments:
                return []

            principal_assignments = self._assignments[principal_id]
            role_names: set[str] = set()

            if scope == "*":
                # All scopes
                for scope_roles in principal_assignments.values():
                    role_names.update(scope_roles)
            else:
                # Specific scope only - no automatic global inclusion
                role_names.update(principal_assignments.get(scope, set()))

            # Convert role names to Role objects
            return [self._roles[name] for name in role_names if name in self._roles]

    def list_principals(self) -> list[dict[str, Any]]:
        """List principals with at least one assignment."""
        with self._lock:
            out = []
            for principal_id in sorted(self._assignments):
                names = sorted(
                    {name for scope_roles in self._assignments[principal_id].values() for name in scope_roles}
                )
                if names:
                    out.append({"principal_id": principal_id, "roles": names})
            return out

    def list_role_assignments(self) -> list[dict[str, Any]]:
        """List every assignment with who it is recorded against."""
        with self._lock:
            return [
                {"principal_id": p, "role_name": r, "scope": sc, "assigned_by": self._assigned_by.get((p, sc, r))}
                for p, r, sc in sorted(
                    (p, r, sc) for p, scopes in self._assignments.items() for sc, names in scopes.items() for r in names
                )
            ]

    def assign_role(
        self,
        principal_id: str,
        role_name: str,
        scope: str = "global",
        assigned_by: str | None = None,
    ) -> None:
        """Assign a role to a principal.

        Args:
            principal_id: ID of the principal receiving the role.
            role_name: Name of the role to assign.
            scope: Scope of the assignment.
            assigned_by: Principal making the assignment.

        Raises:
            ValueError: If role_name doesn't exist.
        """
        validate_role_scope(scope)
        with self._lock:
            if role_name not in self._roles:
                raise ValueError(f"Unknown role: {role_name}")

            if principal_id not in self._assignments:
                self._assignments[principal_id] = {}

            if scope not in self._assignments[principal_id]:
                self._assignments[principal_id][scope] = set()

            key = (principal_id, scope, role_name)
            held = self._assignments[principal_id][scope]
            if role_name not in held or assigner_rank(assigned_by) > assigner_rank(self._assigned_by.get(key)):
                self._assigned_by[key] = assigned_by
            held.add(role_name)

            logger.info(
                "role_assigned",
                principal_id=principal_id,
                role_name=role_name,
                scope=scope,
                assigned_by=assigned_by,
            )

    def revoke_role(
        self,
        principal_id: str,
        role_name: str,
        scope: str = "global",
        revoked_by: str | None = None,
    ) -> None:
        """Revoke a role from a principal.

        Args:
            principal_id: ID of the principal losing the role.
            role_name: Name of the role to revoke.
            scope: Scope from which to revoke.
            revoked_by: Principal making the revocation.
        """
        with self._lock:
            if principal_id in self._assignments:
                if scope in self._assignments[principal_id]:
                    self._assignments[principal_id][scope].discard(role_name)
                    self._assigned_by.pop((principal_id, scope, role_name), None)
                    logger.info(
                        "role_revoked",
                        principal_id=principal_id,
                        role_name=role_name,
                        scope=scope,
                        revoked_by=revoked_by,
                    )

    def list_all_roles(self) -> list[Role]:
        """List all non-builtin roles."""
        from mcp_hangar.auth.roles import BUILTIN_ROLES

        with self._lock:
            return [role for name, role in self._roles.items() if name not in BUILTIN_ROLES]

    def delete_role(self, role_name: str) -> None:
        """Delete a custom role and its assignments."""
        from mcp_hangar.auth.roles import BUILTIN_ROLES
        from mcp_hangar.domain.exceptions import CannotModifyBuiltinRoleError, RoleNotFoundError

        with self._lock:
            if role_name in BUILTIN_ROLES:
                raise CannotModifyBuiltinRoleError(role_name)
            if role_name not in self._roles:
                raise RoleNotFoundError(role_name)
            del self._roles[role_name]
            # Remove all assignments to this role
            for principal_id, scope_map in list(self._assignments.items()):
                for scope, role_set in list(scope_map.items()):
                    role_set.discard(role_name)
        logger.info("role_deleted", role_name=role_name)

    def update_role(
        self,
        role_name: str,
        permissions: list[Permission],
        description: str | None,
    ) -> Role:
        """Update a custom role's permissions and description."""
        from mcp_hangar.auth.roles import BUILTIN_ROLES
        from mcp_hangar.domain.exceptions import CannotModifyBuiltinRoleError, RoleNotFoundError

        with self._lock:
            if role_name in BUILTIN_ROLES:
                raise CannotModifyBuiltinRoleError(role_name)
            if role_name not in self._roles:
                raise RoleNotFoundError(role_name)
            updated = Role(
                name=role_name,
                description=description or "",
                permissions=frozenset(permissions),
            )
            self._roles[role_name] = updated
        logger.info("role_updated", role_name=role_name)
        return updated

    def list_assignments(self, principal_id: str) -> dict[str, list[str]]:
        """List all role assignments for a principal.

        Args:
            principal_id: ID of the principal.

        Returns:
            Dict of scope -> list of role names.
        """
        with self._lock:
            if principal_id not in self._assignments:
                return {}

            return {scope: list(roles) for scope, roles in self._assignments[principal_id].items()}

    def clear_assignments(self, principal_id: str) -> None:
        """Clear all role assignments for a principal.

        Args:
            principal_id: ID of the principal.
        """
        with self._lock:
            if principal_id in self._assignments:
                del self._assignments[principal_id]
                logger.info("assignments_cleared", principal_id=principal_id)
