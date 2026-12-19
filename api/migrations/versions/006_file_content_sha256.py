"""Store content SHA-256 digests on registered files to block same-inode in-place overwrites."""
from alembic import op
import sqlalchemy as sa

revision = "006"
down_revision = "005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("files", sa.Column("content_sha256", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("files", "content_sha256")
