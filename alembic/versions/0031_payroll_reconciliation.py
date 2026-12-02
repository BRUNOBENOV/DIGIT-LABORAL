"""Documentary allocation of a saved payroll line across employment periods."""
from alembic import op
import sqlalchemy as sa

revision = "0031_payroll_reconciliation"
down_revision = "0030_employment_vacation_links"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("employment_payroll_reconciliations"):
        op.create_table("employment_payroll_reconciliations",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("payroll_line_id", sa.Integer(), sa.ForeignKey("payroll_lines.id"), nullable=False),
            sa.Column("snapshot_json", sa.Text(), nullable=False),
            sa.Column("allocations_json", sa.Text(), nullable=False),
            sa.Column("reason", sa.String(500), nullable=False),
            sa.Column("created_by", sa.String(180), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("payroll_line_id", name="uq_employment_payroll_reconciliation"))
        op.create_index("ix_employment_payroll_reconciliations_payroll_line_id",
                        "employment_payroll_reconciliations", ["payroll_line_id"])


def downgrade():
    raise RuntimeError("No se eliminan automáticamente conciliaciones documentales de nómina.")
