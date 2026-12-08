"""Sale void requests: who asked to void a sale, when and why, and the PO's refund note.

Non-destructive: four new nullable columns on `sales` and one CHECK that nobody approves
their own void request. Existing rows are untouched (all new columns start empty).

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("sales", sa.Column("void_requested_by", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("sales", sa.Column("void_requested_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("sales", sa.Column("void_request_reason", sa.Text(), nullable=True))
    op.add_column("sales", sa.Column("void_note", sa.Text(), nullable=True))
    op.create_foreign_key("sales_void_requested_by_fkey", "sales", "users", ["void_requested_by"], ["id"])
    op.create_check_constraint(
        "sales_void_not_own", "sales", "voided_by IS NULL OR void_requested_by IS NULL OR voided_by <> void_requested_by"
    )


def downgrade():
    op.drop_constraint("sales_void_not_own", "sales", type_="check")
    op.drop_constraint("sales_void_requested_by_fkey", "sales", type_="foreignkey")
    for col in ("void_note", "void_request_reason", "void_requested_at", "void_requested_by"):
        op.drop_column("sales", col)
