"""移除实时流 4096 上限并改为会话级连续游标，提升历史上限至 4 MiB，新增精确指标持久化列。"""

from alembic import op

revision = "0006_stream_context_and_tokens"
down_revision = "0005_task_title_and_pin"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE cloudhelm.agent_run_stream_chunks
            DROP CONSTRAINT ck_agent_run_stream_chunks_seq_bounded,
            ADD CONSTRAINT ck_agent_run_stream_chunks_seq_positive CHECK (seq >= 1),
            ADD COLUMN session_id character varying(160),
            ADD COLUMN session_seq bigint
        """
    )
    op.execute(
        """
        UPDATE cloudhelm.agent_run_stream_chunks AS c
        SET
            session_id = ranked.session_id,
            session_seq = ranked.session_seq
        FROM (
            SELECT
                ch.run_id,
                ch.seq,
                r.session_id,
                ROW_NUMBER() OVER (
                    PARTITION BY r.session_id
                    ORDER BY r.created_at ASC, r.run_id ASC, ch.seq ASC
                ) AS session_seq
            FROM cloudhelm.agent_run_stream_chunks AS ch
            JOIN cloudhelm.agent_runs AS r
                ON r.run_id = ch.run_id
        ) AS ranked
        WHERE c.run_id = ranked.run_id AND c.seq = ranked.seq
        """
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.agent_run_stream_chunks
            ALTER COLUMN session_id SET NOT NULL,
            ALTER COLUMN session_seq SET NOT NULL,
            ADD CONSTRAINT fk_agent_run_stream_chunks_session_id_agent_sessions
                FOREIGN KEY (session_id) REFERENCES cloudhelm.agent_sessions (session_id),
            ADD CONSTRAINT ck_agent_run_stream_chunks_session_seq_positive
                CHECK (session_seq >= 1)
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX uq_agent_run_stream_chunks_session_seq
            ON cloudhelm.agent_run_stream_chunks (session_id, session_seq)
        """
    )

    op.execute(
        """
        ALTER TABLE cloudhelm.agent_sessions
            ADD COLUMN last_stream_seq bigint DEFAULT 0 NOT NULL,
            ADD COLUMN archived_stream_seq bigint DEFAULT 0 NOT NULL,
            ADD COLUMN stream_retained_from bigint DEFAULT 0 NOT NULL,
            ADD COLUMN last_input_tokens integer,
            ADD COLUMN last_cached_input_tokens integer,
            ADD COLUMN last_cache_write_tokens integer,
            ADD COLUMN last_output_tokens integer,
            ADD COLUMN last_ttft_ms integer,
            ADD COLUMN last_generation_ms integer
        """
    )
    op.execute(
        """
        UPDATE cloudhelm.agent_sessions AS s
        SET
            last_stream_seq = agg.max_seq,
            archived_stream_seq = CASE
                WHEN EXISTS (
                    SELECT 1
                    FROM cloudhelm.agent_runs AS r
                    WHERE r.session_id = s.session_id
                      AND r.state IN ('queued', 'running')
                ) THEN 0
                ELSE agg.max_seq
            END
        FROM (
            SELECT session_id, MAX(session_seq) AS max_seq
            FROM cloudhelm.agent_run_stream_chunks
            GROUP BY session_id
        ) AS agg
        WHERE s.session_id = agg.session_id
        """
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.agent_sessions
            ADD CONSTRAINT ck_agent_sessions_stream_cursors_nonnegative CHECK (
                last_stream_seq >= 0
                AND archived_stream_seq >= 0
                AND stream_retained_from >= 0
            ),
            ADD CONSTRAINT ck_agent_sessions_last_request_metrics_nonnegative CHECK (
                (last_input_tokens IS NULL OR last_input_tokens >= 0)
                AND (last_cached_input_tokens IS NULL OR last_cached_input_tokens >= 0)
                AND (last_cache_write_tokens IS NULL OR last_cache_write_tokens >= 0)
                AND (last_output_tokens IS NULL OR last_output_tokens >= 0)
                AND (last_ttft_ms IS NULL OR last_ttft_ms >= 0)
                AND (last_generation_ms IS NULL OR last_generation_ms >= 0)
            )
        """
    )

    op.execute(
        """
        ALTER TABLE cloudhelm.agent_histories
            DROP CONSTRAINT ck_agent_histories_value_bounded,
            ADD CONSTRAINT ck_agent_histories_value_bounded
                CHECK (octet_length(value_json::text) <= 4194304)
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE cloudhelm.agent_histories
        SET value_json = '[]'::jsonb
        WHERE octet_length(value_json::text) > 262144
        """
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.agent_histories
            DROP CONSTRAINT ck_agent_histories_value_bounded,
            ADD CONSTRAINT ck_agent_histories_value_bounded
                CHECK (octet_length(value_json::text) <= 262144)
        """
    )

    op.execute(
        """
        ALTER TABLE cloudhelm.agent_sessions
            DROP CONSTRAINT IF EXISTS ck_agent_sessions_last_request_metrics_nonnegative,
            DROP CONSTRAINT IF EXISTS ck_agent_sessions_stream_cursors_nonnegative,
            DROP COLUMN IF EXISTS last_generation_ms,
            DROP COLUMN IF EXISTS last_ttft_ms,
            DROP COLUMN IF EXISTS last_output_tokens,
            DROP COLUMN IF EXISTS last_cache_write_tokens,
            DROP COLUMN IF EXISTS last_cached_input_tokens,
            DROP COLUMN IF EXISTS last_input_tokens,
            DROP COLUMN IF EXISTS stream_retained_from,
            DROP COLUMN IF EXISTS archived_stream_seq,
            DROP COLUMN IF EXISTS last_stream_seq
        """
    )

    op.execute(
        """
        DELETE FROM cloudhelm.agent_run_stream_chunks
        WHERE seq > 4096
        """
    )
    op.drop_index(
        "uq_agent_run_stream_chunks_session_seq",
        table_name="agent_run_stream_chunks",
        schema="cloudhelm",
        if_exists=True,
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.agent_run_stream_chunks
            DROP CONSTRAINT IF EXISTS ck_agent_run_stream_chunks_session_seq_positive,
            DROP CONSTRAINT IF EXISTS fk_agent_run_stream_chunks_session_id_agent_sessions,
            DROP CONSTRAINT IF EXISTS ck_agent_run_stream_chunks_seq_positive,
            DROP COLUMN IF EXISTS session_seq,
            DROP COLUMN IF EXISTS session_id,
            ADD CONSTRAINT ck_agent_run_stream_chunks_seq_bounded CHECK (seq BETWEEN 1 AND 4096)
        """
    )
