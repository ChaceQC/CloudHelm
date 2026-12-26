"""先在事务外核对归档与执行器结果，再在调用方事务内登记构建内容映射与执行观测。"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
import importlib
import importlib.util
from typing import Callable, Protocol

from sqlalchemy import select

from database.readiness import assert_schema_ready
from database.uow import require_transaction
from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.errors import ArtifactContentError
from modules.builds.errors import BuildBoundaryError
from modules.builds.queries import (
    BUILD_CONTENT_EVENT_SCHEMA,
    BUILD_OBSERVATION_EVENT_SCHEMA,
    SETTLED_BUILD_CLOSURES,
    observation_event_id,
    read_build_content,
    read_build_execution,
    read_build_intent,
)
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import task_inputs
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.projects.tables import projects
from modules.repositories.revisions import read_source_revision
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.releases.artifacts import ArtifactContent
from packages.contracts.releases.build_records import (
    BuildArtifactLocator,
    BuildArtifactRecord,
    BuildContentRegistration,
    BuildExecutionObservation,
    BuildObservationRegistration,
    BuildRunRecord,
    build_artifact_record,
)

_CONTENT_PROOF, _EXECUTION_PROOF = object(), object()


@dataclass(frozen=True, slots=True)
class _VerifiedBuildContent:
    operation_id: str
    build_input_digest: str
    artifacts: tuple[BuildArtifactRecord, ...]
    observed_at: datetime
    _proof: object = field(repr=False, compare=False)
    archive_store_id: str | None = None
    contents: tuple[ArtifactContent, ...] = ()
    runner_id: str | None = None

    def __post_init__(self):
        if self._proof is not _CONTENT_PROOF:
            raise BuildBoundaryError("verified_build_content_required")


class BuildExecutionProducer(Protocol):
    """由运行时组装注入的可信 Runner 适配器，不能由普通 HTTP 请求构造。"""

    def read_verified_build_observation(
        self, operation_id: str, *, predecessor: bool = False,
    ) -> BuildExecutionObservation: ...


@dataclass(frozen=True, slots=True)
class _VerifiedBuildObservation:
    observation: BuildExecutionObservation
    _proof: object = field(repr=False, compare=False)

    def __post_init__(self):
        if self._proof is not _EXECUTION_PROOF:
            raise BuildBoundaryError("verified_build_observation_required")


def verify_build_content(
    record: BuildRunRecord,
    store: ArtifactStore,
    artifacts: tuple[BuildArtifactLocator, ...],
    *,
    archive_store_id: str | None = None,
    runner_id: str | None = None,
) -> _VerifiedBuildContent:
    """在事务外重新读取构建声明中每个服务的 OCI 归档，并保留去重后的完整内容记录。"""
    if type(record) is not BuildRunRecord or type(store) is not ArtifactStore:
        raise BuildBoundaryError("trusted_build_content_store_required")
    record = BuildRunRecord.model_validate(record.model_dump(mode="python"))
    try:
        locators = tuple(BuildArtifactLocator.model_validate(item.model_dump(mode="python")) for item in artifacts)
        if not record.fixed_inputs.definition.matches_services(locators):
            raise ValueError
    except (ValueError, AttributeError):
        raise BuildBoundaryError("build_artifact_roles_incomplete") from None

    queried: dict[str, ArtifactContent] = {}
    records: list[BuildArtifactRecord] = []
    for item in sorted(locators, key=lambda locator: locator.role):
        if item.storage_id not in queried:
            queried[item.storage_id] = store.query(item.storage_id)
        records.append(build_artifact_record(item.role, queried[item.storage_id]))

    expected_platform = record.fixed_inputs.definition.platform
    if any(item.platform != expected_platform for item in records):
        raise BuildBoundaryError("build_artifact_platform_mismatch")
    return _VerifiedBuildContent(
        record.operation_id,
        record.build_input_digest,
        tuple(records),
        datetime.now(UTC),
        _CONTENT_PROOF,
        archive_store_id=archive_store_id,
        contents=tuple(queried.values()),
        runner_id=runner_id,
    )


def verify_build_observation(
    operation_id: str, producer: BuildExecutionProducer, *, predecessor: bool = False,
) -> _VerifiedBuildObservation:
    """从可信执行器读取原始操作的构建观测结果，不接受外部拼装数据。"""
    try:
        receipt = producer.read_verified_build_observation(operation_id, predecessor=predecessor)
        if type(receipt) is not BuildExecutionObservation:
            raise ValueError
        receipt = BuildExecutionObservation.model_validate(receipt.model_dump(mode="python"))
        if receipt.operation_id != operation_id:
            raise ValueError
    except (ValueError, AttributeError):
        raise BuildBoundaryError("trusted_build_observation_required") from None
    return _VerifiedBuildObservation(receipt, _EXECUTION_PROOF)


def verify_node_content(
    record: BuildRunRecord, producer, *, runner_id: str | None = None,
) -> _VerifiedBuildContent:
    """从原派发的认证通道读取构建节点复核后的制品记录，并校验随附完整内容。"""
    archive_store_id, artifacts = producer.read_node_artifacts(record.operation_id)
    if not record.fixed_inputs.definition.matches_services(artifacts):
        raise BuildBoundaryError("build_artifact_roles_incomplete")
    expected_platform = record.fixed_inputs.definition.platform
    if any(item.platform != expected_platform for item in artifacts):
        raise BuildBoundaryError("build_artifact_platform_mismatch")

    verified_contents: tuple[ArtifactContent, ...] = ()
    read_contents = getattr(producer, "read_node_contents", None)
    if callable(read_contents):
        raw_contents = tuple(read_contents(record.operation_id) or ())
        if raw_contents:
            node_verifier = None
            if (
                archive_store_id is not None
                and runner_id is not None
                and importlib.util.find_spec("modules.artifacts.registry_store") is not None
            ):
                node_verifier = getattr(
                    importlib.import_module("modules.artifacts.registry_store"),
                    "verify_node_artifact_content",
                    None,
                )
            by_storage: dict[str, ArtifactContent] = {}
            for item in raw_contents:
                try:
                    content = (
                        node_verifier(
                            archive_store_id,
                            runner_id,
                            item,
                            expected_platform=expected_platform,
                        )
                        if callable(node_verifier)
                        else ArtifactContent.model_validate(item.model_dump(mode="python"))
                    )
                except (ArtifactContentError, ValueError, AttributeError):
                    raise BuildBoundaryError("runner_artifact_identity_mismatch") from None
                if content.platform != expected_platform or content.storage_id in by_storage:
                    raise BuildBoundaryError("runner_artifact_identity_mismatch")
                by_storage[content.storage_id] = content
            if set(by_storage) != {item.storage_id for item in artifacts}:
                raise BuildBoundaryError("runner_artifact_identity_mismatch")
            if any(build_artifact_record(item.role, by_storage[item.storage_id]) != item for item in artifacts):
                raise BuildBoundaryError("runner_artifact_identity_mismatch")
            verified_contents = tuple(by_storage.values())

    return _VerifiedBuildContent(
        record.operation_id,
        record.build_input_digest,
        tuple(sorted(artifacts, key=lambda item: item.role)),
        datetime.now(UTC),
        _CONTENT_PROOF,
        archive_store_id=archive_store_id,
        contents=verified_contents,
        runner_id=runner_id,
    )


def _archive_access(uow, operation_id, actor):
    require_transaction(uow.connection)
    row, record = read_build_intent(uow.connection, operation_id)
    if actor is None:
        actor = actor_for_command(uow, record.command_id)

    if record.source_kind == "source_revision":
        # 用项目行锁串行化同项目直接构建的归档写入，不修改只读 build_runs 表。
        uow.connection.execute(
            select(projects.c.project_id).where(projects.c.project_id == record.project_id).with_for_update()
        ).scalar_one()
        resource = AuthoritativeResource(record.project_id, "project", record.project_id)
        authorize_current(uow, actor, resource, "fact.archive")
        authorize_current(uow, actor, resource, "resource.read")
        row, record = read_build_intent(uow.connection, operation_id)
        assert_schema_ready(uow.connection)
        try:
            resolved = read_source_revision(uow.connection, record.project_id, record.source_revision_id)
            applicable = (
                resolved.record.repository_id == record.source.repository_id
                and resolved.record.commit_sha == record.source.commit_sha
                and resolved.record.subdirectory == record.source.subdirectory
                and resolved.record.tree_id == record.source.tree_id
                and resolved.record.file_manifest_digest == record.source.file_manifest_digest
            )
        except TaskBoundaryError:
            applicable = False
        return record, applicable

    task, _ = lock_task_access(uow, actor, record.task_id, "fact.archive")
    authorize_current(uow, actor, AuthoritativeResource(
        record.project_id, "operation", operation_id, task_id=record.task_id,
    ), "operation.query")
    row, record = read_build_intent(uow.connection, operation_id)
    assert_schema_ready(uow.connection)
    current = uow.connection.scalar(select(task_inputs.c.input_set_key).where(
        task_inputs.c.task_id == task["task_id"],
        task_inputs.c.input_validity_revision == task["input_validity_revision"],
    ))
    applicable = (
        task["state"] == "active"
        and not task["ordinary_progress_closed"]
        and task["cancel_requested_at"] is None
        and task["input_status"] == "valid"
        and task["control_revision"] == record.control_revision
        and task["input_validity_revision"] == record.input_validity_revision
        and current == row["input_set_key"]
    )
    return record, applicable


def _sync_artifact_catalog_in_uow(
    uow,
    record: BuildRunRecord,
    verified: _VerifiedBuildContent,
    artifact_registrar: Callable | None = None,
) -> None:
    """对接制品模块（REL-03）的统一内容与存放位置登记入口，未启用时静默跳过。"""
    if artifact_registrar is not None:
        artifact_registrar(uow, record, verified)
        return
    if importlib.util.find_spec("modules.artifacts.registry_store") is None:
        return
    registry_module = importlib.import_module("modules.artifacts.registry_store")
    registrar = getattr(registry_module, "register_build_artifacts_in_uow", None)
    if callable(registrar):
        registrar(uow, record, verified)


def _append(uow, record, *, event_id, event_type, schema, payload):
    append_event(
        uow.connection,
        command_id=record.command_id,
        project_id=record.project_id,
        aggregate_kind="build",
        aggregate_id=record.build_run_id,
        aggregate_version=1,
        event_id=event_id,
        event_type=event_type,
        schema_version=schema,
        payload=payload,
    )


def register_verified_build_content(
    uow,
    operation_id: str,
    verified: _VerifiedBuildContent,
    *,
    actor=None,
    artifact_registrar: Callable | None = None,
):
    """复核权限后登记服务角色到制品内容的映射，并同步通知制品位置目录。"""
    if type(verified) is not _VerifiedBuildContent or verified._proof is not _CONTENT_PROOF:
        raise BuildBoundaryError("verified_build_content_required")
    record, applicable = _archive_access(uow, operation_id, actor)
    if verified.operation_id != operation_id or verified.build_input_digest != record.build_input_digest:
        raise BuildBoundaryError("build_content_input_mismatch")
    existing = read_build_content(uow.connection, record)
    if existing is not None:
        if existing.artifacts != verified.artifacts or existing.archive_store_id != verified.archive_store_id:
            raise BuildBoundaryError("build_content_identity_conflict")
        _sync_artifact_catalog_in_uow(uow, record, verified, artifact_registrar=artifact_registrar)
        return existing
    registration = BuildContentRegistration(
        operation_id=operation_id,
        build_input_digest=record.build_input_digest,
        archive_store_id=verified.archive_store_id,
        artifacts=verified.artifacts,
        observed_at=verified.observed_at,
        applicable=applicable,
    )
    _append(
        uow,
        record,
        event_id="build-content-" + record.command_id,
        event_type="build.content_verified",
        schema=BUILD_CONTENT_EVENT_SCHEMA,
        payload=registration,
    )
    _sync_artifact_catalog_in_uow(uow, record, verified, artifact_registrar=artifact_registrar)
    return registration


def register_verified_build_observation(uow, operation_id: str, verified: _VerifiedBuildObservation, *, actor=None):
    """归档可信执行器上报的构建结果；退出码为 0 时仍需与已核验制品内容一致才算成功。"""
    if type(verified) is not _VerifiedBuildObservation or verified._proof is not _EXECUTION_PROOF:
        raise BuildBoundaryError("verified_build_observation_required")
    record, applicable = _archive_access(uow, operation_id, actor)
    receipt = verified.observation
    if (
        receipt.operation_id != operation_id
        or receipt.request_digest != record.request_digest
        or receipt.build_input_digest != record.build_input_digest
        or receipt.artifacts and not record.fixed_inputs.definition.matches_services(receipt.artifacts)
    ):
        raise BuildBoundaryError("build_execution_input_mismatch")
    event_id = observation_event_id(receipt.observation_id)
    existing = uow.connection.execute(select(event_log).where(event_log.c.event_id == event_id)).mappings().one_or_none()
    if existing is not None:
        read_build_execution(uow.connection, record)
        entry = BuildObservationRegistration.model_validate(existing["payload"])
        if entry.observation != receipt:
            raise BuildBoundaryError("build_observation_identity_conflict")
        return entry
    head = read_build_execution(uow.connection, record)
    if (
        (head is None and receipt.previous_observation_id is not None)
        or (
            head is not None
            and (
                (
                    head.observation.closure in SETTLED_BUILD_CLOSURES
                    and (
                        receipt.closure != head.observation.closure
                        or receipt.exit_code != head.observation.exit_code
                    )
                )
                or receipt.previous_observation_id != head.observation.observation_id
                or receipt.executor_instance_id != head.observation.executor_instance_id
                or receipt.executor_generation != head.observation.executor_generation
                or receipt.observed_at < head.observation.observed_at
            )
        )
    ):
        raise BuildBoundaryError("build_observation_predecessor_conflict")
    entry = BuildObservationRegistration(observation=receipt, applicable=applicable)
    _append(
        uow,
        record,
        event_id=event_id,
        event_type="build.execution_observed",
        schema=BUILD_OBSERVATION_EVENT_SCHEMA,
        payload=entry,
    )
    return entry
