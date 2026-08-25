"""Create the paper-research source-of-truth ledger.

Revision ID: 20260825_0001
Revises: None
"""

from alembic import op

from spreadfinder.db import models  # noqa: F401
from spreadfinder.db.base import Base

revision = "20260825_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=False)


def downgrade() -> None:
    bind = op.get_bind()
    for table in reversed(Base.metadata.sorted_tables):
        table.drop(bind=bind, checkfirst=False)
