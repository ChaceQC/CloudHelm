"""Reference-r1 import commands and accepted intent views; no paths or success claims."""

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, AnyHttpUrl, Field, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p1.source_records import SourceImportRegistration
from packages.contracts.p1.workspace_git import RegisteredGitSource


class ImportReferenceSourceRequest(Contract):
    expected_project_revision: Revision
    reference_revision: Literal["p0-reference-input-set-r1"] = "p0-reference-input-set-r1"


def _https_repository_url(value: str) -> str:
    authority = value.removeprefix("https://").split("/", 1)[0]
    if (not value.startswith("https://") or not authority or "@" in authority
            or any(c in "\\?#" or c.isspace() or ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)
            or re.search(r"%(?![A-Fa-f0-9]{2})", value)):
        raise ValueError("git_repository_url_invalid")
    try:
        AnyHttpUrl(value)
    except ValueError:
        raise ValueError("git_repository_url_invalid") from None
    return value


GitRepositoryUrl = Annotated[str, Field(min_length=3, max_length=1024), AfterValidator(_https_repository_url)]


class ImportGitSourceRequest(Contract):
    expected_project_revision: Revision
    repository_url: GitRepositoryUrl
    git_ref: str = Field(default="main", min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._/-]+$")

    @model_validator(mode="after")
    def check_ref(self):
        if self.git_ref.startswith("-") or ".." in self.git_ref:
            raise ValueError("git_ref_invalid")
        return self


class SourceImportCommandResult(Contract):
    command_id: Identifier
    project_id: Identifier
    project_revision: Revision
    outcome: Literal["accepted", "rejected"]
    code: Identifier
    operation_id: Identifier | None = None
    source: RegisteredGitSource | None = None
    request_digest: Digest | None = None

    @model_validator(mode="after")
    def check_intent(self):
        fields = (self.operation_id, self.source, self.request_digest)
        if (self.outcome == "accepted" and any(value is None for value in fields)
                or self.outcome == "rejected" and any(value is not None for value in fields)):
            raise ValueError("source_import_result_binding_invalid")
        if self.source is not None and self.source.project_id != self.project_id:
            raise ValueError("source_import_result_project_mismatch")
        return self


class SourceImportHttpResult(Contract):
    status_code: Literal[202, 409]
    body: SourceImportCommandResult


class SourceImportView(Contract):
    source_kind: Literal["reference", "git_url"] = "reference"
    operation_id: Identifier
    command_id: Identifier
    state: Literal["accepted", "registered", "failed"] = "accepted"
    code: Literal[
        "source_import_awaiting_executor", "source_import_registered", "git_import_fetch_failed",
    ] = "source_import_awaiting_executor"
    source: RegisteredGitSource
    request_digest: Digest
    accepted_project_revision: Revision
    accepted_at: UtcTimestamp
    registration: SourceImportRegistration | None = None

    @model_validator(mode="after")
    def check_registration(self):
        if (self.state == "registered") != (self.registration is not None):
            raise ValueError("source_import_registration_state_mismatch")
        expected_code = {
            "accepted": "source_import_awaiting_executor",
            "registered": "source_import_registered",
            "failed": "git_import_fetch_failed",
        }[self.state]
        if self.code != expected_code:
            raise ValueError("source_import_registration_state_mismatch")
        if self.registration is not None and (
            self.registration.operation_id != self.operation_id
            or self.registration.source_record.source != self.source
        ):
            raise ValueError("source_import_registration_binding_mismatch")
        return self


class SourceImportListView(Contract):
    items: tuple[SourceImportView, ...] = ()
