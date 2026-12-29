"""document intake"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


TENANT_TABLES = [
    "product_families", "documents", "document_versions", "extraction_runs", "document_pages",
    "evidence_claims", "parts", "part_revisions", "part_revision_supersessions", "bom_items",
    "change_notices", "serial_ranges", "change_notice_items", "machines", "procedures",
    "procedure_steps", "procedure_part_links", "memberships",
]  # fmt: skip


def _backfill() -> None:
    """Existing files were loaded before runs were recorded, so give each one a published run."""
    op.execute("UPDATE documents SET document_ref = id")
    op.execute(
        "UPDATE document_versions SET filename = regexp_replace(source_uri, '^.*/', ''), "
        "size_bytes = 0, declared = '{}'"
    )
    op.execute(
        "INSERT INTO extraction_runs (tenant_id, id, document_version_id, state, published, parser_version, "
        "extractor_version, attempts, stages, findings, part_references) "
        "SELECT tenant_id, 'run_' || id, id, 'READY', true, 'before-0003', 'before-0003', 1, '[]', '[]', '[]' "
        "FROM document_versions"
    )
    op.execute("UPDATE document_pages SET run_id = 'run_' || document_version_id")
    for table, column in (
        ("documents", "document_ref"),
        ("document_versions", "filename"),
        ("document_versions", "size_bytes"),
        ("document_versions", "declared"),
        ("document_pages", "run_id"),
    ):
        op.alter_column(table, column, nullable=False)


def _isolate_tenants() -> None:
    """The application role sees only rows of the tenant named in the app.tenant_id setting."""
    op.execute(
        "DO $$ BEGIN CREATE ROLE revwise_app NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    op.execute("GRANT revwise_app TO CURRENT_USER")
    for table, column in [("tenants", "id"), *((t, "tenant_id") for t in TENANT_TABLES)]:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} TO revwise_app "
            f"USING ({column} = current_setting('app.tenant_id', true)) "
            f"WITH CHECK ({column} = current_setting('app.tenant_id', true))"
        )
        op.execute(f"GRANT SELECT ON {table} TO revwise_app")
    op.execute("GRANT INSERT, UPDATE ON documents, document_versions, extraction_runs TO revwise_app")
    # Pages and claims can be added but never changed or removed.
    op.execute("GRANT INSERT ON document_pages, evidence_claims TO revwise_app")


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
    )
    op.create_table(
        "memberships",
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.CheckConstraint("role IN ('VIEWER', 'ENGINEER', 'ADMIN')", name=op.f("ck_memberships_role")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f("fk_memberships_tenant_id")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_memberships_user_id")),
        sa.PrimaryKeyConstraint("tenant_id", "id", name=op.f("pk_memberships")),
        sa.UniqueConstraint("tenant_id", "user_id", name=op.f("uq_memberships_tenant_id_user_id")),
    )
    op.create_table(
        "api_tokens",
        sa.Column("token_sha256", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("membership_id", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "membership_id"],
            ["memberships.tenant_id", "memberships.id"],
            name=op.f("fk_api_tokens_tenant_id_membership_id"),
        ),
        sa.PrimaryKeyConstraint("token_sha256", name=op.f("pk_api_tokens")),
    )
    op.create_table(
        "extraction_runs",
        sa.Column("document_version_id", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("published", sa.Boolean(), nullable=False),
        sa.Column("parser_version", sa.Text(), nullable=False),
        sa.Column("extractor_version", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("requested_by", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stages", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False),
        sa.Column("findings", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False),
        sa.Column(
            "part_references", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False
        ),
        sa.Column("comparison", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "state IN ('RECEIVED', 'READY', 'REVIEW_REQUIRED', 'PROCESSING_ERROR')",
            name=op.f("ck_extraction_runs_state"),
        ),
        sa.ForeignKeyConstraint(["requested_by"], ["users.id"], name=op.f("fk_extraction_runs_requested_by")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_version_id"],
            ["document_versions.tenant_id", "document_versions.id"],
            name=op.f("fk_extraction_runs_tenant_id_document_version_id"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f("fk_extraction_runs_tenant_id")),
        sa.PrimaryKeyConstraint("tenant_id", "id", name=op.f("pk_extraction_runs")),
    )
    op.create_index(
        "uq_extraction_runs_published",
        "extraction_runs",
        ["tenant_id", "document_version_id"],
        unique=True,
        postgresql_where=sa.text("published"),
    )
    op.create_index(
        "uq_extraction_runs_waiting",
        "extraction_runs",
        ["tenant_id", "document_version_id"],
        unique=True,
        postgresql_where=sa.text("state = 'RECEIVED'"),
    )
    op.add_column("document_pages", sa.Column("run_id", sa.Text(), nullable=True))
    op.add_column("document_pages", sa.Column("width", sa.Double(), nullable=True))
    op.add_column("document_pages", sa.Column("height", sa.Double(), nullable=True))
    op.add_column(
        "document_pages",
        sa.Column("rows", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
    )
    op.drop_constraint(
        op.f("uq_document_pages_tenant_id_document_version_id_number"), "document_pages", type_="unique"
    )
    op.create_unique_constraint(
        op.f("uq_document_pages_tenant_id_run_id_number"), "document_pages", ["tenant_id", "run_id", "number"]
    )
    op.create_foreign_key(
        op.f("fk_document_pages_tenant_id_run_id"),
        "document_pages",
        "extraction_runs",
        ["tenant_id", "run_id"],
        ["tenant_id", "id"],
    )
    op.add_column("document_versions", sa.Column("filename", sa.Text(), nullable=True))
    op.add_column("document_versions", sa.Column("size_bytes", sa.Integer(), nullable=True))
    op.add_column(
        "document_versions",
        sa.Column("declared", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
    )
    op.add_column("document_versions", sa.Column("uploaded_by", sa.Text(), nullable=True))
    op.add_column(
        "document_versions",
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.alter_column("document_versions", "document_id", existing_type=sa.TEXT(), nullable=True)
    op.alter_column("document_versions", "version_label", existing_type=sa.TEXT(), nullable=True)
    op.alter_column("document_versions", "status", existing_type=sa.TEXT(), nullable=True)
    op.alter_column("document_versions", "authority_class", existing_type=sa.TEXT(), nullable=True)
    op.drop_constraint(
        op.f("uq_document_versions_tenant_id_document_id_checksum_sha256"),
        "document_versions",
        type_="unique",
    )
    op.create_unique_constraint(
        op.f("uq_document_versions_tenant_id_checksum_sha256"),
        "document_versions",
        ["tenant_id", "checksum_sha256"],
    )
    op.create_foreign_key(
        op.f("fk_document_versions_uploaded_by"), "document_versions", "users", ["uploaded_by"], ["id"]
    )
    op.add_column("documents", sa.Column("document_ref", sa.Text(), nullable=True))
    op.create_unique_constraint(
        op.f("uq_documents_tenant_id_type_document_ref"), "documents", ["tenant_id", "type", "document_ref"]
    )

    _backfill()
    _isolate_tenants()


def downgrade() -> None:
    for table in ["tenants", *TENANT_TABLES]:
        op.execute(f"REVOKE ALL ON {table} FROM revwise_app")
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.drop_constraint(op.f("uq_documents_tenant_id_type_document_ref"), "documents", type_="unique")
    op.drop_column("documents", "document_ref")
    op.drop_constraint(op.f("fk_document_versions_uploaded_by"), "document_versions", type_="foreignkey")
    op.drop_constraint(
        op.f("uq_document_versions_tenant_id_checksum_sha256"), "document_versions", type_="unique"
    )
    op.create_unique_constraint(
        op.f("uq_document_versions_tenant_id_document_id_checksum_sha256"),
        "document_versions",
        ["tenant_id", "document_id", "checksum_sha256"],
        postgresql_nulls_not_distinct=False,
    )
    op.alter_column("document_versions", "authority_class", existing_type=sa.TEXT(), nullable=False)
    op.alter_column("document_versions", "status", existing_type=sa.TEXT(), nullable=False)
    op.alter_column("document_versions", "version_label", existing_type=sa.TEXT(), nullable=False)
    op.alter_column("document_versions", "document_id", existing_type=sa.TEXT(), nullable=False)
    op.drop_column("document_versions", "created_at")
    op.drop_column("document_versions", "uploaded_by")
    op.drop_column("document_versions", "declared")
    op.drop_column("document_versions", "size_bytes")
    op.drop_column("document_versions", "filename")
    op.drop_constraint(op.f("fk_document_pages_tenant_id_run_id"), "document_pages", type_="foreignkey")
    op.drop_constraint(op.f("uq_document_pages_tenant_id_run_id_number"), "document_pages", type_="unique")
    op.create_unique_constraint(
        op.f("uq_document_pages_tenant_id_document_version_id_number"),
        "document_pages",
        ["tenant_id", "document_version_id", "number"],
        postgresql_nulls_not_distinct=False,
    )
    op.drop_column("document_pages", "rows")
    op.drop_column("document_pages", "height")
    op.drop_column("document_pages", "width")
    op.drop_column("document_pages", "run_id")
    op.drop_index(
        "uq_extraction_runs_waiting",
        table_name="extraction_runs",
        postgresql_where=sa.text("state = 'RECEIVED'"),
    )
    op.drop_index(
        "uq_extraction_runs_published", table_name="extraction_runs", postgresql_where=sa.text("published")
    )
    op.drop_table("extraction_runs")
    op.drop_table("api_tokens")
    op.drop_table("memberships")
    op.drop_table("users")
