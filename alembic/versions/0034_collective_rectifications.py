"""Allow independent cases per receipt within an archived collective lot."""
from alembic import op
import sqlalchemy as sa

revision="0034_collective_rectifications"
down_revision="0033_payroll_paid_days"
branch_labels=None
depends_on=None


def upgrade():
    table="external_salary_rectifications"
    inspector=sa.inspect(op.get_bind())
    columns={x["name"] for x in inspector.get_columns(table)}
    unique=next((x for x in inspector.get_unique_constraints(table) if x["name"]=="uq_external_rectification_batch"),None)
    with op.batch_alter_table(table) as batch:
        if "original_batch_fingerprint" not in columns:
            batch.add_column(sa.Column("original_batch_fingerprint",sa.String(64),nullable=False,server_default=""))
        if unique and unique["column_names"]==["original_batch_id"]:
            batch.drop_constraint("uq_external_rectification_batch",type_="unique")
            batch.create_unique_constraint("uq_external_rectification_batch",["original_batch_id","calculation_record_id"])


def downgrade():
    raise RuntimeError("No se eliminan expedientes colectivos.")
