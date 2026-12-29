"""为任务表新增可空自定义展示标题、置顶时间及置顶优先分页索引。"""

from alembic import op

revision = "0005_task_title_and_pin"
down_revision = "0004_agent_harness_threads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE cloudhelm.tasks
            ADD COLUMN display_title character varying(160),
            ADD COLUMN pinned_at timestamp with time zone,
            ADD CONSTRAINT ck_tasks_display_title_nonempty
                CHECK (display_title IS NULL OR length(btrim(display_title)) BETWEEN 1 AND 160)
        """
    )
    op.execute(
        """
        CREATE INDEX ix_tasks_project_pinned_page
            ON cloudhelm.tasks (
                project_id,
                (CASE WHEN pinned_at IS NOT NULL THEN 1 ELSE 0 END) DESC,
                COALESCE(pinned_at, created_at) DESC,
                created_at DESC,
                task_id DESC
            )
            WHERE deleted_at IS NULL
        """
    )


def downgrade() -> None:
    op.drop_index(
        "ix_tasks_project_pinned_page",
        table_name="tasks",
        schema="cloudhelm",
        if_exists=True,
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.tasks
            DROP CONSTRAINT IF EXISTS ck_tasks_display_title_nonempty,
            DROP COLUMN IF EXISTS pinned_at,
            DROP COLUMN IF EXISTS display_title
        """
    )
