"""Independent Runner enrollment and the hand-off of original build Operations."""

from alembic import op

revision = "0023_d04_runner_channel"
down_revision = "0022_d01_live_reservations"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE cloudhelm.resource_runner_credentials (
        credential_id VARCHAR(160) NOT NULL,
        host_resource_pool_id VARCHAR(160) NOT NULL,
        token_digest BYTEA NOT NULL,
        expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
        revoked BOOLEAN NOT NULL DEFAULT false,
        lock_revision INTEGER NOT NULL DEFAULT 0,
        CONSTRAINT pk_resource_runner_credentials PRIMARY KEY (credential_id),
        CONSTRAINT uq_resource_runner_credentials_token_digest UNIQUE (token_digest),
        CONSTRAINT fk_resource_runner_credentials_host_resource_pool_id_resource_pools
            FOREIGN KEY (host_resource_pool_id) REFERENCES cloudhelm.resource_pools (host_resource_pool_id)
    )""")
    op.execute("""CREATE TABLE cloudhelm.build_runner_dispatches (
        operation_id VARCHAR(160) NOT NULL,
        executor_instance_id VARCHAR(160) NOT NULL,
        submission_json JSONB NOT NULL,
        stop_json JSONB,
        acceptance_json JSONB,
        state VARCHAR(16) NOT NULL DEFAULT 'open',
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        CONSTRAINT pk_build_runner_dispatches PRIMARY KEY (operation_id),
        CONSTRAINT fk_build_runner_dispatches_operation_id_build_runs
            FOREIGN KEY (operation_id) REFERENCES cloudhelm.build_runs (operation_id),
        CONSTRAINT fk_build_runner_dispatches_executor_instance_id_resource_runners
            FOREIGN KEY (executor_instance_id) REFERENCES cloudhelm.resource_runners (executor_instance_id),
        CONSTRAINT ck_build_runner_dispatches_state CHECK (state IN ('open', 'closed')),
        CONSTRAINT ck_build_runner_dispatches_bounded_submission
            CHECK (octet_length(submission_json::text) <= 131072)
    )""")
    op.execute("""CREATE INDEX ix_build_runner_dispatches_open
        ON cloudhelm.build_runner_dispatches (executor_instance_id) WHERE state = 'open'""")
    op.execute("""CREATE TABLE cloudhelm.build_runner_inspections (
        position BIGINT GENERATED ALWAYS AS IDENTITY,
        operation_id VARCHAR(160) NOT NULL,
        value_json JSONB NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        CONSTRAINT pk_build_runner_inspections PRIMARY KEY (position),
        CONSTRAINT fk_build_runner_inspections_operation_id_build_runner_dispatches
            FOREIGN KEY (operation_id) REFERENCES cloudhelm.build_runner_dispatches (operation_id),
        CONSTRAINT ck_build_runner_inspections_bounded_payload
            CHECK (octet_length(value_json::text) <= 65536)
    )""")
    op.execute("""CREATE INDEX ix_build_runner_inspections_operation
        ON cloudhelm.build_runner_inspections (operation_id, position)""")


def downgrade():
    raise RuntimeError("runner_channel_reconciliation_required")
