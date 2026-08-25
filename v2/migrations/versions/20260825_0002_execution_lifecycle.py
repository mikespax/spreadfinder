"""Allow distinct open and close combination intents for one signal.

Revision ID: 20260825_0002
Revises: 20260825_0001
"""

from alembic import op

revision = "20260825_0002"
down_revision = "20260825_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("ix_order_intent_signal_id", table_name="order_intent")
    op.create_index("ix_order_intent_signal_id", "order_intent", ["signal_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_order_intent_signal_id", table_name="order_intent")
    op.create_index("ix_order_intent_signal_id", "order_intent", ["signal_id"], unique=True)
