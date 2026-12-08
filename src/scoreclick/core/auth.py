"""Tenant-scoped actor authorization and role enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from scoreclick.core.domain import APPROVAL_AND_RELEASE_ROLES, Role
from scoreclick.core.errors import Denied

PRIVILEGED_ACTIONS = frozenset({"approve", "release", "amend"})

_ROLE_CAPABILITIES: dict[Role, frozenset[Role]] = {
    Role.OWNER: frozenset({Role.OWNER, Role.TUTOR, Role.REVIEWER, Role.OPERATOR}),
    Role.TUTOR: frozenset({Role.TUTOR, Role.REVIEWER, Role.OPERATOR}),
    Role.REVIEWER: frozenset({Role.REVIEWER}),
    Role.OPERATOR: frozenset({Role.OPERATOR}),
    Role.STUDENT: frozenset({Role.STUDENT}),
}


@dataclass(frozen=True, slots=True)
class Membership:
    """A user's membership inside a specific coaching centre."""

    centre_id: str
    role: Role
    active: bool = True


@dataclass(frozen=True, slots=True)
class Actor:
    """Authenticated caller identity and centre memberships."""

    actor_id: str
    memberships: tuple[Membership, ...] = ()
    active: bool = True


@dataclass(frozen=True, slots=True)
class Scope:
    """Verified tenant and role context required by services and blob storage."""

    actor_id: str
    centre_id: str
    granted_role: Role
    required_role: Role


MembershipLookup = Callable[[str, str], Membership | None]


def _parse_role(role: Role | str) -> Role:
    if isinstance(role, Role):
        return role
    try:
        return Role(role.strip().lower())
    except ValueError as exc:
        raise Denied(f"Unknown role: {role!r}") from exc


def scope_actor(
    actor: Actor | None,
    centre_id: str,
    role: Role | str,
    *,
    action: str | None = None,
    membership_lookup: MembershipLookup | None = None,
) -> Scope:
    """Verify active centre membership and role authorization before lookup or mutation."""
    if actor is None or not actor.actor_id.strip():
        raise Denied("Actor identity is required")
    if not actor.active:
        raise Denied("Actor account is inactive")

    normalized_centre = centre_id.strip()
    if not normalized_centre:
        raise Denied("Centre ID is required for tenant scoping")

    required_role = _parse_role(role)

    if action and action.strip().lower() in PRIVILEGED_ACTIONS:
        if required_role not in APPROVAL_AND_RELEASE_ROLES:
            raise Denied("Approve and release actions require owner or tutor role")

    membership: Membership | None = None
    if membership_lookup is not None:
        membership = membership_lookup(actor.actor_id, normalized_centre)
    else:
        for item in actor.memberships:
            if item.centre_id == normalized_centre:
                membership = item
                break

    if membership is None or not membership.active:
        raise Denied(f"Actor has no active membership in centre '{normalized_centre}'")

    granted_role = _parse_role(membership.role)

    if action and action.strip().lower() in PRIVILEGED_ACTIONS:
        if granted_role not in APPROVAL_AND_RELEASE_ROLES:
            raise Denied("Only owner or tutor can approve or release")

    if required_role not in _ROLE_CAPABILITIES.get(granted_role, frozenset()):
        raise Denied(
            f"Role '{granted_role.value}' does not satisfy required role '{required_role.value}'"
        )

    return Scope(
        actor_id=actor.actor_id,
        centre_id=normalized_centre,
        granted_role=granted_role,
        required_role=required_role,
    )
