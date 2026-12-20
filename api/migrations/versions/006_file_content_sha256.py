"""Store content SHA-256 digests on registered files to block same-inode in-place overwrites."""
from alembic import op
import sqlalchemy as sa

revision = "006"
down_revision = "005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("files"):
        return
    col_names = {col["name"] for col in inspector.get_columns("files")}
    if "content_sha256" not in col_names:
        op.add_column("files", sa.Column("content_sha256", sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("files"):
        return
    col_names = {col["name"] for col in inspector.get_columns("files")}
    if "content_sha256" in col_names:
        op.drop_column("files", "content_sha256")
