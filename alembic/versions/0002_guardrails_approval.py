"""guardrails approval

Revision ID: 0002
Revises: 0001
Create Date: 2026-07-26 16:10:04.561244

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('schema_overrides',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('entity_type', sa.String(length=20), nullable=False),
    sa.Column('field_name', sa.String(length=100), nullable=False),
    sa.Column('is_active', sa.Boolean(), nullable=False),
    sa.Column('applied_audit_log_id', sa.Integer(), nullable=False),
    sa.Column('rolled_back_audit_log_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('rolled_back_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['applied_audit_log_id'], ['audit_log.id'], ),
    sa.ForeignKeyConstraint(['rolled_back_audit_log_id'], ['audit_log.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_schema_overrides_entity_type'), 'schema_overrides', ['entity_type'], unique=False)
    # batch mode: SQLite (used by the test suite) can't ALTER an existing table to add a
    # check constraint outside of the copy-and-move strategy batch_alter_table provides.
    with op.batch_alter_table('quarantine') as batch_op:
        batch_op.add_column(
            sa.Column('approval_status', sa.String(length=20), server_default='pending', nullable=False)
        )
        batch_op.add_column(sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('reviewer_note', sa.String(length=500), nullable=True))
        batch_op.add_column(sa.Column('proposed_fix', sa.JSON(), nullable=True))
        batch_op.create_check_constraint(
            'ck_quarantine_approval_status',
            "approval_status IN ('pending', 'approved', 'rejected')",
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('quarantine') as batch_op:
        batch_op.drop_constraint('ck_quarantine_approval_status', type_='check')
        batch_op.drop_column('proposed_fix')
        batch_op.drop_column('reviewer_note')
        batch_op.drop_column('reviewed_at')
        batch_op.drop_column('approval_status')
    op.drop_index(op.f('ix_schema_overrides_entity_type'), table_name='schema_overrides')
    op.drop_table('schema_overrides')
