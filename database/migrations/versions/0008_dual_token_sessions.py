"""改造设备会话表支持双令牌轮换，并新增短访问令牌表（session_access_tokens）。"""

from alembic import op

revision = "0008_dual_token_sessions"
down_revision = "0007_source_verifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE cloudhelm.device_sessions
        SET revoked_at = COALESCE(revoked_at, now())
        WHERE revoked_at IS NULL
        """
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.device_sessions
            RENAME COLUMN token_digest TO refresh_token_digest
        """
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.device_sessions
            RENAME CONSTRAINT uq_device_sessions_token_digest
            TO uq_device_sessions_refresh_token_digest
        """
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.device_sessions
            RENAME CONSTRAINT ck_device_sessions_session_digest_length
            TO ck_device_sessions_refresh_digest_length
        """
    )
    op.execute(
        """
        ALTER TABLE cloudhelm.device_sessions
            ADD COLUMN previous_refresh_token_digest bytea,
            ADD COLUMN last_refreshed_at timestamp with time zone,
            ADD CONSTRAINT uq_device_sessions_previous_refresh_token_digest
                UNIQUE (previous_refresh_token_digest),
            ADD CONSTRAINT ck_device_sessions_previous_refresh_digest_length CHECK (
                previous_refresh_token_digest IS NULL
                OR octet_length(previous_refresh_token_digest) = 32
            )
        """
    )
    op.execute(
        """
        CREATE TABLE cloudhelm.session_access_tokens (
            access_token_id character varying(160) NOT NULL,
            session_id character varying(160) NOT NULL,
            token_digest bytea NOT NULL,
            issued_at timestamp with time zone DEFAULT now() NOT NULL,
            expires_at timestamp with time zone NOT NULL,
            CONSTRAINT pk_session_access_tokens PRIMARY KEY (access_token_id),
            CONSTRAINT fk_session_access_tokens_session_id_device_sessions
                FOREIGN KEY (session_id) REFERENCES cloudhelm.device_sessions (session_id),
            CONSTRAINT uq_session_access_tokens_token_digest UNIQUE (token_digest),
            CONSTRAINT ck_session_access_tokens_access_digest_length
                CHECK (octet_length(token_digest) = 32),
            CONSTRAINT ck_session_access_tokens_access_valid_interval
                CHECK (expires_at > issued_at)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_session_access_tokens_session_expires
            ON cloudhelm.session_access_tokens (session_id, expires_at DESC)
        """
    )


def downgrade() -> None:
    raise RuntimeError("database_migration_downgrade_unsupported")
