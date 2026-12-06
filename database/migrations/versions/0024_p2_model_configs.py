"""Add global and project-scoped custom model configurations and encrypted secret versions."""

from alembic import op

revision = "0024_p2_model_configs"
down_revision = "0023_d04_runner_channel"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE cloudhelm.model_config_secrets (
        secret_version_id VARCHAR(160) NOT NULL,
        scope_kind VARCHAR(16) NOT NULL,
        project_id VARCHAR(160),
        config_id VARCHAR(80) NOT NULL,
        algorithm VARCHAR(32) NOT NULL,
        nonce BYTEA NOT NULL,
        ciphertext BYTEA NOT NULL,
        tag BYTEA NOT NULL,
        key_hint VARCHAR(32) NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'active',
        created_by_user_id VARCHAR(160) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        CONSTRAINT pk_model_config_secrets PRIMARY KEY (secret_version_id),
        CONSTRAINT fk_model_config_secrets_project_id_projects
            FOREIGN KEY (project_id) REFERENCES cloudhelm.projects (project_id),
        CONSTRAINT fk_model_config_secrets_created_by_user_id_users
            FOREIGN KEY (created_by_user_id) REFERENCES cloudhelm.users (user_id),
        CONSTRAINT ck_model_config_secrets_scope_kind CHECK (scope_kind IN ('global', 'project')),
        CONSTRAINT ck_model_config_secrets_scope_project_binding CHECK (
            (scope_kind = 'global' AND project_id IS NULL)
            OR (scope_kind = 'project' AND project_id IS NOT NULL)
        ),
        CONSTRAINT ck_model_config_secrets_status CHECK (status IN ('active', 'revoked')),
        CONSTRAINT ck_model_config_secrets_nonce_length CHECK (octet_length(nonce) = 16),
        CONSTRAINT ck_model_config_secrets_ciphertext_bounded CHECK (octet_length(ciphertext) BETWEEN 1 AND 8192),
        CONSTRAINT ck_model_config_secrets_tag_length CHECK (octet_length(tag) = 32)
    )""")
    op.execute("""CREATE INDEX ix_model_config_secrets_scope_config
        ON cloudhelm.model_config_secrets (scope_kind, project_id, config_id)""")

    op.execute("""CREATE TABLE cloudhelm.model_config_revisions (
        config_id VARCHAR(80) NOT NULL,
        revision BIGINT NOT NULL,
        scope_kind VARCHAR(16) NOT NULL,
        project_id VARCHAR(160),
        display_name VARCHAR(160) NOT NULL,
        api_protocol VARCHAR(32) NOT NULL,
        base_url VARCHAR(512) NOT NULL,
        auth_mode VARCHAR(16) NOT NULL,
        secret_version_id VARCHAR(160),
        key_file_path VARCHAR(512),
        request_options_json JSONB NOT NULL,
        models_json JSONB NOT NULL,
        default_model_name VARCHAR(160) NOT NULL,
        price_revision VARCHAR(80) NOT NULL,
        enabled BOOLEAN NOT NULL DEFAULT true,
        created_by_user_id VARCHAR(160) NOT NULL,
        source_command_id VARCHAR(160),
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        CONSTRAINT pk_model_config_revisions PRIMARY KEY (config_id, revision),
        CONSTRAINT fk_model_config_revisions_project_id_projects
            FOREIGN KEY (project_id) REFERENCES cloudhelm.projects (project_id),
        CONSTRAINT fk_model_config_revisions_secret_version_id_model_config_secrets
            FOREIGN KEY (secret_version_id) REFERENCES cloudhelm.model_config_secrets (secret_version_id),
        CONSTRAINT fk_model_config_revisions_created_by_user_id_users
            FOREIGN KEY (created_by_user_id) REFERENCES cloudhelm.users (user_id),
        CONSTRAINT ck_model_config_revisions_revision_positive CHECK (revision BETWEEN 1 AND 9007199254740991),
        CONSTRAINT ck_model_config_revisions_scope_kind CHECK (scope_kind IN ('global', 'project')),
        CONSTRAINT ck_model_config_revisions_scope_project_binding CHECK (
            (scope_kind = 'global' AND project_id IS NULL)
            OR (scope_kind = 'project' AND project_id IS NOT NULL)
        ),
        CONSTRAINT ck_model_config_revisions_api_protocol
            CHECK (api_protocol IN ('openai_responses', 'openai_chat_completions')),
        CONSTRAINT ck_model_config_revisions_auth_mode CHECK (auth_mode IN ('secret_store', 'key_file', 'none')),
        CONSTRAINT ck_model_config_revisions_auth_binding CHECK (
            (auth_mode = 'secret_store' AND secret_version_id IS NOT NULL AND key_file_path IS NULL)
            OR (auth_mode = 'key_file' AND key_file_path IS NOT NULL AND secret_version_id IS NULL)
            OR (auth_mode = 'none' AND secret_version_id IS NULL AND key_file_path IS NULL)
        ),
        CONSTRAINT ck_model_config_revisions_request_options_bounded
            CHECK (octet_length(request_options_json::text) <= 4096),
        CONSTRAINT ck_model_config_revisions_models_bounded
            CHECK (octet_length(models_json::text) <= 65536)
    )""")
    op.execute("""CREATE INDEX ix_model_config_revisions_scope
        ON cloudhelm.model_config_revisions (scope_kind, project_id, config_id, revision DESC)""")

    op.execute("""CREATE TABLE cloudhelm.model_config_defaults (
        scope_key VARCHAR(200) NOT NULL,
        scope_kind VARCHAR(16) NOT NULL,
        project_id VARCHAR(160),
        config_id VARCHAR(80) NOT NULL,
        updated_by_user_id VARCHAR(160) NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        CONSTRAINT pk_model_config_defaults PRIMARY KEY (scope_key),
        CONSTRAINT fk_model_config_defaults_project_id_projects
            FOREIGN KEY (project_id) REFERENCES cloudhelm.projects (project_id),
        CONSTRAINT fk_model_config_defaults_updated_by_user_id_users
            FOREIGN KEY (updated_by_user_id) REFERENCES cloudhelm.users (user_id),
        CONSTRAINT ck_model_config_defaults_scope_kind CHECK (scope_kind IN ('global', 'project')),
        CONSTRAINT ck_model_config_defaults_scope_key_binding CHECK (
            (scope_kind = 'global' AND project_id IS NULL AND scope_key = 'global')
            OR (scope_kind = 'project' AND project_id IS NOT NULL AND scope_key = 'project:' || project_id)
        )
    )""")

    op.execute("""CREATE TABLE cloudhelm.model_config_commands (
        command_id VARCHAR(160) NOT NULL,
        scope_key VARCHAR(200) NOT NULL,
        user_id VARCHAR(160) NOT NULL,
        action VARCHAR(48) NOT NULL,
        idempotency_key VARCHAR(160) NOT NULL,
        request_digest VARCHAR(71) NOT NULL,
        status_code SMALLINT NOT NULL,
        result_json JSONB NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        CONSTRAINT pk_model_config_commands PRIMARY KEY (command_id),
        CONSTRAINT fk_model_config_commands_user_id_users
            FOREIGN KEY (user_id) REFERENCES cloudhelm.users (user_id),
        CONSTRAINT uq_model_config_commands_scope_key
            UNIQUE (scope_key, user_id, action, idempotency_key),
        CONSTRAINT ck_model_config_commands_result_status CHECK (status_code >= 200 AND status_code < 500),
        CONSTRAINT ck_model_config_commands_result_bounded CHECK (octet_length(result_json::text) <= 65536)
    )""")


def downgrade():
    raise RuntimeError("model_config_downgrade_requires_reconciliation")
