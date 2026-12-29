"""deliveries"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

OLD, NEW = "'IMPACT_REPORT', 'DEALER_NOTIFICATION'", "'IMPACT_REPORT', 'DEALER_NOTIFICATION', 'SLACK_MESSAGE'"


def _kinds(values: str) -> None:
    op.drop_constraint(op.f("ck_drafts_kind"), "drafts", type_="check")
    op.create_check_constraint(op.f("ck_drafts_kind"), "drafts", f"kind IN ({values})")


def upgrade() -> None:
    _kinds(NEW)
    op.create_table(
        "deliveries",
        sa.Column("draft_id", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("sent_by", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "state IN ('SENDING', 'SENT', 'FAILED', 'UNKNOWN')", name=op.f("ck_deliveries_state")
        ),
        sa.ForeignKeyConstraint(["sent_by"], ["users.id"], name=op.f("fk_deliveries_sent_by")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "draft_id"],
            ["drafts.tenant_id", "drafts.id"],
            name=op.f("fk_deliveries_tenant_id_draft_id"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f("fk_deliveries_tenant_id")),
        sa.PrimaryKeyConstraint("tenant_id", "id", name=op.f("pk_deliveries")),
        sa.UniqueConstraint("tenant_id", "draft_id", name=op.f("uq_deliveries_tenant_id_draft_id")),
    )
    op.execute("ALTER TABLE deliveries ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON deliveries TO revwise_app "
        "USING (tenant_id = current_setting('app.tenant_id', true)) "
        "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON deliveries TO revwise_app")


def downgrade() -> None:
    op.drop_table("deliveries")
    op.execute("DELETE FROM drafts WHERE kind = 'SLACK_MESSAGE'")
    _kinds(OLD)
