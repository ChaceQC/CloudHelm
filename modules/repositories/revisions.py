"""只读源码版本（SourceRevision）的确定性登记、归属核对与查询。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import rfc8785
from pydantic import ValidationError
from sqlalchemy import func, insert, select, update

from database.uow import require_transaction
from modules.common.errors import TaskBoundaryError
from modules.tasks.records import contract_digest
from modules.repositories.tables import repositories, source_revisions
from packages.contracts.common.references import EngineeringRef
from packages.contracts.projects.sources import (
    RepositoryView,
    SourceCommitSummary,
    SourceRevisionListView,
    SourceRevisionOriginKind,
    SourceRevisionRecord,
    SourceRevisionView,
    make_source_revision_id,
    revision_git_ref,
)
from packages.contracts.tasks.facts import SourceMetadata
from packages.contracts.workspaces.git import RegisteredGitSource, content_digest
from packages.contracts.workspaces.records import workspace_metadata_digest


def source_revision_digest(record: SourceRevisionRecord) -> str:
    """计算只读源码版本记录的规范化 SHA-256 摘要。"""
    return content_digest(rfc8785.dumps(record.model_dump(mode="json")))


@dataclass(frozen=True, slots=True)
class ResolvedSourceRevision:
    record: SourceRevisionRecord
    digest: str
    source: RegisteredGitSource
    repository_row: Mapping[str, Any]
    revision_row: Mapping[str, Any]


def validate_repository_source(row: Mapping[str, Any]) -> RegisteredGitSource:
    try:
        source = RegisteredGitSource.model_validate(row["source_json"])
    except ValidationError:
        raise TaskBoundaryError("git_source_record_invalid") from None
    if (
        source.project_id != row["project_id"]
        or source.source_id != row["repository_id"]
        or source.source_revision != row["source_revision"]
        or source.kind != row["kind"]
        or source.target_branch != row["target_branch"]
        or source.source_prefix != row["subdirectory"]
        or row["source_digest"] != workspace_metadata_digest(source)
    ):
        raise TaskBoundaryError("git_source_record_invalid")
    return source


def validate_revision_row(row: Mapping[str, Any]) -> SourceRevisionRecord:
    try:
        record = SourceRevisionRecord.model_validate(row["value_json"])
    except ValidationError:
        raise TaskBoundaryError("source_revision_record_invalid") from None
    if (
        record.source_revision_id != row["source_revision_id"]
        or record.project_id != row["project_id"]
        or record.repository_id != row["repository_id"]
        or record.branch != row["branch"]
        or record.commit_sha != row["commit_sha"]
        or record.subdirectory != row["subdirectory"]
        or record.tree_id != row["tree_id"]
        or record.file_manifest_digest != row["file_manifest_digest"]
        or record.git_ref != row["git_ref"]
        or source_revision_digest(record) != row["digest"]
    ):
        raise TaskBoundaryError("source_revision_record_invalid")
    return record


def read_repository_row(
    connection,
    project_id: str,
    repository_id: str | None = None,
    *,
    for_update: bool = False,
) -> Mapping[str, Any] | None:
    """按项目和可选仓库编号读取已登记仓库，未指定仓库编号时取最近登记的一个。"""
    require_transaction(connection)
    statement = select(repositories).where(repositories.c.project_id == project_id)
    if repository_id is not None:
        statement = statement.where(repositories.c.repository_id == repository_id)
    else:
        statement = statement.order_by(
            repositories.c.registered_at.desc(),
            repositories.c.repository_id.desc(),
        ).limit(1)
    if for_update:
        statement = statement.with_for_update()
    return connection.execute(statement).mappings().one_or_none()


def read_registered_repository(
    connection,
    project_id: str,
    repository_id: str | None = None,
    *,
    for_update: bool = False,
) -> tuple[Mapping[str, Any], RegisteredGitSource]:
    row = read_repository_row(connection, project_id, repository_id, for_update=for_update)
    if row is None:
        raise TaskBoundaryError("repository_not_found", status_code=404)
    return row, validate_repository_source(row)


def repository_view_from_row(
    row: Mapping[str, Any],
    *,
    latest_commit_summary: SourceCommitSummary | None = None,
) -> RepositoryView:
    source = validate_repository_source(row)
    return RepositoryView(
        repository_id=row["repository_id"],
        project_id=row["project_id"],
        source_revision=row["source_revision"],
        kind=row["kind"],
        repository_url=row["repository_url"],
        credential_id=row["credential_id"],
        target_branch=row["target_branch"],
        subdirectory=row["subdirectory"],
        latest_source_revision_id=row["latest_source_revision_id"],
        latest_commit=row["latest_commit"],
        source=source,
        latest_commit_summary=latest_commit_summary,
        registered_at=row["registered_at"],
        updated_at=row["updated_at"],
    )


def register_source_revision_in_uow(
    connection,
    *,
    project_id: str,
    repository_id: str,
    branch: str,
    commit_sha: str,
    subdirectory: str,
    tree_id: str,
    file_manifest_digest: str,
    origin_kind: SourceRevisionOriginKind,
    origin_operation_id: str | None,
    command_id: str,
    authorization_decision_id: str,
    created_at: datetime | None = None,
) -> SourceRevisionRecord:
    """在只读表中登记源码版本；同一仓库下相同提交与子目录幂等复用原记录。"""
    require_transaction(connection)
    repo_row = read_repository_row(connection, project_id, repository_id)
    if repo_row is None:
        raise TaskBoundaryError("repository_not_found", status_code=404)
    source_revision_id = make_source_revision_id(repository_id, commit_sha, subdirectory)
    git_ref = revision_git_ref(source_revision_id)

    existing = connection.execute(
        select(source_revisions).where(source_revisions.c.source_revision_id == source_revision_id)
    ).mappings().one_or_none()
    if existing is not None:
        existing_record = validate_revision_row(existing)
        if (
            existing_record.project_id != project_id
            or existing_record.repository_id != repository_id
            or existing_record.commit_sha != commit_sha
            or existing_record.subdirectory != subdirectory
            or existing_record.tree_id != tree_id
            or existing_record.file_manifest_digest != file_manifest_digest
            or existing_record.git_ref != git_ref
        ):
            raise TaskBoundaryError("source_revision_conflict", status_code=409)
        return existing_record

    timestamp = created_at or datetime.now(UTC)
    record = SourceRevisionRecord(
        source_revision_id=source_revision_id,
        project_id=project_id,
        repository_id=repository_id,
        branch=branch,
        commit_sha=commit_sha,
        subdirectory=subdirectory,
        tree_id=tree_id,
        file_manifest_digest=file_manifest_digest,
        git_ref=git_ref,
        origin_kind=origin_kind,
        origin_operation_id=origin_operation_id,
        created_at=timestamp,
    )
    digest = source_revision_digest(record)
    connection.execute(insert(source_revisions).values(
        source_revision_id=source_revision_id,
        project_id=project_id,
        repository_id=repository_id,
        branch=branch,
        commit_sha=commit_sha,
        subdirectory=subdirectory,
        tree_id=tree_id,
        file_manifest_digest=file_manifest_digest,
        git_ref=git_ref,
        origin_kind=origin_kind,
        origin_operation_id=origin_operation_id,
        value_json=record.model_dump(mode="json"),
        digest=digest,
        command_id=command_id,
        authorization_decision_id=authorization_decision_id,
        created_at=timestamp,
    ))
    return record


def read_source_revision(
    connection,
    project_id: str,
    source_revision_id: str,
) -> ResolvedSourceRevision:
    """严格按项目读取已登记的只读源码版本，绝不跨项目读取，也不接受未合入的候选 ID。"""
    require_transaction(connection)
    if not isinstance(source_revision_id, str) or not source_revision_id.startswith("srev-"):
        raise TaskBoundaryError("source_revision_not_found", status_code=404)
    row = connection.execute(
        select(source_revisions).where(
            source_revisions.c.project_id == project_id,
            source_revisions.c.source_revision_id == source_revision_id,
        )
    ).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("source_revision_not_found", status_code=404)
    record = validate_revision_row(row)
    repo_row, base_source = read_registered_repository(connection, project_id, record.repository_id)
    # 读取固定版本时绑定该版本记录的子目录和来源分支，不受仓库后续配置变更影响。
    pinned_source = base_source.model_copy(update={
        "source_prefix": record.subdirectory,
        "target_branch": record.branch,
    })
    return ResolvedSourceRevision(
        record=record,
        digest=row["digest"],
        source=pinned_source,
        repository_row=repo_row,
        revision_row=row,
    )


def find_source_revision_by_commit(
    connection,
    project_id: str,
    repository_id: str,
    commit_sha: str,
    subdirectory: str | None = None,
) -> SourceRevisionRecord | None:
    """按项目、仓库和提交查找已登记的只读源码版本。"""
    require_transaction(connection)
    statement = select(source_revisions).where(
        source_revisions.c.project_id == project_id,
        source_revisions.c.repository_id == repository_id,
        source_revisions.c.commit_sha == commit_sha,
    )
    if subdirectory is not None:
        statement = statement.where(source_revisions.c.subdirectory == subdirectory)
    row = connection.execute(
        statement.order_by(source_revisions.c.created_at.desc()).limit(1)
    ).mappings().one_or_none()
    if row is None:
        return None
    return validate_revision_row(row)


def source_revision_ref(record: SourceRevisionRecord) -> EngineeringRef:
    metadata = SourceMetadata(commit=record.commit_sha)
    return EngineeringRef(
        kind="source",
        object_id=record.repository_id,
        revision=record.commit_sha,
        authority="projects",
        digest=contract_digest(metadata),
        digest_algorithm="sha256",
    )


def source_revision_view(
    record: SourceRevisionRecord,
    digest: str,
    *,
    commit_summary: SourceCommitSummary | None = None,
) -> SourceRevisionView:
    return SourceRevisionView(
        source_revision_id=record.source_revision_id,
        project_id=record.project_id,
        repository_id=record.repository_id,
        branch=record.branch,
        commit_sha=record.commit_sha,
        subdirectory=record.subdirectory,
        tree_id=record.tree_id,
        file_manifest_digest=record.file_manifest_digest,
        git_ref=record.git_ref,
        origin_kind=record.origin_kind,
        origin_operation_id=record.origin_operation_id,
        digest=digest,
        created_at=record.created_at,
        source_ref=source_revision_ref(record),
        commit_summary=commit_summary,
    )


def list_source_revisions_in_uow(
    connection,
    project_id: str,
    *,
    repository_id: str | None = None,
    limit: int = 50,
) -> SourceRevisionListView:
    require_transaction(connection)
    statement = select(source_revisions).where(source_revisions.c.project_id == project_id)
    if repository_id is not None:
        statement = statement.where(source_revisions.c.repository_id == repository_id)
    rows = connection.execute(
        statement.order_by(
            source_revisions.c.created_at.desc(),
            source_revisions.c.source_revision_id.desc(),
        ).limit(min(max(1, limit), 100))
    ).mappings().all()
    items = tuple(
        source_revision_view(validate_revision_row(row), row["digest"])
        for row in rows
    )
    return SourceRevisionListView(items=items)


def update_repository_head_in_uow(
    connection,
    *,
    project_id: str,
    repository_id: str,
    target_branch: str,
    latest_source_revision_id: str,
    latest_commit: str,
) -> None:
    """仅当合入分支与仓库默认主分支一致时，刷新仓库的最新源码版本与提交指针。"""
    require_transaction(connection)
    connection.execute(
        update(repositories)
        .where(
            repositories.c.project_id == project_id,
            repositories.c.repository_id == repository_id,
            repositories.c.target_branch == target_branch,
        )
        .values(
            latest_source_revision_id=latest_source_revision_id,
            latest_commit=latest_commit,
            updated_at=func.now(),
        )
    )
