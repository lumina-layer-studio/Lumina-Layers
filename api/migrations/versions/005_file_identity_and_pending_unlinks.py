"""Keep filesystem identity and ownership of deferred deletes across worker processes."""
from alembic import op
import sqlalchemy as sa

from api.file_paths import physical_file_key

revision = "005"
down_revision = "004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("files", sa.Column("physical_key", sa.Text(), nullable=True))
    op.add_column("files", sa.Column("pending_unlinks", sa.JSON(), nullable=True))
    op.create_index("idx_files_physical_key", "files", ["physical_key"])
    if op.get_context().as_sql:
        return
    files = sa.table("files", sa.column("id"), sa.column("storage_kind"),
                     sa.column("storage_key"), sa.column("physical_key"))
    conn = op.get_bind()
    rows = conn.execute(sa.select(files.c.id, files.c.storage_key).where(files.c.storage_kind == "local"))
    for batch in rows.partitions(500):
        identities = []
        for row in batch:
            key = physical_file_key(row.storage_key)
            if key.startswith("inode:"):
                identities.append({"file_id": row.id, "new_key": key})
        # Missing volumes and older writers leave a NULL identity. Resolve it on the serving host.
        if identities:
            conn.execute(files.update().where(files.c.id == sa.bindparam("file_id")).values(
                physical_key=sa.bindparam("new_key")), identities)


def downgrade() -> None:
    op.drop_index("idx_files_physical_key", table_name="files")
    op.drop_column("files", "pending_unlinks")
    op.drop_column("files", "physical_key")
