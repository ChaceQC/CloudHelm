"""线性 Alembic 迁移脚本解析（通用目录支持，不再绑定特定示例路径）。"""

import ast
from pathlib import PurePosixPath
from typing import Annotated

from pydantic import Field, field_validator

from packages.contracts.p0.decision_common import Contract, Digest
from packages.contracts.p1.workspace_git import content_digest, workspace_path

RevisionId = Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")]
DECLARATIONS = {"revision", "down_revision", "branch_labels", "depends_on"}


def is_revision_script(path: str, directory: str | None = None) -> bool:
    parsed = PurePosixPath(path)
    if parsed.suffix != ".py" or parsed.name == "__init__.py":
        return False
    if directory is not None:
        prefix = directory.rstrip("/") + "/"
        return path.startswith(prefix) and "/" not in path.removeprefix(prefix)
    return "migrations/versions/" in f"/{path}"


class MigrationRevision(Contract):
    path: str
    digest: Digest
    revision: RevisionId
    down_revision: RevisionId | None

    @field_validator("path")
    @classmethod
    def check_path(cls, path: str) -> str:
        parsed = PurePosixPath(path)
        if parsed.suffix != ".py" or parsed.name == "__init__.py":
            raise ValueError("migration_script_path_unsupported")
        return workspace_path(path)


def read_migration_revision(path: str, raw: bytes) -> MigrationRevision:
    """读取顶层字面量声明，不导入或执行被测项目代码。"""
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
        names = {
            node.id for target in targets for node in ast.walk(target)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
        } & DECLARATIONS
        if not names:
            continue
        if (
            len(targets) != 1 or not isinstance(targets[0], ast.Name) or isinstance(statement, ast.AugAssign)
            or not isinstance(statement.value, ast.Constant) or declarations.keys() & names
        ):
            raise ValueError("migration_declaration_unsupported")
        if isinstance(statement, ast.AnnAssign) and any(
            isinstance(node, ast.Call) for node in ast.walk(statement.annotation)
        ):
            raise ValueError("migration_declaration_unsupported")
        declarations[targets[0].id] = statement.value.value
    if (
        not {"revision", "down_revision"} <= declarations.keys()
        or any(declarations.get(key) is not None for key in ("branch_labels", "depends_on"))
    ):
        raise ValueError("migration_declaration_unsupported")
    return MigrationRevision(
        path=path,
        digest=content_digest(raw),
        revision=declarations["revision"],
        down_revision=declarations["down_revision"],
    )


def order_migration_chain(revisions: tuple[MigrationRevision, ...]) -> tuple[MigrationRevision, ...]:
    """校验单起点、单后继的线性迁移链。"""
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
