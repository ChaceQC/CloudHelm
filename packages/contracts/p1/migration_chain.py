"""Fixed inputs for the supported single-database, linear Alembic mode."""

import ast
from pathlib import PurePosixPath
from typing import Annotated

from pydantic import Field, field_validator

from packages.contracts.p0.decision_common import Contract, Digest
from packages.contracts.p1.workspace_git import content_digest, workspace_path

VERSIONS = "backend/migrations/versions/"
REFERENCE_HEAD = "0002_add_updated_at_index"
NOTES_TITLE_HEAD = "0003_notes_title"
NOTES_TITLE_PATH = VERSIONS + NOTES_TITLE_HEAD + ".py"
RevisionId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_]{1,32}$")]
DECLARATIONS = {"revision", "down_revision", "branch_labels", "depends_on"}


def is_revision_script(path: str) -> bool:
    return path.startswith(VERSIONS) and path.endswith(".py") and PurePosixPath(path).name != "__init__.py"


class MigrationRevision(Contract):
    path: str
    digest: Digest
    revision: RevisionId
    down_revision: RevisionId | None

    @field_validator("path")
    @classmethod
    def check_path(cls, path: str) -> str:
        if not is_revision_script(path) or "/" in path.removeprefix(VERSIONS):
            raise ValueError("migration_script_path_unsupported")
        return workspace_path(path)


REFERENCE_CHAIN = (
    MigrationRevision(path=VERSIONS + "0001_create_notes.py", revision="0001_create_notes", down_revision=None,
        digest="sha256:7698b5b5f6554bd89026d808bab8a0acfa07ba02b25a9e28cf65483bf6ef0c6f"),
    MigrationRevision(path=VERSIONS + REFERENCE_HEAD + ".py", revision=REFERENCE_HEAD, down_revision="0001_create_notes",
        digest="sha256:5b2961617293966d5b39427ab3a57ddc6bc96ed0ee31d94d997ba07779399f5f"),
)
REFERENCE_MIGRATION_FILES = {
    "backend/migrations/env.py": "sha256:b051c59170abf1450caf51aa170b533b590d317d9f447263c08705ec1d1a58d8",
    **{item.path: item.digest for item in REFERENCE_CHAIN},
}


def read_migration_revision(path: str, raw: bytes) -> MigrationRevision:
    """Read literal top-level declarations without importing candidate code."""
    tree = ast.parse(raw.decode("utf-8"))
    if any(isinstance(node, ast.Attribute) and node.attr == "autocommit_block" for node in ast.walk(tree)):
        raise ValueError("migration_transaction_unsupported")
    declarations = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            targets = statement.targets
        elif isinstance(statement, (ast.AnnAssign, ast.AugAssign)):
            targets = [statement.target]
        else:
            continue
        names = {node.id for target in targets for node in ast.walk(target)
                 if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)} & DECLARATIONS
        if not names:
            continue
        if (len(targets) != 1 or not isinstance(targets[0], ast.Name) or isinstance(statement, ast.AugAssign)
                or not isinstance(statement.value, ast.Constant) or declarations.keys() & names):
            raise ValueError("migration_declaration_unsupported")
        if isinstance(statement, ast.AnnAssign) and any(
                isinstance(node, ast.Call) for node in ast.walk(statement.annotation)):
            raise ValueError("migration_declaration_unsupported")
        declarations[targets[0].id] = statement.value.value
    if (not {"revision", "down_revision"} <= declarations.keys()
            or any(declarations.get(key) is not None for key in ("branch_labels", "depends_on"))):
        raise ValueError("migration_declaration_unsupported")
    return MigrationRevision(path=path, digest=content_digest(raw), revision=declarations["revision"],
        down_revision=declarations["down_revision"])


def read_notes_title_revision(raw: bytes) -> MigrationRevision:
    revision = read_migration_revision(NOTES_TITLE_PATH, raw)
    if revision.revision != NOTES_TITLE_HEAD or revision.down_revision != REFERENCE_HEAD:
        raise ValueError("notes_title_migration_revision_mismatch")
    return revision


def order_migration_chain(revisions: tuple[MigrationRevision, ...]) -> tuple[MigrationRevision, ...]:
    """Require one root, one successor per revision and one connected head."""
    children, ids = {}, set()
    for revision in revisions:
        if revision.revision in ids or revision.down_revision in children:
            raise ValueError("migration_chain_not_linear")
        ids.add(revision.revision)
        children[revision.down_revision] = revision
    result, parent = [], None
    while parent in children:
        revision = children[parent]
        result.append(revision)
        parent = revision.revision
    if not result or len(result) != len(revisions):
        raise ValueError("migration_chain_not_linear")
    return tuple(result)
