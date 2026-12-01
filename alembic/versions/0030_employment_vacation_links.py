"""Persist confirmed vacation attribution independently of historical movements."""
from alembic import op
import sqlalchemy as sa

revision = "0030_employment_vacation_links"
down_revision = "0029_employment_periods"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("employment_vacation_links"):
        op.create_table(
            "employment_vacation_links",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("employment_period_id", sa.Integer(), sa.ForeignKey("employment_periods.id"), nullable=False),
            sa.Column("vacation_id", sa.Integer(), sa.ForeignKey("vacations.id"), nullable=False),
            sa.Column("reason", sa.String(500), nullable=False),
            sa.Column("created_by", sa.String(180), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("vacation_id", name="uq_employment_vacation"),
        )
        op.create_index("ix_employment_vacation_links_employment_period_id", "employment_vacation_links", ["employment_period_id"])
        op.create_index("ix_employment_vacation_links_vacation_id", "employment_vacation_links", ["vacation_id"])


def downgrade():
    raise RuntimeError("No se permite eliminar automáticamente atribuciones de vacaciones.")
