"""Separate evidence for external salary rectification proceedings."""
from alembic import op
import sqlalchemy as sa

revision = "0032_external_salary_rectifications"
down_revision = "0031_payroll_reconciliation"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("external_salary_rectifications"):
        op.create_table("external_salary_rectifications",
            sa.Column("id",sa.Integer(),primary_key=True),
            sa.Column("company_id",sa.Integer(),sa.ForeignKey("companies.id"),nullable=False),
            sa.Column("calculation_record_id",sa.Integer(),sa.ForeignKey("calculation_records.id"),nullable=False),
            sa.Column("original_batch_id",sa.Integer(),sa.ForeignKey("integration_batches.id"),nullable=False),
            sa.Column("authority",sa.String(20),nullable=False),
            sa.Column("period",sa.String(20),nullable=False),
            sa.Column("original_fingerprint",sa.String(64),nullable=False),
            sa.Column("original_json",sa.Text(),nullable=False),
            sa.Column("proposed_json",sa.Text(),nullable=False),
            sa.Column("reason",sa.String(500),nullable=False),
            sa.Column("status",sa.String(20),nullable=False),
            sa.Column("external_reference",sa.String(160),nullable=False),
            sa.Column("official_date",sa.Date(),nullable=True),
            sa.Column("receipt_bytes",sa.LargeBinary(),nullable=True),
            sa.Column("receipt_sha256",sa.String(64),nullable=False),
            sa.Column("created_by",sa.String(180),nullable=False),
            sa.Column("reviewed_by",sa.String(180),nullable=False),
            sa.Column("created_at",sa.DateTime(),nullable=False),
            sa.Column("reviewed_at",sa.DateTime(),nullable=True),
            sa.UniqueConstraint("original_batch_id",name="uq_external_rectification_batch"))
        for key in ("company_id","calculation_record_id"):
            op.create_index("ix_external_salary_rectifications_"+key,"external_salary_rectifications",[key])


def downgrade():
    raise RuntimeError("No se eliminan comprobantes de rectificaciones externas.")
