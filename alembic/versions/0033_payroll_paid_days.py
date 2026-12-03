"""Separate confirmed paid days from actual payroll attendance."""
from alembic import op
import sqlalchemy as sa

revision = "0033_payroll_paid_days"
down_revision = "0032_external_rectifications"
branch_labels = None
depends_on = None


def upgrade():
    if "days_paid" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("payroll_compliance_details")}:
        op.add_column("payroll_compliance_details", sa.Column("days_paid", sa.Integer(), nullable=True))


def downgrade():
    raise RuntimeError("No se eliminan automáticamente los días remunerados documentados.")
