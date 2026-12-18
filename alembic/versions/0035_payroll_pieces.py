"""Persist optional payroll piece/task quantities without rewriting prior evidence."""
from alembic import op
import sqlalchemy as sa

revision = "0035_payroll_pieces"
down_revision = "0034_collective_rectifications"
branch_labels = None
depends_on = None


def upgrade():
    if "pieces_or_tasks" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("payroll_compliance_details")}:
        op.add_column("payroll_compliance_details", sa.Column("pieces_or_tasks", sa.Integer(), nullable=True))


def downgrade():
    raise RuntimeError("No se eliminan automáticamente las cantidades documentadas.")
