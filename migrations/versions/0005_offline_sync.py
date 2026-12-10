"""Offline mode: work recorded on a phone without network is sent later in one batch.

Non-destructive. Nothing is dropped and existing rows are untouched.
- sync_receipts (new table): one row per queued action, keyed by the phone's clientRef, so a
  batch sent twice is never recorded twice and the phone always gets the same answer back.
- sales.synced_at (new, nullable): set when a sale came in from offline. Its created_at is the
  time the sale really happened on the phone, so daily reports count it on the right day.
- files.client_ref (new, nullable): a photo upload retried with the same reference reuses the
  first upload slot instead of making a copy.
- movement_kind gets a new value 'shortfall', and the ledger's kind/link CHECK is recreated with
  one extra allowed shape. A shortfall is the packs an offline sale took that the system didn't
  know it had. It keeps stock_levels at zero or above (that CHECK is not changed).

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

OLD_KIND_LINKS = (
    "(kind = 'delivery'   AND order_id IS NOT NULL AND delta > 0) OR "
    "(kind = 'sale'       AND sale_id IS NOT NULL AND delta < 0) OR "
    "(kind = 'sale_void'  AND sale_id IS NOT NULL AND delta > 0) OR "
    "(kind = 'loss'       AND stock_request_id IS NOT NULL AND delta < 0) OR "
    "(kind = 'count_fix'  AND stock_request_id IS NOT NULL) OR "
    "(kind = 'spot_check' AND spot_check_id IS NOT NULL) OR "
    "(kind = 'opening'    AND delta > 0)"
)
NEW_KIND_LINKS = OLD_KIND_LINKS + " OR (kind = 'shortfall'  AND sale_id IS NOT NULL AND delta > 0)"


def upgrade():
    # A new enum value must be committed before a constraint can mention it.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE movement_kind ADD VALUE IF NOT EXISTS 'shortfall'")
    op.drop_constraint("sm_kind_links", "stock_movements", type_="check")
    op.create_check_constraint("sm_kind_links", "stock_movements", NEW_KIND_LINKS)

    op.add_column("sales", sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True))

    op.add_column("files", sa.Column("client_ref", sa.Text(), nullable=True))
    op.create_index(
        "files_client_ref",
        "files",
        ["uploaded_by", "client_ref"],
        unique=True,
        postgresql_where=sa.text("client_ref IS NOT NULL"),
    )

    op.create_table(
        "sync_receipts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("organisation_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organisations.id"), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("client_ref", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("request_hash", sa.Text(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('accepted','flagged','rejected')", name="sync_status"),
        sa.UniqueConstraint("user_id", "client_ref", name="sync_receipts_user_ref"),
    )
    op.create_index("ix_sync_receipts_organisation_id", "sync_receipts", ["organisation_id"])
    op.create_index("sync_receipts_user_time", "sync_receipts", ["user_id", "created_at"])


def downgrade():
    op.drop_index("sync_receipts_user_time", table_name="sync_receipts")
    op.drop_index("ix_sync_receipts_organisation_id", table_name="sync_receipts")
    op.drop_table("sync_receipts")
    op.drop_index("files_client_ref", table_name="files")
    op.drop_column("files", "client_ref")
    op.drop_column("sales", "synced_at")
    # Fails (on purpose) if shortfall rows exist: they are ledger history and must not be lost.
    op.drop_constraint("sm_kind_links", "stock_movements", type_="check")
    op.create_check_constraint("sm_kind_links", "stock_movements", OLD_KIND_LINKS)
    # Postgres can't remove an enum value; 'shortfall' stays in movement_kind, unused.
