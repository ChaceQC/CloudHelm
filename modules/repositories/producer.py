"""将经过核对的导入/拉取提交登记为任务输入可用的源码引用。"""

import rfc8785
from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.records import (
    _store_reference,
    contract_digest,
    read_fact_source,
    read_registered_reference,
    reference_key,
    register_fact_source,
    register_reference,
)
from modules.collaboration.tables import task_reference_records
from packages.contracts.common.references import EngineeringRef
from packages.contracts.tasks.facts import MethodMetadata, RegisteredReference, SourceMetadata, TaskFactSource


def source_import_producer_id(command_id: str) -> str:
    return "source-import-producer-" + command_id


def register_imported_source_reference(
    uow, row, receipt, actor, management, archive, observed_at, *, existing_command_id: str | None = None,
):
    """使用当前真实授权结果登记源码引用，不信任调用方传入的布尔标记。"""
    metadata = SourceMetadata(commit=receipt.import_commit)
    source_ref = EngineeringRef(
        kind="source",
        object_id=receipt.source.source_id,
        revision=receipt.import_commit,
        authority="projects",
        digest=contract_digest(metadata),
        digest_algorithm="sha256",
    )

    if existing_command_id is not None:
        producer_id = source_import_producer_id(existing_command_id)
        key = reference_key(row["project_id"], source_ref)
        exists = uow.connection.scalar(select(task_reference_records.c.reference_key).where(
            task_reference_records.c.reference_key == key,
        ))
        if exists is not None:
            record = read_registered_reference(uow.connection, row["project_id"], source_ref)
            producer = read_fact_source(uow.connection, row["project_id"], record.source_id)
            if (not isinstance(record.metadata, SourceMetadata)
                    or record.metadata.commit != receipt.import_commit
                    or record.source_id != producer_id
                    or producer.producer_domain != "projects"
                    or producer.purpose != "product"):
                raise TaskBoundaryError("source_registration_fact_invalid")
            return source_ref
        record = RegisteredReference(
            project_id=row["project_id"],
            registration_id="source-registration-" + row["command_id"],
            source_id=producer_id,
            source_record_id=row["operation_id"],
            reference=source_ref,
            metadata=metadata,
            observed_at_utc=observed_at,
        )
        _store_reference(uow.connection, record, source_ref.digest, archive.envelope)
        return source_ref

    method_id, method_record_id = "cloudhelm-git-url-import", "git-url-import-method-r2"
    method = MethodMetadata(description=(
        "CloudHelm Git 源码导入 r2：通过 ExternalGitSourceImporter 与 GitObjectStore.inspect_commit "
        "核对裸仓对象、源码目录树、文件哈希与清单摘要，并写入只读保活引用。"
    ))
    method_ref = EngineeringRef(
        kind="method",
        object_id=method_id,
        revision=receipt.schema_revision,
        authority="projects",
        digest=contract_digest(method),
        digest_algorithm="sha256",
    )
    producer_id = source_import_producer_id(row["command_id"])
    producer = TaskFactSource(
        project_id=row["project_id"], source_id=producer_id, producer_domain="projects",
        authority="projects", principal=actor.principal, purpose="product", method_ref=method_ref,
    )
    register_fact_source(uow.connection, producer, authorization=management.envelope)
    method_key = reference_key(row["project_id"], method_ref)
    existing_method = uow.connection.scalar(select(task_reference_records.c.reference_key).where(
        task_reference_records.c.reference_key == method_key,
    ))
    if existing_method is not None:
        saved_method = read_registered_reference(uow.connection, row["project_id"], method_ref)
        if not isinstance(saved_method.metadata, MethodMetadata) or saved_method.metadata != method:
            raise TaskBoundaryError("source_registration_fact_invalid")
    else:
        register_reference(uow.connection, RegisteredReference(
            project_id=row["project_id"], registration_id="source-method-registration-" + row["command_id"],
            source_id=producer_id, source_record_id=method_record_id, reference=method_ref,
            metadata=method, observed_at_utc=observed_at,
        ), source_bytes=rfc8785.dumps(method.model_dump(mode="json")), authorization=archive.envelope)
    register_reference(uow.connection, RegisteredReference(
        project_id=row["project_id"], registration_id="source-registration-" + row["command_id"],
        source_id=producer_id, source_record_id=row["operation_id"], reference=source_ref,
        metadata=metadata, observed_at_utc=observed_at,
    ), source_bytes=rfc8785.dumps(metadata.model_dump(mode="json")), authorization=archive.envelope)
    return source_ref
