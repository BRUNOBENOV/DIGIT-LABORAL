"""Additive employment periods and independent salary ledger."""
from alembic import op
import sqlalchemy as sa

revision = "0029_employment_periods"
down_revision = "0028_reop_salary_months"
branch_labels = None
depends_on = None


def upgrade():
    # Legacy reconciliation may already have created these tables.
    if not sa.inspect(op.get_bind()).has_table("employment_periods"):
        op.create_table(
            "employment_periods",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("employee_id", sa.Integer(), sa.ForeignKey("employees.id"), nullable=False),
            sa.Column("employee_exit_id", sa.Integer(), sa.ForeignKey("employee_exits.id")),
            sa.Column("admission_date", sa.Date(), nullable=False),
            sa.Column("termination_date", sa.Date()),
            sa.Column("seniority_from", sa.Date()),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("position", sa.String(140), nullable=False),
            sa.Column("source", sa.String(40), nullable=False),
            sa.Column("created_by", sa.String(180), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("employee_id", "admission_date", name="uq_employment_period_start"),
            sa.UniqueConstraint("employee_exit_id", name="uq_employment_period_exit"),
            sa.CheckConstraint("status IN ('Preparado', 'Vigente', 'Cerrado')", name="ck_employment_period_status"),
            sa.CheckConstraint("termination_date IS NULL OR termination_date >= admission_date", name="ck_employment_period_dates"),
            sa.CheckConstraint("(status = 'Cerrado' AND termination_date IS NOT NULL) OR (status <> 'Cerrado' AND termination_date IS NULL)", name="ck_employment_period_closed"),
            sa.CheckConstraint("seniority_from IS NULL OR seniority_from <= admission_date", name="ck_employment_period_seniority"),
        )
        op.create_index("ix_employment_periods_employee_id", "employment_periods", ["employee_id"])
    if not sa.inspect(op.get_bind()).has_table("employment_period_salaries"):
        op.create_table(
            "employment_period_salaries",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("employment_period_id", sa.Integer(), sa.ForeignKey("employment_periods.id"), nullable=False),
            sa.Column("effective_from", sa.Date(), nullable=False),
            sa.Column("amount", sa.Integer(), nullable=False),
            sa.Column("source", sa.String(40), nullable=False),
            sa.Column("created_by", sa.String(180), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("employment_period_id", "effective_from", name="uq_period_salary_date"),
            sa.CheckConstraint("amount >= 0", name="ck_period_salary_amount"),
        )
        op.create_index("ix_employment_period_salaries_employment_period_id", "employment_period_salaries", ["employment_period_id"])


def downgrade():
    raise RuntimeError("No se permite eliminar automáticamente períodos laborales ni sus salarios históricos.")
