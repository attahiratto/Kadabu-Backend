"""Add organisations above everything; existing data moves under Kadabu.

Non-destructive: no table or row is removed. Each top-level table gets an
organisation_id column, filled with Kadabu's id for every existing row, then made
NOT NULL. Child tables (order items, ledger rows, payments, lines) belong to an
organisation through their parent and are unchanged.

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TOP_LEVEL = (
    "users", "audit_log", "warehouses", "products", "expense_types", "drivers",
    "orders", "stock_requests", "spot_checks", "customers", "sales", "expense_claims",
)
# Unique per organisation instead of across the whole database.
PER_ORG_UNIQUE = (
    # (table, old constraint, new constraint, column)
    ("orders", "orders_number_key", "orders_org_number", "number"),
    ("stock_requests", "stock_requests_number_key", "sr_org_number", "number"),
    ("sales", "sales_number_key", "sales_org_number", "number"),
    ("expense_types", "expense_types_name_key", "expense_types_org_name", "name"),
)


def upgrade():
    op.create_table(
        "organisations",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug"),
    )
    op.execute("INSERT INTO organisations (name, slug) VALUES ('Kadabu', 'kadabu')")
    kadabu = "(SELECT id FROM organisations WHERE slug = 'kadabu')"

    for table in TOP_LEVEL:
        op.add_column(table, sa.Column("organisation_id", postgresql.UUID(as_uuid=True), nullable=True))
        if table == "audit_log":
            # audit_log is append-only; allow this one-off backfill, then lock it again.
            op.execute("ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only")
        op.execute(f"UPDATE {table} SET organisation_id = {kadabu}")
        if table == "audit_log":
            op.execute("ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only")
        op.alter_column(table, "organisation_id", nullable=False)
        op.create_foreign_key(f"{table}_organisation_id_fkey", table, "organisations", ["organisation_id"], ["id"])
        op.create_index(f"ix_{table}_organisation_id", table, ["organisation_id"])

    for table, old, new, col in PER_ORG_UNIQUE:
        op.create_unique_constraint(new, table, ["organisation_id", col])
        op.drop_constraint(old, table, type_="unique")
    op.create_index("drivers_org_phone", "drivers", ["organisation_id", "phone"], unique=True)
    op.drop_index("drivers_phone", table_name="drivers")


def downgrade():
    # Only safe while a single organisation exists (it restores database-wide uniqueness).
    op.create_index("drivers_phone", "drivers", ["phone"], unique=True)
    op.drop_index("drivers_org_phone", table_name="drivers")
    for table, old, new, col in PER_ORG_UNIQUE:
        op.create_unique_constraint(old, table, [col])
        op.drop_constraint(new, table, type_="unique")
    for table in TOP_LEVEL:
        op.drop_index(f"ix_{table}_organisation_id", table_name=table)
        op.drop_constraint(f"{table}_organisation_id_fkey", table, type_="foreignkey")
        if table == "audit_log":
            op.execute("ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only")
        op.drop_column(table, "organisation_id")
        if table == "audit_log":
            op.execute("ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only")
    op.drop_table("organisations")
