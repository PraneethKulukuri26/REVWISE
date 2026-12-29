"""review assignee"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("review_cases", sa.Column("assignee_id", sa.Text(), nullable=True))
    op.create_foreign_key(
        op.f("fk_review_cases_assignee_id"), "review_cases", "users", ["assignee_id"], ["id"]
    )


def downgrade() -> None:
    op.drop_column("review_cases", "assignee_id")
