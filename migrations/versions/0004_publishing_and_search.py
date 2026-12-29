"""publishing and search"""

import pgvector.sqlalchemy
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


RECORDS = (
    "parts, part_revisions, part_revision_supersessions, bom_items, change_notices, serial_ranges, "
    "change_notice_items, machines, procedures, procedure_steps, procedure_part_links"
)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "audit_events",
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("subject_id", sa.Text(), nullable=False),
        sa.Column("detail", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"], name=op.f("fk_audit_events_actor_id")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f("fk_audit_events_tenant_id")),
        sa.PrimaryKeyConstraint("tenant_id", "id", name=op.f("pk_audit_events")),
    )
    op.create_index(
        op.f("ix_audit_events_tenant_id_subject_id_created_at"),
        "audit_events",
        ["tenant_id", "subject_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "evidence_chunks",
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("page_id", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("locator", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("search_text", sa.Text(), nullable=False),
        sa.Column("identifiers", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("evidence_ids", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column(
            "search_vector",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('english'::regconfig, search_text)", persisted=True),
            nullable=False,
        ),
        sa.Column("embedding", pgvector.sqlalchemy.vector.VECTOR(dim=384), nullable=True),
        sa.Column("embedding_model", sa.Text(), nullable=True),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "page_id"],
            ["document_pages.tenant_id", "document_pages.id"],
            name=op.f("fk_evidence_chunks_tenant_id_page_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["extraction_runs.tenant_id", "extraction_runs.id"],
            name=op.f("fk_evidence_chunks_tenant_id_run_id"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f("fk_evidence_chunks_tenant_id")),
        sa.PrimaryKeyConstraint("tenant_id", "id", name=op.f("pk_evidence_chunks")),
    )
    op.create_index(
        "ix_evidence_chunks_identifiers",
        "evidence_chunks",
        ["identifiers"],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(
        "ix_evidence_chunks_search_vector",
        "evidence_chunks",
        ["search_vector"],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(
        op.f("ix_evidence_chunks_tenant_id_run_id"), "evidence_chunks", ["tenant_id", "run_id"], unique=False
    )
    op.add_column("document_versions", sa.Column("product_family", sa.Text(), nullable=True))

    for table in ("evidence_chunks", "audit_events"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} TO revwise_app "
            "USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )
    # Records and passages are rebuilt from claims, so they may be deleted. Audit events may not.
    op.execute(f"GRANT INSERT, DELETE ON {RECORDS} TO revwise_app")
    op.execute("GRANT SELECT, INSERT, DELETE ON evidence_chunks TO revwise_app")
    op.execute("GRANT SELECT, INSERT ON audit_events TO revwise_app")


def downgrade() -> None:
    op.execute(f"REVOKE INSERT, DELETE ON {RECORDS} FROM revwise_app")
    op.drop_column("document_versions", "product_family")
    op.drop_index(op.f("ix_evidence_chunks_tenant_id_run_id"), table_name="evidence_chunks")
    op.drop_index("ix_evidence_chunks_search_vector", table_name="evidence_chunks", postgresql_using="gin")
    op.drop_index("ix_evidence_chunks_identifiers", table_name="evidence_chunks", postgresql_using="gin")
    op.drop_table("evidence_chunks")
    op.drop_index(op.f("ix_audit_events_tenant_id_subject_id_created_at"), table_name="audit_events")
    op.drop_table("audit_events")
    op.execute("DROP EXTENSION vector")
