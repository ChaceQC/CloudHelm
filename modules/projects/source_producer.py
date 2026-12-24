"""Projects-owned method and actual commit metadata from verified import/fetch receipts."""

import rfc8785
from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.records import (
    _store_reference, contract_digest, read_fact_source, read_registered_reference,
    reference_key, register_fact_source, register_reference,
)
from modules.collaboration.tables import task_reference_records
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.task_facts import MethodMetadata, RegisteredReference, SourceMetadata, TaskFactSource


def source_import_producer_id(command_id: str) -> str:
    return "source-import-producer-" + command_id


def register_imported_source_reference(
    uow, row, receipt, actor, management, archive, observed_at, *, existing_command_id: str | None = None,
):
    """Use real current authorization envelopes, never caller-supplied allowed flags."""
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
        "CloudHelm Git source import r2: trusted ExternalGitSourceImporter.query rechecks "
        "the published bare repository, exact source tree, file hashes and manifest."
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
