"""新增独立源码验证表（source_verifications）及项目/版本查询索引。"""

from alembic import op

revision = "0007_source_verifications"
down_revision = "0006_stream_context_and_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE cloudhelm.source_verifications (
            verification_id character varying(160) NOT NULL,
            project_id character varying(160) NOT NULL,
            source_id character varying(160) NOT NULL,
            source_revision_id character varying(160) NOT NULL,
            mode character varying(32) NOT NULL,
            status character varying(16) DEFAULT 'queued' NOT NULL,
            commands_json jsonb DEFAULT '[]'::jsonb NOT NULL,
            prompt character varying(4096),
            build_operation_id character varying(160),
            acceptance_id character varying(160),
            delivery_id character varying(160),
            summary_json jsonb DEFAULT '{}'::jsonb NOT NULL,
            output_markdown text,
            error_code character varying(160),
            command_id character varying(160) NOT NULL,
            authorization_decision_id character varying(160) NOT NULL,
            created_at timestamp with time zone DEFAULT now() NOT NULL,
            updated_at timestamp with time zone DEFAULT now() NOT NULL,
            finished_at timestamp with time zone,
            CONSTRAINT pk_source_verifications PRIMARY KEY (verification_id),
            CONSTRAINT uq_source_verifications_command_id UNIQUE (command_id),
            CONSTRAINT ck_source_verifications_source_verification_mode
                CHECK (mode IN ('acceptance', 'commands', 'ai_review')),
            CONSTRAINT ck_source_verifications_source_verification_status
                CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
            CONSTRAINT ck_source_verifications_source_verification_commands_bounded CHECK (
                jsonb_typeof(commands_json) = 'array' AND octet_length(commands_json::text) <= 16384
            ),
            CONSTRAINT ck_source_verifications_source_verification_summary_bounded CHECK (
                jsonb_typeof(summary_json) = 'object' AND octet_length(summary_json::text) <= 131072
            ),
            CONSTRAINT fk_source_verifications_project_id_projects
                FOREIGN KEY (project_id) REFERENCES cloudhelm.projects (project_id),
            CONSTRAINT fk_source_verifications_source_revision_id_source_revisions
                FOREIGN KEY (source_revision_id) REFERENCES cloudhelm.source_revisions (source_revision_id),
            CONSTRAINT fk_source_verifications_build_operation_id_build_runs
                FOREIGN KEY (build_operation_id) REFERENCES cloudhelm.build_runs (operation_id),
            CONSTRAINT fk_source_verifications_acceptance_id_source_acceptances
                FOREIGN KEY (acceptance_id) REFERENCES cloudhelm.source_acceptances (acceptance_id),
            CONSTRAINT fk_source_verifications_delivery_id_project_deliveries
                FOREIGN KEY (delivery_id) REFERENCES cloudhelm.project_deliveries (delivery_id),
            CONSTRAINT fk_source_verifications_command_id_commands
                FOREIGN KEY (command_id) REFERENCES cloudhelm.commands (command_id)
                DEFERRABLE INITIALLY DEFERRED,
            CONSTRAINT fk_source_verifications_authorization_decision_id_audit_records
                FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records (decision_id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_source_verifications_project_created
            ON cloudhelm.source_verifications (project_id, created_at DESC, verification_id DESC)
        """
    )
    op.execute(
        """
        CREATE INDEX ix_source_verifications_project_source
            ON cloudhelm.source_verifications (project_id, source_revision_id, created_at DESC)
        """
    )


def downgrade() -> None:
    raise RuntimeError("database_migration_downgrade_unsupported")
