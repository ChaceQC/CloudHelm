"""Create the current Hub business tables on a fresh installation."""

from pathlib import Path

from alembic import op

revision = "0001_hub_baseline"
down_revision = branch_labels = depends_on = None


def upgrade() -> None:
    ddl = (Path(__file__).parent.parent / "hub_baseline.sql").read_text(encoding="utf-8")
    op.get_bind().exec_driver_sql(ddl, execution_options={"no_parameters": True})


def downgrade() -> None:
    raise RuntimeError("database_baseline_downgrade_unsupported")
