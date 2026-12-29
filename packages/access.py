"""Who is calling, for which tenant, and what they may do. Shared by the API, the MCP server and the agent."""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from packages.contracts.enums import Role
from packages.domain import models as m
from packages.domain.create_token import token_hash

_VIEW = frozenset(
    {
        "documents:read", "investigation:read", "parts:read", "applicability:read", "procedures:read",
        "conflicts:read", "reviews:read", "evaluations:read",
    }
)  # fmt: skip
_WORK = _VIEW | {
    "documents:write", "documents:reprocess", "investigations:create", "reports:create", "reviews:create",
    "discrepancies:plan",
}  # fmt: skip
_DECIDE = _WORK | {"documents:publish", "reviews:decide", "comms:draft", "comms:send", "evaluations:run"}
PERMISSIONS = {Role.VIEWER: _VIEW, Role.ENGINEER: _WORK, Role.ADMIN: _DECIDE}


@dataclass(frozen=True)
class Caller:
    user_id: str
    tenant_id: str
    role: Role

    def may(self, permission: str) -> bool:
        return permission in PERMISSIONS[self.role]


def _callers():
    return (
        select(m.Membership.user_id, m.Membership.tenant_id, m.Membership.role)
        .join(m.User, m.User.id == m.Membership.user_id)
        .join(m.Tenant, m.Tenant.id == m.Membership.tenant_id)
        .where(m.Membership.status == "ACTIVE", m.User.status == "ACTIVE", m.Tenant.status == "ACTIVE")
    )


def caller_for_token(engine: Engine, token: str) -> Caller | None:
    query = _callers().join(
        m.ApiToken,
        (m.ApiToken.tenant_id == m.Membership.tenant_id) & (m.ApiToken.membership_id == m.Membership.id),
    )
    query = query.where(
        m.ApiToken.token_sha256 == token_hash(token),
        m.ApiToken.expires_at > datetime.now(UTC),
        m.ApiToken.revoked_at.is_(None),
    )
    with Session(engine) as session:
        row = session.execute(query).one_or_none()
    return Caller(row.user_id, row.tenant_id, Role(row.role)) if row else None


def caller_for_user(engine: Engine, tenant_id: str, user_id: str) -> Caller | None:
    """The rights a user has now, for work that was queued earlier."""
    query = _callers().where(m.Membership.tenant_id == tenant_id, m.Membership.user_id == user_id)
    with Session(engine) as session:
        row = session.execute(query).one_or_none()
    return Caller(row.user_id, row.tenant_id, Role(row.role)) if row else None
