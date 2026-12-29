"""Persistent Agent sessions, bounded runs, request reservations and histories."""

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, Numeric,
    String, Table, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata


agent_sessions = Table(
    "agent_sessions", metadata,
    Column("session_id", String(160), primary_key=True),
    Column("parent_session_id", String(160), ForeignKey("cloudhelm.agent_sessions.session_id")),
    Column("session_kind", String(24), nullable=False, server_default="primary"),
    Column("title", String(160)),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id")),
    Column("work_item_id", String(160)),
    Column("analysis_id", String(160), ForeignKey("cloudhelm.deployment_analyses.analysis_id"), unique=True),
    Column("incident_id", String(160), ForeignKey("cloudhelm.incident_investigations.incident_id"), index=True),
    Column("source_command_id", String(160), ForeignKey(
        "cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED",
    ), nullable=False),
    Column("version", BigInteger, nullable=False, server_default="0"),
    Column("auto_continue_rounds", Integer, nullable=False, server_default="0"),
    Column("state", String(24), nullable=False, server_default="idle"),
    Column("epoch_id", String(160), nullable=False),
    Column("history_key", String(71)),
    Column("last_activity_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("last_context_tokens", Integer),
    Column("last_context_window_tokens", Integer),
    Column("last_output_tps", Numeric(12, 2)),
    Column("last_stream_seq", BigInteger, nullable=False, server_default="0"),
    Column("archived_stream_seq", BigInteger, nullable=False, server_default="0"),
    Column("stream_retained_from", BigInteger, nullable=False, server_default="0"),
    Column("last_input_tokens", Integer),
    Column("last_cached_input_tokens", Integer),
    Column("last_cache_write_tokens", Integer),
    Column("last_output_tokens", Integer),
    Column("last_ttft_ms", Integer),
    Column("last_generation_ms", Integer),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("deleted_at", DateTime(timezone=True)),
    ForeignKeyConstraint(["task_id", "work_item_id"],
                         ["cloudhelm.work_items.task_id", "cloudhelm.work_items.work_item_id"]),
    CheckConstraint("num_nonnulls(work_item_id, analysis_id, incident_id) = 1 "
                    "AND (task_id IS NULL) = (work_item_id IS NULL)", name="owner"),
    CheckConstraint("version BETWEEN 0 AND 9007199254740991", name="version"),
    CheckConstraint(
        "state IN ('idle', 'queued', 'running', 'waiting_input', 'waiting_external', 'paused', 'failed', 'completed')",
        name="state",
    ),
    CheckConstraint(
        "session_kind IN ('primary', 'subagent_write', 'subagent_readonly', 'specialist')",
        name="session_kind",
    ),
    CheckConstraint("parent_session_id IS NULL OR parent_session_id <> session_id", name="parent_distinct"),
    CheckConstraint(
        "(last_context_tokens IS NULL OR last_context_tokens >= 0) "
        "AND (last_context_window_tokens IS NULL OR last_context_window_tokens >= 1) "
        "AND (last_output_tps IS NULL OR last_output_tps >= 0)",
        name="context_metrics_nonnegative",
    ),
    CheckConstraint(
        "last_stream_seq >= 0 AND archived_stream_seq >= 0 AND stream_retained_from >= 0",
        name="stream_cursors_nonnegative",
    ),
    CheckConstraint(
        "(last_input_tokens IS NULL OR last_input_tokens >= 0) "
        "AND (last_cached_input_tokens IS NULL OR last_cached_input_tokens >= 0) "
        "AND (last_cache_write_tokens IS NULL OR last_cache_write_tokens >= 0) "
        "AND (last_output_tokens IS NULL OR last_output_tokens >= 0) "
        "AND (last_ttft_ms IS NULL OR last_ttft_ms >= 0) "
        "AND (last_generation_ms IS NULL OR last_generation_ms >= 0)",
        name="last_request_metrics_nonnegative",
    ),
)
Index("ix_agent_sessions_parent_session_id", agent_sessions.c.parent_session_id)

agent_runs = Table(
    "agent_runs", metadata,
    Column("run_id", String(160), primary_key=True),
    Column("session_id", String(160), ForeignKey("cloudhelm.agent_sessions.session_id"), nullable=False),
    Column("source_command_id", String(160), ForeignKey(
        "cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED",
    ), nullable=False),
    Column("workflow_id", String(160), nullable=False, unique=True),
    Column("request_digest", String(71), nullable=False),
    Column("start_json", JSONB, nullable=False),
    Column("state", String(16), nullable=False, server_default="queued"),
    Column("request_count", Integer, nullable=False, server_default="0"),
    Column("reserved_cost", Numeric(28, 12), nullable=False, server_default="0"),
    Column("started_at", DateTime(timezone=True)),
    Column("deadline_at", DateTime(timezone=True)),
    Column("cancel_requested_at", DateTime(timezone=True)),
    Column("cancel_reason", String(256)),
    Column("result_json", JSONB(none_as_null=True)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("state IN ('queued', 'running', 'succeeded', 'failed', 'interrupted')", name="state"),
    CheckConstraint("octet_length(start_json::text) <= 65536", name="start_bounded"),
    CheckConstraint("octet_length(result_json::text) <= 16384", name="result_bounded"),
    CheckConstraint("request_count >= 0 AND reserved_cost >= 0", name="admission_totals"),
)
Index(
    "uq_agent_runs_active_session", agent_runs.c.session_id, unique=True,
    postgresql_where=text("state IN ('queued', 'running')"),
)

agent_model_requests = Table(
    "agent_model_requests", metadata,
    Column("request_record_id", String(160), primary_key=True),
    Column("run_id", String(160), ForeignKey("cloudhelm.agent_runs.run_id"), nullable=False),
    Column("emergency_budget_id", String(160), ForeignKey("cloudhelm.emergency_budgets.budget_id")),
    Column("request_sequence", Integer, nullable=False),
    Column("body_digest", String(71), nullable=False),
    Column("body_bytes", Integer, nullable=False),
    Column("reserved_cost", Numeric(28, 12), nullable=False),
    Column("state", String(16), nullable=False, server_default="unknown"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("run_id", "request_sequence", name="uq_agent_model_requests_run_sequence"),
    CheckConstraint("state = 'unknown'", name="state"),
    CheckConstraint("request_sequence >= 0 AND body_bytes >= 0 AND reserved_cost >= 0", name="admission_values"),
)

agent_histories = Table(
    "agent_histories", metadata,
    Column("history_key", String(71), primary_key=True),
    Column("session_id", String(160), ForeignKey("cloudhelm.agent_sessions.session_id"), primary_key=True),
    Column("value_json", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("octet_length(value_json::text) <= 4194304", name="value_bounded"),
)

agent_run_stream_chunks = Table(
    "agent_run_stream_chunks", metadata,
    Column("run_id", String(160), ForeignKey("cloudhelm.agent_runs.run_id"), primary_key=True),
    Column("seq", Integer, primary_key=True),
    Column("session_id", String(160), ForeignKey("cloudhelm.agent_sessions.session_id"), nullable=False),
    Column("session_seq", BigInteger, nullable=False),
    Column("kind", String(32), nullable=False),
    Column("payload_json", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("seq >= 1", name="seq_positive"),
    CheckConstraint("session_seq >= 1", name="session_seq_positive"),
    CheckConstraint(
        "kind IN ('request_started', 'thinking_delta', 'text_delta', 'tool_call', 'tool_result', "
        "'handoff_started', 'user_message', 'input_queue', 'subagent', 'metrics', 'status', 'truncated')",
        name="kind",
    ),
    CheckConstraint("octet_length(payload_json::text) <= 16384", name="payload_bounded"),
)
Index("ix_agent_run_stream_chunks_created_at", agent_run_stream_chunks.c.created_at)
Index(
    "uq_agent_run_stream_chunks_session_seq",
    agent_run_stream_chunks.c.session_id,
    agent_run_stream_chunks.c.session_seq,
    unique=True,
)

agent_session_inputs = Table(
    "agent_session_inputs", metadata,
    Column("input_id", String(160), primary_key=True),
    Column("session_id", String(160), ForeignKey("cloudhelm.agent_sessions.session_id"), nullable=False),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id"), nullable=False),
    Column("source_command_id", String(160), ForeignKey(
        "cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED",
    )),
    Column("sender_kind", String(24), nullable=False, server_default="human"),
    Column("sender_id", String(160), nullable=False),
    Column("mode", String(16), nullable=False),
    Column("interrupt_streaming", Boolean, nullable=False, server_default="false"),
    Column("content", String(16384), nullable=False),
    Column("model_override_json", JSONB(none_as_null=True)),
    Column("state", String(16), nullable=False, server_default="pending"),
    Column("consumed_by_run_id", String(160), ForeignKey("cloudhelm.agent_runs.run_id")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("consumed_at", DateTime(timezone=True)),
    CheckConstraint("sender_kind IN ('human', 'parent_agent')", name="sender_kind"),
    CheckConstraint("mode IN ('steer', 'queue')", name="mode"),
    CheckConstraint("mode = 'steer' OR NOT interrupt_streaming", name="interrupt_only_steer"),
    CheckConstraint("length(content) BETWEEN 1 AND 16384", name="content_length"),
    CheckConstraint(
        "model_override_json IS NULL OR octet_length(model_override_json::text) <= 4096",
        name="model_override_bounded",
    ),
    CheckConstraint("state IN ('pending', 'injected', 'consumed', 'cancelled')", name="state"),
)
Index(
    "ix_agent_session_inputs_session_state_created",
    agent_session_inputs.c.session_id,
    agent_session_inputs.c.state,
    agent_session_inputs.c.created_at,
    agent_session_inputs.c.input_id,
)

agent_tool_io = Table(
    "agent_tool_io", metadata,
    Column("session_id", String(160), ForeignKey("cloudhelm.agent_sessions.session_id"), primary_key=True),
    Column("tool_call_id", String(160), primary_key=True),
    Column("run_id", String(160), ForeignKey("cloudhelm.agent_runs.run_id"), nullable=False),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id")),
    Column("tool_name", String(128), nullable=False),
    Column("action", String(128), nullable=False),
    Column("display_kind", String(16), nullable=False),
    Column("arguments_json", JSONB, nullable=False),
    Column("output_json", JSONB(none_as_null=True)),
    Column("ok", Boolean),
    Column("duration_ms", Integer),
    Column("truncated", Boolean, nullable=False, server_default="false"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
    CheckConstraint(
        "display_kind IN ('diff', 'terminal', 'code', 'search', 'subagent', 'json')",
        name="display_kind",
    ),
    CheckConstraint("octet_length(arguments_json::text) <= 65536", name="arguments_bounded"),
    CheckConstraint(
        "output_json IS NULL OR octet_length(output_json::text) <= 65536",
        name="output_bounded",
    ),
    CheckConstraint("duration_ms IS NULL OR duration_ms >= 0", name="duration_nonnegative"),
)
Index("ix_agent_tool_io_created_at", agent_tool_io.c.created_at)
Index("ix_agent_tool_io_run_id", agent_tool_io.c.run_id, agent_tool_io.c.created_at)

agent_session_turns = Table(
    "agent_session_turns", metadata,
    Column("session_id", String(160), ForeignKey("cloudhelm.agent_sessions.session_id"), primary_key=True),
    Column("turn_seq", BigInteger, primary_key=True),
    Column("run_id", String(160), ForeignKey("cloudhelm.agent_runs.run_id")),
    Column("kind", String(24), nullable=False),
    Column("input_id", String(160), ForeignKey("cloudhelm.agent_session_inputs.input_id")),
    Column("tool_call_id", String(160)),
    Column("child_session_id", String(160), ForeignKey("cloudhelm.agent_sessions.session_id")),
    Column("payload_json", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("turn_seq >= 1", name="turn_seq_positive"),
    CheckConstraint(
        "kind IN ('user_message', 'steer_message', 'thinking', 'assistant_text', "
        "'tool_call', 'subagent_event', 'system_notice', 'status_card')",
        name="kind",
    ),
    CheckConstraint("octet_length(payload_json::text) <= 65536", name="payload_bounded"),
)
Index(
    "ix_agent_session_turns_session_created",
    agent_session_turns.c.session_id,
    agent_session_turns.c.created_at,
    agent_session_turns.c.turn_seq,
)
