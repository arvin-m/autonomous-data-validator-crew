"""quarantine incident grouping

Revision ID: 0004
Revises: 0003
Create Date: 2026-07-31 15:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0004'
down_revision: Union[str, Sequence[str], None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('quarantine') as batch_op:
        batch_op.add_column(sa.Column('additional_records', sa.JSON(), nullable=True))
        batch_op.add_column(
            sa.Column('record_count', sa.Integer(), nullable=False, server_default='1')
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('quarantine') as batch_op:
        batch_op.drop_column('record_count')
        batch_op.drop_column('additional_records')
