"""升级为连续会话、运行中引导/排队输入、完整工具记录与动态子会话结构，清理旧协作表列。"""

from alembic import op

revision = "0004_agent_harness_threads"
down_revision = "0003_user_login_and_pairing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE cloudhelm.agent_sessions
            ADD COLUMN parent_session_id character varying(160),
            ADD COLUMN session_kind character varying(24) DEFAULT 'primary' NOT NULL,
            ADD COLUMN title character varying(160),
            ADD COLUMN last_activity_at timestamp with time zone DEFAULT now() NOT NULL,
            ADD COLUMN last_context_tokens integer,
            ADD COLUMN last_context_window_tokens integer,
            ADD COLUMN last_output_tps numeric(12, 2)
        """
    )
    op.execute(
        """
        UPDATE cloudhelm.agent_sessions
        SET
            session_kind = CASE
                WHEN analysis_id IS NOT NULL OR incident_id IS NOT NULL THEN 'specialist'
                ELSE 'primary'
            END,
            last_activity_at = created_at
        """
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.agent_sessions
            ALTER COLUMN state TYPE character varying(24),
            DROP CONSTRAINT ck_agent_sessions_state,
            ADD CONSTRAINT fk_agent_sessions_parent_session_id_agent_sessions
                FOREIGN KEY (parent_session_id) REFERENCES cloudhelm.agent_sessions (session_id),
            ADD CONSTRAINT ck_agent_sessions_state CHECK (
                state IN (
                    'idle', 'queued', 'running', 'waiting_input',
                    'waiting_external', 'paused', 'failed', 'completed'
                )
            ),
            ADD CONSTRAINT ck_agent_sessions_session_kind CHECK (
                session_kind IN ('primary', 'subagent_write', 'subagent_readonly', 'specialist')
            ),
            ADD CONSTRAINT ck_agent_sessions_parent_distinct CHECK (
                parent_session_id IS NULL OR parent_session_id <> session_id
            ),
            ADD CONSTRAINT ck_agent_sessions_context_metrics_nonnegative CHECK (
                (last_context_tokens IS NULL OR last_context_tokens >= 0)
                AND (last_context_window_tokens IS NULL OR last_context_window_tokens >= 1)
                AND (last_output_tps IS NULL OR last_output_tps >= 0)
            )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_agent_sessions_parent_session_id
            ON cloudhelm.agent_sessions (parent_session_id)
        """
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.agent_run_stream_chunks
            DROP CONSTRAINT ck_agent_run_stream_chunks_kind,
            DROP CONSTRAINT ck_agent_run_stream_chunks_payload_bounded,
            ADD CONSTRAINT ck_agent_run_stream_chunks_kind CHECK (
                kind IN (
                    'request_started', 'thinking_delta', 'text_delta', 'tool_call', 'tool_result',
                    'handoff_started', 'user_message', 'input_queue', 'subagent', 'metrics',
                    'status', 'truncated'
                )
            ),
            ADD CONSTRAINT ck_agent_run_stream_chunks_payload_bounded CHECK (
                octet_length(payload_json::text) <= 16384
            )
        """
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.tasks
            DROP CONSTRAINT ck_tasks_task_collaboration_mode,
            DROP COLUMN collaboration_mode
        """
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.projects
            DROP CONSTRAINT ck_projects_project_default_collaboration_mode,
            DROP COLUMN default_collaboration_mode
        """
    )
    op.execute("DROP INDEX IF EXISTS cloudhelm.ix_interface_change_notices_recipient_state")
    op.execute("DROP INDEX IF EXISTS cloudhelm.ix_interface_change_proposals_task_state")
    op.execute("DROP INDEX IF EXISTS cloudhelm.ix_interface_change_proposals_task_created")
    op.execute("DROP INDEX IF EXISTS cloudhelm.ix_agent_inbox_deliveries_recipient_state")
    op.execute("DROP INDEX IF EXISTS cloudhelm.uq_agent_messages_answer")
    op.execute("DROP TABLE IF EXISTS cloudhelm.interface_change_notices")
    op.execute("DROP TABLE IF EXISTS cloudhelm.interface_change_proposals")
    op.execute("DROP TABLE IF EXISTS cloudhelm.agent_inbox_deliveries")
    op.execute("DROP TABLE IF EXISTS cloudhelm.agent_messages")
    op.execute(
        """
        CREATE TABLE cloudhelm.agent_session_inputs (
            input_id character varying(160) NOT NULL,
            session_id character varying(160) NOT NULL,
            task_id character varying(160) NOT NULL,
            source_command_id character varying(160),
            sender_kind character varying(24) DEFAULT 'human' NOT NULL,
            sender_id character varying(160) NOT NULL,
            mode character varying(16) NOT NULL,
            interrupt_streaming boolean DEFAULT false NOT NULL,
            content character varying(16384) NOT NULL,
            model_override_json jsonb,
            state character varying(16) DEFAULT 'pending' NOT NULL,
            consumed_by_run_id character varying(160),
            created_at timestamp with time zone DEFAULT now() NOT NULL,
            updated_at timestamp with time zone DEFAULT now() NOT NULL,
            consumed_at timestamp with time zone,
            CONSTRAINT pk_agent_session_inputs PRIMARY KEY (input_id),
            CONSTRAINT fk_agent_session_inputs_session_id_agent_sessions
                FOREIGN KEY (session_id) REFERENCES cloudhelm.agent_sessions (session_id),
            CONSTRAINT fk_agent_session_inputs_task_id_tasks
                FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks (task_id),
            CONSTRAINT fk_agent_session_inputs_source_command_id_commands
                FOREIGN KEY (source_command_id) REFERENCES cloudhelm.commands (command_id)
                DEFERRABLE INITIALLY DEFERRED,
            CONSTRAINT fk_agent_session_inputs_consumed_by_run_id_agent_runs
                FOREIGN KEY (consumed_by_run_id) REFERENCES cloudhelm.agent_runs (run_id),
            CONSTRAINT ck_agent_session_inputs_sender_kind
                CHECK (sender_kind IN ('human', 'parent_agent')),
            CONSTRAINT ck_agent_session_inputs_mode
                CHECK (mode IN ('steer', 'queue')),
            CONSTRAINT ck_agent_session_inputs_interrupt_only_steer
                CHECK (mode = 'steer' OR NOT interrupt_streaming),
            CONSTRAINT ck_agent_session_inputs_content_length
                CHECK (length(content) BETWEEN 1 AND 16384),
            CONSTRAINT ck_agent_session_inputs_model_override_bounded
                CHECK (model_override_json IS NULL OR octet_length(model_override_json::text) <= 4096),
            CONSTRAINT ck_agent_session_inputs_state
                CHECK (state IN ('pending', 'injected', 'consumed', 'cancelled'))
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_agent_session_inputs_session_state_created
            ON cloudhelm.agent_session_inputs (session_id, state, created_at, input_id)
        """
    )
    op.execute(
        """
        CREATE TABLE cloudhelm.agent_tool_io (
            session_id character varying(160) NOT NULL,
            tool_call_id character varying(160) NOT NULL,
            run_id character varying(160) NOT NULL,
            task_id character varying(160),
            tool_name character varying(128) NOT NULL,
            action character varying(128) NOT NULL,
            display_kind character varying(16) NOT NULL,
            arguments_json jsonb NOT NULL,
            output_json jsonb,
            ok boolean,
            duration_ms integer,
            truncated boolean DEFAULT false NOT NULL,
            created_at timestamp with time zone DEFAULT now() NOT NULL,
            finished_at timestamp with time zone,
            CONSTRAINT pk_agent_tool_io PRIMARY KEY (session_id, tool_call_id),
            CONSTRAINT fk_agent_tool_io_session_id_agent_sessions
                FOREIGN KEY (session_id) REFERENCES cloudhelm.agent_sessions (session_id),
            CONSTRAINT fk_agent_tool_io_run_id_agent_runs
                FOREIGN KEY (run_id) REFERENCES cloudhelm.agent_runs (run_id),
            CONSTRAINT fk_agent_tool_io_task_id_tasks
                FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks (task_id),
            CONSTRAINT ck_agent_tool_io_display_kind
                CHECK (display_kind IN ('diff', 'terminal', 'code', 'search', 'subagent', 'json')),
            CONSTRAINT ck_agent_tool_io_arguments_bounded
                CHECK (octet_length(arguments_json::text) <= 65536),
            CONSTRAINT ck_agent_tool_io_output_bounded
                CHECK (output_json IS NULL OR octet_length(output_json::text) <= 65536),
            CONSTRAINT ck_agent_tool_io_duration_nonnegative
                CHECK (duration_ms IS NULL OR duration_ms >= 0)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_agent_tool_io_created_at
            ON cloudhelm.agent_tool_io (created_at)
        """
    )
    op.execute(
        """
        CREATE INDEX ix_agent_tool_io_run_id
            ON cloudhelm.agent_tool_io (run_id, created_at)
        """
    )
    op.execute(
        """
        CREATE TABLE cloudhelm.agent_session_turns (
            session_id character varying(160) NOT NULL,
            turn_seq bigint NOT NULL,
            run_id character varying(160),
            kind character varying(24) NOT NULL,
            input_id character varying(160),
            tool_call_id character varying(160),
            child_session_id character varying(160),
            payload_json jsonb NOT NULL,
            created_at timestamp with time zone DEFAULT now() NOT NULL,
            CONSTRAINT pk_agent_session_turns PRIMARY KEY (session_id, turn_seq),
            CONSTRAINT fk_agent_session_turns_session_id_agent_sessions
                FOREIGN KEY (session_id) REFERENCES cloudhelm.agent_sessions (session_id),
            CONSTRAINT fk_agent_session_turns_run_id_agent_runs
                FOREIGN KEY (run_id) REFERENCES cloudhelm.agent_runs (run_id),
            CONSTRAINT fk_agent_session_turns_input_id_agent_session_inputs
                FOREIGN KEY (input_id) REFERENCES cloudhelm.agent_session_inputs (input_id),
            CONSTRAINT fk_agent_session_turns_child_session_id_agent_sessions
                FOREIGN KEY (child_session_id) REFERENCES cloudhelm.agent_sessions (session_id),
            CONSTRAINT ck_agent_session_turns_turn_seq_positive
                CHECK (turn_seq >= 1),
            CONSTRAINT ck_agent_session_turns_kind
                CHECK (kind IN (
                    'user_message', 'steer_message', 'thinking', 'assistant_text',
                    'tool_call', 'subagent_event', 'system_notice', 'status_card'
                )),
            CONSTRAINT ck_agent_session_turns_payload_bounded
                CHECK (octet_length(payload_json::text) <= 65536)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_agent_session_turns_session_created
            ON cloudhelm.agent_session_turns (session_id, created_at, turn_seq)
        """
    )


def downgrade() -> None:
    raise RuntimeError("database_migration_downgrade_unsupported")
