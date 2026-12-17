"""Record what wrote each chat reply.

Three nullable columns on `chat_messages`. Nullable on purpose: every row that
already exists was written before the distinction was recorded, and NULL says
"not known" honestly. Backfilling them with a guess would manufacture evidence
about replies nobody can now attribute.

Revision ID: a1c4f7e92b30
Revises: 080865998130
Create Date: 2026-12-17
"""

from alembic import op
import sqlalchemy as sa

revision = 'a1c4f7e92b30'
down_revision = '080865998130'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_messages",
        sa.Column("answer_source", sa.String(length=32), nullable=True),
    )
    # The internal reason, which can carry a raw provider error. Text, not a
    # bounded String: a provider's JSON is as long as the provider decides.
    op.add_column(
        "chat_messages",
        sa.Column("answer_source_detail", sa.Text(), nullable=True),
    )
    op.add_column(
        "chat_messages",
        sa.Column("model", sa.String(length=128), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("chat_messages", "model")
    op.drop_column("chat_messages", "answer_source_detail")
    op.drop_column("chat_messages", "answer_source")
