"""Add bounded ephemeral display stream chunks for live Agent Run streaming."""

from alembic import op

revision = "0025_p2_agent_run_stream"
down_revision = "0024_p2_model_configs"
branch_labels = depends_on = None


def upgrade():
    op.execute("""ALTER TABLE cloudhelm.agent_runs
        ADD COLUMN cancel_requested_at TIMESTAMP WITH TIME ZONE,
        ADD COLUMN cancel_reason VARCHAR(256)
    """)
    op.execute("""CREATE TABLE cloudhelm.agent_run_stream_chunks (
        run_id VARCHAR(160) NOT NULL,
        seq INTEGER NOT NULL,
        kind VARCHAR(32) NOT NULL,
        payload_json JSONB NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        CONSTRAINT pk_agent_run_stream_chunks PRIMARY KEY (run_id, seq),
        CONSTRAINT fk_agent_run_stream_chunks_run_id_agent_runs
            FOREIGN KEY (run_id) REFERENCES cloudhelm.agent_runs (run_id),
        CONSTRAINT ck_agent_run_stream_chunks_seq_bounded CHECK (seq BETWEEN 1 AND 512),
        CONSTRAINT ck_agent_run_stream_chunks_kind CHECK (kind IN (
            'request_started', 'thinking_delta', 'text_delta',
            'tool_call', 'tool_result', 'handoff_started', 'truncated'
        )),
        CONSTRAINT ck_agent_run_stream_chunks_payload_bounded
            CHECK (octet_length(payload_json::text) <= 4096)
    )""")


def downgrade():
    raise RuntimeError("agent_run_stream_downgrade_requires_reconciliation")
