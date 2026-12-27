"""为运行基线表补充升级状态字段，并新增数据库迁移历史表。"""

from alembic import op

revision = "0002_schema_migration_history"
down_revision = "0001_hub_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE cloudhelm.runtime_baseline
            ADD COLUMN upgraded_at timestamp with time zone,
            DROP CONSTRAINT ck_runtime_baseline_runtime_mode,
            ADD CONSTRAINT ck_runtime_baseline_runtime_mode
                CHECK (mode IN ('initializing', 'ready', 'upgrading', 'recovery_required'))
        """
    )
    op.execute(
        """
        CREATE TABLE cloudhelm.schema_migration_history (
            migration_id character varying(160) NOT NULL,
            operation_id character varying(160) NOT NULL,
            from_revision character varying(64),
            to_revision character varying(64) NOT NULL,
            application_version character varying(160) NOT NULL,
            status character varying(16) NOT NULL,
            started_at timestamp with time zone DEFAULT now() NOT NULL,
            finished_at timestamp with time zone,
            CONSTRAINT pk_schema_migration_history PRIMARY KEY (migration_id),
            CONSTRAINT ck_schema_migration_history_migration_status
                CHECK (status IN ('running', 'succeeded', 'failed')),
            CONSTRAINT ck_schema_migration_history_migration_finished_at CHECK (
                (status = 'running' AND finished_at IS NULL)
                OR (status IN ('succeeded', 'failed') AND finished_at IS NOT NULL)
            )
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_schema_migration_history_started_at
            ON cloudhelm.schema_migration_history (started_at DESC, migration_id DESC)
        """
    )


def downgrade() -> None:
    raise RuntimeError("database_migration_downgrade_unsupported")
