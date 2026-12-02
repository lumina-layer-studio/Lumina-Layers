"""Index local file references by physical path while retaining download path spelling."""

from __future__ import annotations

import os

from alembic import op
import sqlalchemy as sa

revision = "004"
down_revision = "003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("files", sa.Column("physical_path", sa.Text(), nullable=True))
    op.create_index("idx_files_physical_path", "files", ["physical_path"])
    # Offline migrations have no filesystem or live rows. The registry also
    # resolves older rows with a NULL key during rolling upgrades.
    if op.get_context().as_sql:
        return
    files = sa.table("files", sa.column("storage_kind"), sa.column("storage_key"), sa.column("physical_path"))
    conn = op.get_bind()
    pending = sa.select(files.c.storage_key).where(
        files.c.storage_kind == "local", files.c.physical_path.is_(None),
    ).distinct().limit(500)
    while paths := conn.execute(pending).scalars().all():
        conn.execute(
            files.update().where(files.c.storage_kind == "local", files.c.storage_key == sa.bindparam("original"))
            .values(physical_path=sa.bindparam("physical")),
            [{"original": path, "physical": os.path.normcase(os.path.realpath(path))} for path in paths],
        )


def downgrade() -> None:
    op.drop_index("idx_files_physical_path", table_name="files")
    op.drop_column("files", "physical_path")
