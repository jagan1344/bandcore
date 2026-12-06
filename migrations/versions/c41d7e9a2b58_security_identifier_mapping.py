"""security identifier mapping: claims, issuance events, review queue

Phase 1 of investigations/security-identifier-mapping/IMPLEMENTATION_PLAN.md. Schema and guards only:
no ISIN is written anywhere. ``bondcore identifiers refresh-status`` classifies existing T-Bill rows
(COMPOSITE or single tenor) after this migration; the migration itself changes no row values beyond
the new columns' defaults.

Revision ID: c41d7e9a2b58
Revises: 8b2be4460b6d
Create Date: 2026-12-05 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c41d7e9a2b58'
down_revision: Union[str, Sequence[str], None] = '8b2be4460b6d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BIGID = sa.BigInteger().with_variant(sa.Integer(), 'sqlite')
VERIFIED_ISIN = "scheme = 'ISIN' AND status = 'VERIFIED'"

# PostgreSQL only. The CHECK on bonds stops an ISIN on a COMPOSITE row; these two triggers stop a VERIFIED
# ISIN claim on a COMPOSITE bond, and a bond with a verified ISIN claim from being marked COMPOSITE.
PG_GUARDS = [
    """
    CREATE FUNCTION bondcore_secid_composite_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.scheme = 'ISIN' AND NEW.status = 'VERIFIED' AND EXISTS (
                SELECT 1 FROM bonds WHERE id = NEW.bond_id AND identity_status = 'COMPOSITE') THEN
            RAISE EXCEPTION 'bond % is COMPOSITE (it stands for several securities) and cannot take a verified ISIN',
                NEW.bond_id USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER trg_secid_composite_guard BEFORE INSERT OR UPDATE ON security_identifiers
        FOR EACH ROW EXECUTE FUNCTION bondcore_secid_composite_guard()
    """,
    """
    CREATE FUNCTION bondcore_bond_composite_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.identity_status = 'COMPOSITE' AND EXISTS (
                SELECT 1 FROM security_identifiers
                WHERE bond_id = NEW.id AND scheme = 'ISIN' AND status = 'VERIFIED') THEN
            RAISE EXCEPTION 'bond % has a verified ISIN claim and cannot be marked COMPOSITE', NEW.id
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER trg_bond_composite_guard BEFORE UPDATE OF identity_status ON bonds
        FOR EACH ROW EXECUTE FUNCTION bondcore_bond_composite_guard()
    """,
]


def _is_pg() -> bool:
    return op.get_bind().dialect.name.startswith('postgresql')


def upgrade() -> None:
    op.add_column('bonds', sa.Column('identity_status', sa.String(length=16), server_default='UNVERIFIED', nullable=False))
    op.add_column('bonds', sa.Column('tenor_days', sa.Integer(), nullable=True))
    with op.batch_alter_table('bonds') as b:
        b.create_check_constraint('ck_bond_identity_status',
                                  "identity_status IN ('UNVERIFIED', 'VERIFIED', 'NEEDS_REVIEW', 'COMPOSITE')")
        b.create_check_constraint('ck_bond_composite_no_isin', "identity_status <> 'COMPOSITE' OR isin IS NULL")
        b.create_check_constraint('ck_bond_tenor_positive', 'tenor_days IS NULL OR tenor_days > 0')

    op.create_table('security_identifiers',
    sa.Column('id', BIGID, nullable=False),
    sa.Column('bond_id', sa.Integer(), nullable=True),
    sa.Column('scheme', sa.String(length=32), nullable=False),
    sa.Column('value', sa.String(length=200), nullable=False),
    sa.Column('normalized_value', sa.String(length=200), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('match_method', sa.String(length=20), nullable=False),
    sa.Column('confidence', sa.String(length=8), nullable=False),
    sa.Column('source_provider_id', sa.Integer(), nullable=False),
    sa.Column('source_document_id', sa.Integer(), nullable=True),
    sa.Column('source_locator', sa.String(length=200), nullable=True),
    sa.Column('source_as_of', sa.Date(), nullable=True),
    sa.Column('source_attributes', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_by', sa.String(length=80), nullable=False),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('verified_by', sa.String(length=80), nullable=True),
    sa.Column('verification_note', sa.Text(), nullable=True),
    sa.Column('superseded_by_id', BIGID, nullable=True),
    sa.CheckConstraint("status IN ('CANDIDATE', 'VERIFIED', 'REJECTED', 'SUPERSEDED', 'CONFLICT')", name='ck_secid_status'),
    sa.CheckConstraint("match_method IN ('EXACT_ATTRIBUTES', 'ISIN_ONLY', 'NAME_SUGGESTION', 'MANUAL')", name='ck_secid_match_method'),
    sa.CheckConstraint("confidence IN ('HIGH', 'MEDIUM', 'LOW')", name='ck_secid_confidence'),
    sa.CheckConstraint("status <> 'VERIFIED' OR (bond_id IS NOT NULL AND verified_by IS NOT NULL "
                       "AND verified_at IS NOT NULL)", name='ck_secid_verified_complete'),
    sa.CheckConstraint("status <> 'SUPERSEDED' OR superseded_by_id IS NOT NULL", name='ck_secid_superseded_link'),
    sa.CheckConstraint("scheme <> 'ISIN' OR status = 'REJECTED' OR (length(normalized_value) = 12 "
                       "AND normalized_value = upper(normalized_value))", name='ck_secid_isin_shape'),
    sa.ForeignKeyConstraint(['bond_id'], ['bonds.id']),
    sa.ForeignKeyConstraint(['source_provider_id'], ['market_data_providers.id']),
    sa.ForeignKeyConstraint(['source_document_id'], ['raw_documents.id']),
    sa.ForeignKeyConstraint(['superseded_by_id'], ['security_identifiers.id']),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('uq_secid_verified_isin_value', 'security_identifiers', ['normalized_value'], unique=True,
                    postgresql_where=sa.text(VERIFIED_ISIN), sqlite_where=sa.text(VERIFIED_ISIN))
    op.create_index('uq_secid_verified_isin_bond', 'security_identifiers', ['bond_id'], unique=True,
                    postgresql_where=sa.text(VERIFIED_ISIN), sqlite_where=sa.text(VERIFIED_ISIN))
    op.create_index('ix_secid_scheme_value', 'security_identifiers', ['scheme', 'normalized_value'], unique=False)
    op.create_index('ix_secid_bond', 'security_identifiers', ['bond_id'], unique=False)

    op.create_table('security_issuance_events',
    sa.Column('id', BIGID, nullable=False),
    sa.Column('bond_id', sa.Integer(), nullable=False),
    sa.Column('auction_date', sa.Date(), nullable=False),
    sa.Column('settlement_date', sa.Date(), nullable=True),
    sa.Column('issue_kind', sa.String(length=12), nullable=False),
    sa.Column('tenor_days', sa.Integer(), nullable=True),
    sa.Column('notified_amount_crore', sa.Numeric(precision=20, scale=4), nullable=True),
    sa.Column('notification_ref', sa.String(length=200), nullable=True),
    sa.Column('source_provider_id', sa.Integer(), nullable=False),
    sa.Column('source_document_id', sa.Integer(), nullable=True),
    sa.Column('source_identifier', sa.String(length=120), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("issue_kind IN ('NEW', 'REISSUE', 'UNKNOWN')", name='ck_issuance_kind'),
    sa.ForeignKeyConstraint(['bond_id'], ['bonds.id']),
    sa.ForeignKeyConstraint(['source_provider_id'], ['market_data_providers.id']),
    sa.ForeignKeyConstraint(['source_document_id'], ['raw_documents.id']),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('bond_id', 'auction_date', 'tenor_days', 'source_provider_id', name='uq_issuance_event')
    )

    op.create_table('identifier_reviews',
    sa.Column('id', BIGID, nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('reason', sa.String(length=32), nullable=False),
    sa.Column('identifier_ids', sa.JSON(), nullable=False),
    sa.Column('candidate_bond_ids', sa.JSON(), nullable=False),
    sa.Column('details', sa.JSON(), nullable=False),
    sa.Column('state', sa.String(length=12), nullable=False),
    sa.Column('resolution', sa.String(length=24), nullable=True),
    sa.Column('resolved_by', sa.String(length=80), nullable=True),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('resolution_note', sa.Text(), nullable=True),
    sa.CheckConstraint("reason IN ('AMBIGUOUS_MATCH', 'ATTRIBUTE_CONFLICT', 'ISIN_ALREADY_ASSIGNED', 'BOND_HAS_OTHER_ISIN', "
                       "'SOURCE_DISAGREEMENT', 'NAME_SUGGESTION_ONLY', 'COMPOSITE_BOND', 'INVALID_ISIN', 'NO_MATCH')",
                       name='ck_review_reason'),
    sa.CheckConstraint("state IN ('OPEN', 'RESOLVED', 'DISMISSED')", name='ck_review_state'),
    sa.CheckConstraint("resolution IS NULL OR resolution IN ('VERIFIED', 'REJECTED', 'SUPERSEDED_EXISTING', "
                       "'SPLIT_REQUIRED', 'DEFERRED')", name='ck_review_resolution'),
    sa.CheckConstraint("(state = 'OPEN' AND resolution IS NULL) OR (state <> 'OPEN' AND resolution IS NOT NULL "
                       "AND resolved_by IS NOT NULL AND resolved_at IS NOT NULL AND resolution_note IS NOT NULL)",
                       name='ck_review_closed_complete'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_review_state', 'identifier_reviews', ['state'], unique=False)

    if _is_pg():
        for stmt in PG_GUARDS:
            op.execute(stmt)


def downgrade() -> None:
    bind = op.get_bind()
    # identifier claims and reviews are evidence; refuse instead of dropping them
    for table in ('security_identifiers', 'identifier_reviews', 'security_issuance_events'):
        n = bind.execute(sa.text(f'SELECT count(*) FROM {table}')).scalar()
        if n:
            raise RuntimeError(f'{table} holds {n} row(s); export and remove them before downgrading')
    if _is_pg():
        op.execute('DROP TRIGGER IF EXISTS trg_bond_composite_guard ON bonds')
        op.execute('DROP FUNCTION IF EXISTS bondcore_bond_composite_guard()')
        op.execute('DROP TRIGGER IF EXISTS trg_secid_composite_guard ON security_identifiers')
        op.execute('DROP FUNCTION IF EXISTS bondcore_secid_composite_guard()')
    op.drop_index('ix_review_state', table_name='identifier_reviews')
    op.drop_table('identifier_reviews')
    op.drop_table('security_issuance_events')
    op.drop_index('ix_secid_bond', table_name='security_identifiers')
    op.drop_index('ix_secid_scheme_value', table_name='security_identifiers')
    op.drop_index('uq_secid_verified_isin_bond', table_name='security_identifiers')
    op.drop_index('uq_secid_verified_isin_value', table_name='security_identifiers')
    op.drop_table('security_identifiers')
    with op.batch_alter_table('bonds') as b:
        b.drop_constraint('ck_bond_tenor_positive', type_='check')
        b.drop_constraint('ck_bond_composite_no_isin', type_='check')
        b.drop_constraint('ck_bond_identity_status', type_='check')
    op.drop_column('bonds', 'tenor_days')
    op.drop_column('bonds', 'identity_status')
