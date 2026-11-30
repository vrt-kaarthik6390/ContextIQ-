"""initial

Revision ID: e4e2eb9d0080
Revises:
Create Date: 2026-11-29 19:34:48.601964

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "e4e2eb9d0080"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
