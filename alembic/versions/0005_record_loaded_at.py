"""record loaded at

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-20 14:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0005'
down_revision: Union[str, Sequence[str], None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ENTITY_TABLES = ('customers', 'inventory', 'orders')


def upgrade() -> None:
    """Upgrade schema."""
    for table in ENTITY_TABLES:
        with op.batch_alter_table(table) as batch_op:
            batch_op.add_column(sa.Column('loaded_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    for table in reversed(ENTITY_TABLES):
        with op.batch_alter_table(table) as batch_op:
            batch_op.drop_column('loaded_at')
