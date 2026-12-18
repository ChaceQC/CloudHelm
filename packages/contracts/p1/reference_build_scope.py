"""Candidate source scope and public preflight codes for the reference build recipes."""

from packages.contracts.p1.migration_chain import NOTES_TITLE_PATH

REFERENCE_BUILD_MUTABLE_PATHS: tuple[str, ...] = (
    "backend/app/__init__.py",
    "backend/app/database.py",
    "backend/app/main.py",
    "backend/app/models.py",
    "backend/app/readiness.py",
    "backend/app/routes.py",
    "backend/app/schemas.py",
    NOTES_TITLE_PATH,
    "backend/openapi.json",
    "frontend/index.html",
    "frontend/src/api.ts",
    "frontend/src/App.tsx",
)

REFERENCE_BUILD_PREFLIGHT_CODES = (
    "backend_source_members_or_bounds_mismatch",
    "backend_fixed_source_digest_mismatch",
    "backend_source_file_unsupported",
    "backend_source_changed_during_read",
    "frontend_source_members_or_bounds_mismatch",
    "frontend_fixed_source_digest_mismatch",
    "frontend_recipe_seed_install_options_mismatch",
    "build_frontend_source_metadata_mismatch",
    "build_candidate_compose_missing",
    "build_candidate_file_missing",
    "build_migration_chain_unsupported",
)
