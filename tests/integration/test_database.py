"""Migrations, seeding and tenant isolation against real Postgres, in a throwaway database."""

from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, func, inspect, select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session, aliased

from packages.domain import models as m
from packages.domain.corpus import Corpus
from packages.domain.db import tenant_session
from packages.domain.facts_loader import facts_from_records, load_facts
from packages.domain.seed_demo import seed

pytestmark = pytest.mark.integration


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session
        session.rollback()


def _counts(session: Session) -> dict[str, int]:
    return {
        t.name: session.scalar(select(func.count()).select_from(t)) for t in m.Base.metadata.sorted_tables
    }


def test_migration_matches_the_models(engine: Engine, alembic_config: Config):
    command.check(alembic_config)


def test_migration_can_be_reversed(engine: Engine, alembic_config: Config):
    command.downgrade(alembic_config, "base")
    assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    command.upgrade(alembic_config, "head")
    with Session(engine) as session, session.begin():
        seed(session)


def test_seeding_again_changes_nothing_and_spares_other_tenants(session: Session):
    session.add(m.Tenant(id="tn_other", name="Other", status="ACTIVE", config={}))
    session.flush()
    before = _counts(session)
    seed(session)
    assert _counts(session) == before
    assert session.get(m.Tenant, "tn_other") is not None


def test_a_row_cannot_reference_another_tenants_record(session: Session):
    session.add(m.Tenant(id="tn_other", name="Other", status="ACTIVE", config={}))
    session.flush()
    session.add(
        m.PartRevision(
            tenant_id="tn_other",
            id="rev_x",
            part_id="part_SEAL-204",
            revision_code="Z",
            lifecycle_status="RELEASED",
            evidence_id="ev_pm-2026-11_SEAL-204_B",
        )
    )
    with pytest.raises(IntegrityError, match="fk_part_revisions"):
        session.flush()


def test_the_demo_conflict_can_be_traced_in_sql(session: Session):
    """ECN-0241 replaces the exact revision that a released manual step still installs."""
    evidence = aliased(m.EvidenceClaim)
    rows = session.execute(
        select(
            m.ChangeNotice.change_ref,
            m.Procedure.procedure_ref,
            m.ProcedureStep.step_no,
            evidence.quote,
            m.DocumentPage.number,
            m.DocumentVersion.version_label,
        )
        .join(m.ChangeNoticeItem, m.ChangeNoticeItem.change_notice_id == m.ChangeNotice.id)
        .join(
            m.ProcedurePartLink,
            m.ProcedurePartLink.part_revision_id == m.ChangeNoticeItem.previous_revision_id,
        )
        .join(m.ProcedureStep, m.ProcedureStep.id == m.ProcedurePartLink.procedure_step_id)
        .join(m.Procedure, m.Procedure.id == m.ProcedureStep.procedure_id)
        .join(m.DocumentVersion, m.DocumentVersion.id == m.Procedure.document_version_id)
        .join(evidence, evidence.id == m.ProcedureStep.evidence_id)
        .join(m.DocumentPage, m.DocumentPage.id == evidence.page_id)
        .where(m.DocumentVersion.status == "RELEASED", m.ProcedurePartLink.relation_type == "INSTALLS")
    ).all()
    assert [tuple(r) for r in rows] == [
        (
            "ECN-0241",
            "SP-04",
            3,
            "Install SEAL-204 Revision B with the carbon face towards the impeller.",
            4,
            "Revision 2",
        )
    ]


def test_rules_see_the_same_facts_from_the_database(session: Session):
    corpus = Corpus()
    assert load_facts(session, corpus.tenant_id) == facts_from_records(corpus.records)


def test_every_tenant_table_is_isolated(session: Session):
    """A table added later without a policy would leak between tenants."""
    protected = set(
        session.scalars(
            text(
                "SELECT p.tablename FROM pg_policies p JOIN pg_class c ON c.oid = p.tablename::regclass "
                "WHERE p.policyname = 'tenant_isolation' AND c.relrowsecurity"
            )
        )
    )
    owned = {t.name for t in m.Base.metadata.sorted_tables if "tenant_id" in t.c}
    assert protected == (owned - {"api_tokens"}) | {"tenants"}


def test_postgres_hides_other_tenants_rows(engine: Engine):
    with tenant_session(engine, "tn_hydraflow") as own, tenant_session(engine, "tn_sandbox") as other:
        assert own.scalar(select(func.count()).select_from(m.EvidenceClaim)) == 136
        assert other.scalar(select(func.count()).select_from(m.EvidenceClaim)) == 0
        assert other.scalars(select(m.Tenant.id)).all() == ["tn_sandbox"]


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO documents (tenant_id, id, type, document_ref, title) "
        "VALUES ('tn_hydraflow', 'x', 'BOM_EXPORT', 'x', 'x')",
        "UPDATE evidence_claims SET quote = 'x'",
        "DELETE FROM evidence_claims",
        "DELETE FROM document_versions",
        "SELECT * FROM api_tokens",
        "SELECT * FROM users",
    ],
)
def test_the_application_role_cannot(engine: Engine, statement: str):
    with pytest.raises(ProgrammingError, match="row-level security|permission denied"):
        with tenant_session(engine, "tn_sandbox") as session:
            session.execute(text(statement))


def test_upgrading_a_database_that_already_has_documents(engine: Engine, alembic_config: Config):
    command.downgrade(alembic_config, "0002")
    command.upgrade(alembic_config, "head")
    with Session(engine) as session, session.begin():
        assert session.scalar(select(func.count()).select_from(m.ExtractionRun)) == 11
        assert load_facts(session, "tn_hydraflow").notices.keys() == {"ECN-0238", "ECN-0241"}
        seed(session)
