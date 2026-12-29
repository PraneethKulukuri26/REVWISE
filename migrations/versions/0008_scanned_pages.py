"""scanned pages"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

NAME = "ck_evidence_claims_extraction_method"


def upgrade() -> None:
    _allow("'CURATED', 'TABULAR', 'PATTERN', 'RECOGNISED'")


def downgrade() -> None:
    _allow("'CURATED', 'TABULAR', 'PATTERN'")


def _allow(methods: str) -> None:
    op.drop_constraint(op.f(NAME), "evidence_claims", type_="check")
    op.create_check_constraint(op.f(NAME), "evidence_claims", f"extraction_method IN ({methods})")
