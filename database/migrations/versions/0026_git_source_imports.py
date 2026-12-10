"""Allow bounded HTTPS Git intents and retain their confirmed failure history."""

from alembic import op

revision = "0026_git_source_imports"
down_revision = "0025_p2_agent_run_stream"
branch_labels = depends_on = None


def upgrade():
    op.execute("""ALTER TABLE cloudhelm.project_source_imports
        DROP CONSTRAINT uq_project_source_imports_project_id,
        DROP CONSTRAINT ck_project_source_imports_request_binding,
        DROP CONSTRAINT ck_project_source_imports_spec_binding,
        ADD COLUMN failure_code VARCHAR(80),
        ADD COLUMN failed_at TIMESTAMPTZ,
        ADD CONSTRAINT ck_project_source_imports_confirmed_failure CHECK (
            (failure_code IS NULL AND failed_at IS NULL) OR (
                failure_code IS NOT DISTINCT FROM 'git_import_fetch_failed' AND failed_at IS NOT NULL
                AND (spec_json ->> 'kind') IS NOT DISTINCT FROM 'git_url'
            )
        ),
        ADD CONSTRAINT ck_project_source_imports_request_binding CHECK (
            jsonb_typeof(request_json) = 'object' AND octet_length(request_json::text) <= 4096
            AND (request_json ->> 'expected_project_revision') IS NOT DISTINCT FROM expected_project_revision::text
            AND CASE WHEN spec_json ->> 'kind' = 'git_url' THEN
                jsonb_typeof(request_json -> 'repository_url') IS NOT DISTINCT FROM 'string'
                AND jsonb_typeof(request_json -> 'git_ref') IS NOT DISTINCT FROM 'string'
                AND NOT (request_json ? 'reference_revision')
            ELSE (request_json ->> 'reference_revision') IS NOT DISTINCT FROM 'p0-reference-input-set-r1' END
        ),
        ADD CONSTRAINT ck_project_source_imports_spec_binding CHECK (
            jsonb_typeof(spec_json) = 'object' AND octet_length(spec_json::text) <= 16384
            AND (spec_json #>> '{source,project_id}') IS NOT DISTINCT FROM project_id
            AND (spec_json #>> '{source,source_id}') IS NOT DISTINCT FROM source_id
            AND (spec_json #>> '{source,source_revision}') IS NOT DISTINCT FROM '1'
            AND CASE WHEN spec_json ->> 'kind' = 'git_url' THEN
                (spec_json -> 'repository_url') IS NOT DISTINCT FROM (request_json -> 'repository_url')
                AND (spec_json -> 'git_ref') IS NOT DISTINCT FROM (request_json -> 'git_ref')
                AND NOT (spec_json ? 'reference_revision')
            ELSE NOT (spec_json ? 'kind')
                AND (spec_json ->> 'reference_revision') IS NOT DISTINCT FROM 'p0-reference-input-set-r1' END
        )""")
    op.execute("""CREATE UNIQUE INDEX uq_project_source_imports_nonfailed_project
        ON cloudhelm.project_source_imports (project_id) WHERE failure_code IS NULL""")


def downgrade():
    raise RuntimeError("git_source_import_downgrade_requires_reconciliation")
