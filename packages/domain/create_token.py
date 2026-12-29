"""Create a demo user with an access token for one tenant.

uv run python -m packages.domain.create_token --tenant tn_sandbox --role ENGINEER --name "Demo engineer"
"""

import argparse
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from packages.config import database_url
from packages.contracts.enums import Role
from packages.domain import models as m


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_token(session: Session, tenant_id: str, role: Role, name: str, days: int = 30) -> str:
    """Returns the token. It cannot be shown again."""
    token, user_id, membership_id = (
        f"rw_{secrets.token_urlsafe(32)}",
        f"usr_{uuid4().hex}",
        f"mb_{uuid4().hex}",
    )
    session.add(m.User(id=user_id, display_name=name, status="ACTIVE"))
    session.flush()
    session.add(
        m.Membership(tenant_id=tenant_id, id=membership_id, user_id=user_id, role=role, status="ACTIVE")
    )
    session.flush()
    session.add(
        m.ApiToken(
            token_sha256=token_hash(token),
            tenant_id=tenant_id,
            membership_id=membership_id,
            expires_at=datetime.now(UTC) + timedelta(days=days),
        )
    )
    return token


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--role", type=Role, choices=list(Role), default=Role.ENGINEER)
    parser.add_argument("--name", default="Demo user")
    parser.add_argument("--days", type=int, default=30)
    args = parser.parse_args()
    with Session(create_engine(database_url())) as session, session.begin():
        if session.get(m.Tenant, args.tenant) is None:
            raise SystemExit(f"No tenant {args.tenant!r}. Run packages.domain.seed_demo first.")
        token = create_token(session, args.tenant, args.role, args.name, args.days)
    print(token)


if __name__ == "__main__":
    main()
