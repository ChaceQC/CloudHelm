"""Persist the bounded Remote Agent generation reconciliation fence and receipt."""

from alembic import op

revision = "0027_delivery_executor_reconcile"
down_revision = "0026_git_source_imports"
branch_labels = depends_on = None


def upgrade():
    op.execute("""ALTER TABLE cloudhelm.delivery_targets
        ADD COLUMN executor_reconciliation JSONB,
        ADD CONSTRAINT ck_delivery_targets_bounded_executor_reconciliation CHECK (
            jsonb_typeof(executor_reconciliation) = 'object'
            AND octet_length(executor_reconciliation::text) <= 4096
        )""")


def downgrade():
    raise RuntimeError("delivery_executor_reconcile_downgrade_requires_reconciliation")
