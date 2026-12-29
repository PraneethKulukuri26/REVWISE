"""See who has access, and take it away.

uv run python -m packages.domain.tokens list
uv run python -m packages.domain.tokens revoke MEMBERSHIP_ID

A revoked token stops working with the next request. New ones are made with packages.domain.create_token.
"""

import argparse
import sys
from datetime import UTC, datetime

from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

from packages.config import database_url
from packages.domain import models as m


def listing(session: Session, now: datetime) -> list[tuple[str, str, str, str, str]]:
    rows = session.execute(
        select(m.Membership, m.User.display_name, m.ApiToken.expires_at, m.ApiToken.revoked_at)
        .join(m.User, m.User.id == m.Membership.user_id)
        .join(
            m.ApiToken,
            (m.ApiToken.tenant_id == m.Membership.tenant_id) & (m.ApiToken.membership_id == m.Membership.id),
        )
        .order_by(m.Membership.tenant_id, m.ApiToken.expires_at)
    )
    return [
        (member.id, member.tenant_id, member.role, name,
         "revoked" if revoked else "expired" if expires <= now else f"valid until {expires:%Y-%m-%d}")
        for member, name, expires, revoked in rows
    ]  # fmt: skip


def revoke(session: Session, membership_id: str, now: datetime) -> int:
    return session.execute(
        update(m.ApiToken)
        .where(m.ApiToken.membership_id == membership_id, m.ApiToken.revoked_at.is_(None))
        .values(revoked_at=now)
    ).rowcount


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    actions.add_parser("revoke").add_argument("membership_id")
    args = parser.parse_args()
    now = datetime.now(UTC)
    with Session(create_engine(database_url())) as session, session.begin():
        if args.action == "list":
            for row in listing(session, now):
                print("  ".join(row))
        elif not revoke(session, args.membership_id, now):
            sys.exit("No valid token was found for this id.")
        else:
            print("Revoked.")


if __name__ == "__main__":
    main()
