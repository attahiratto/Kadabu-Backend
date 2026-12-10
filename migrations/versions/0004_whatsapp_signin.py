"""WhatsApp sign-in: the person sends their code to our WhatsApp number.

Non-destructive: two new nullable columns on `otp_codes` and an index. Existing rows are untouched.
- approved_at: when the code arrived by WhatsApp from the right phone.
- browser_hash: SHA-256 of a secret kept in the browser that asked for the code, so only that
  browser can finish the sign-in.

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("otp_codes", sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("otp_codes", sa.Column("browser_hash", sa.Text(), nullable=True))
    op.create_index(
        "otp_codes_browser", "otp_codes", ["browser_hash"], unique=True, postgresql_where=sa.text("browser_hash IS NOT NULL")
    )


def downgrade():
    op.drop_index("otp_codes_browser", table_name="otp_codes")
    op.drop_column("otp_codes", "browser_hash")
    op.drop_column("otp_codes", "approved_at")
