"""新增账号密码凭据表与一次性登录配对码表，并允许记录认证类审计。"""

from alembic import op

revision = "0003_user_login_and_pairing"
down_revision = "0002_schema_migration_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE cloudhelm.user_credentials (
            user_id character varying(160) NOT NULL,
            username character varying(160) NOT NULL,
            password_hash character varying(512) NOT NULL,
            failed_attempts integer DEFAULT 0 NOT NULL,
            locked_until timestamp with time zone,
            password_updated_at timestamp with time zone DEFAULT now() NOT NULL,
            updated_at timestamp with time zone DEFAULT now() NOT NULL,
            CONSTRAINT pk_user_credentials PRIMARY KEY (user_id),
            CONSTRAINT fk_user_credentials_user_id_users
                FOREIGN KEY (user_id) REFERENCES cloudhelm.users (user_id),
            CONSTRAINT uq_user_credentials_username UNIQUE (username),
            CONSTRAINT ck_user_credentials_username_length
                CHECK (length(username) BETWEEN 1 AND 160),
            CONSTRAINT ck_user_credentials_password_hash_nonempty
                CHECK (length(password_hash) BETWEEN 1 AND 512),
            CONSTRAINT ck_user_credentials_failed_attempts_nonnegative
                CHECK (failed_attempts >= 0)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE cloudhelm.login_pairing_codes (
            pairing_id character varying(160) NOT NULL,
            user_id character varying(160) NOT NULL,
            code_digest bytea NOT NULL,
            lifetime_seconds integer NOT NULL,
            created_at timestamp with time zone DEFAULT now() NOT NULL,
            expires_at timestamp with time zone NOT NULL,
            consumed_at timestamp with time zone,
            consumed_session_id character varying(160),
            CONSTRAINT pk_login_pairing_codes PRIMARY KEY (pairing_id),
            CONSTRAINT fk_login_pairing_codes_user_id_users
                FOREIGN KEY (user_id) REFERENCES cloudhelm.users (user_id),
            CONSTRAINT fk_login_pairing_codes_consumed_session_id_device_sessions
                FOREIGN KEY (consumed_session_id) REFERENCES cloudhelm.device_sessions (session_id),
            CONSTRAINT uq_login_pairing_codes_code_digest UNIQUE (code_digest),
            CONSTRAINT ck_login_pairing_codes_digest_length
                CHECK (octet_length(code_digest) = 32),
            CONSTRAINT ck_login_pairing_codes_lifetime_range
                CHECK (lifetime_seconds BETWEEN 60 AND 2592000),
            CONSTRAINT ck_login_pairing_codes_valid_interval
                CHECK (expires_at > created_at),
            CONSTRAINT ck_login_pairing_codes_consumed_pair CHECK (
                (consumed_at IS NULL AND consumed_session_id IS NULL)
                OR (consumed_at IS NOT NULL AND consumed_session_id IS NOT NULL)
            )
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_login_pairing_codes_user_expires
            ON cloudhelm.login_pairing_codes (user_id, expires_at DESC)
        """
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.audit_records
            DROP CONSTRAINT ck_audit_records_audit_allowed_identity_bound,
            ADD CONSTRAINT ck_audit_records_audit_allowed_identity_bound CHECK (
                outcome <> 'allowed' OR (
                    subject_id IS NOT NULL
                    AND scope_json IS NOT NULL
                    AND target_json IS NOT NULL
                    AND (
                        authentication_source = 'maintenance'
                        OR (
                            authentication_source = 'device_session'
                            AND device_session_id IS NOT NULL
                            AND action LIKE 'auth.%'
                        )
                        OR (
                            project_id IS NOT NULL
                            AND permission_revision IS NOT NULL
                            AND policy_revision IS NOT NULL
                        )
                    )
                )
            )
        """
    )


def downgrade() -> None:
    raise RuntimeError("database_migration_downgrade_unsupported")
