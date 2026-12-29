"""独立发布模块：管理直接提交验收、发布运行验证、Release 清单与有效性核对。"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from modules.releases.acceptance import (
        latest_passed_source_acceptance,
        latest_source_acceptance,
        list_source_acceptances,
        read_source_acceptance,
        record_source_acceptance,
        require_source_acceptance_valid,
        revoke_source_acceptance,
    )
    from modules.releases.commands import ReleaseApplication, create_release
    from modules.releases.human import check_release_human, check_source_revision_human
    from modules.releases.requests import (
        enqueue_delivery_advance_in_uow,
        notify_delivery_after_build,
        read_delivery_start_options,
        record_development_result,
        resume_after_push_in_uow,
        start_project_delivery,
    )
    from modules.releases.source_verification_runner import execute_source_verification
    from modules.releases.source_verifications import (
        accept_source_verification,
        latest_source_verification_for_delivery,
        list_source_verifications,
        read_source_verification,
        read_source_verification_by_id,
    )
    from modules.releases.tables import (
        release_validations,
        releases,
        source_acceptances,
        source_verifications,
    )
    from modules.releases.validation import (
        accept_release_validation,
        build_validation_configuration,
        execute_release_validation,
        latest_release_validation_for_build,
        latest_release_validation_for_delivery,
        list_release_validations,
        maintain_release_validation_cleanup,
        read_release_validation,
        require_release_validation_progress,
        revoke_release_validation,
        stop_validation_group,
        validation_config_file_content,
    )
    from modules.compose.validation_recipe import (
        artifacts_digest,
        build_runtime,
        build_variant,
        compile_release_bundle,
        compile_release_runtime,
        config_manifest_digest,
        delivery_digest,
        parameter_contract_digest,
        runtime_verification_digest,
        validation_secret_digest,
        variant_digest,
    )
    from modules.releases.validity import (
        check_release_validity,
        require_release_valid,
        revoke_release,
    )
    from modules.releases.workflows import (
        register_release_workflows,
        source_verification_workflow,
        validate_release_workflow,
    )

_EXPORTS: dict[str, tuple[str, str]] = {
    "ReleaseApplication": ("modules.releases.commands", "ReleaseApplication"),
    "accept_release_validation": ("modules.releases.validation", "accept_release_validation"),
    "accept_source_verification": ("modules.releases.source_verifications", "accept_source_verification"),
    "artifacts_digest": ("modules.compose.validation_recipe", "artifacts_digest"),
    "build_runtime": ("modules.compose.validation_recipe", "build_runtime"),
    "build_validation_configuration": ("modules.releases.validation", "build_validation_configuration"),
    "build_variant": ("modules.compose.validation_recipe", "build_variant"),
    "check_release_human": ("modules.releases.human", "check_release_human"),
    "check_release_validity": ("modules.releases.validity", "check_release_validity"),
    "check_source_revision_human": ("modules.releases.human", "check_source_revision_human"),
    "compile_release_bundle": ("modules.compose.validation_recipe", "compile_release_bundle"),
    "compile_release_runtime": ("modules.compose.validation_recipe", "compile_release_runtime"),
    "config_manifest_digest": ("modules.compose.validation_recipe", "config_manifest_digest"),
    "create_release": ("modules.releases.commands", "create_release"),
    "delivery_digest": ("modules.compose.validation_recipe", "delivery_digest"),
    "enqueue_delivery_advance_in_uow": ("modules.releases.requests", "enqueue_delivery_advance_in_uow"),
    "execute_release_validation": ("modules.releases.validation", "execute_release_validation"),
    "execute_source_verification": ("modules.releases.source_verification_runner", "execute_source_verification"),
    "latest_passed_source_acceptance": ("modules.releases.acceptance", "latest_passed_source_acceptance"),
    "latest_release_validation_for_build": ("modules.releases.validation", "latest_release_validation_for_build"),
    "latest_release_validation_for_delivery": ("modules.releases.validation", "latest_release_validation_for_delivery"),
    "latest_source_acceptance": ("modules.releases.acceptance", "latest_source_acceptance"),
    "latest_source_verification_for_delivery": ("modules.releases.source_verifications", "latest_source_verification_for_delivery"),
    "list_release_validations": ("modules.releases.validation", "list_release_validations"),
    "list_source_acceptances": ("modules.releases.acceptance", "list_source_acceptances"),
    "list_source_verifications": ("modules.releases.source_verifications", "list_source_verifications"),
    "maintain_release_validation_cleanup": ("modules.releases.validation", "maintain_release_validation_cleanup"),
    "notify_delivery_after_build": ("modules.releases.requests", "notify_delivery_after_build"),
    "parameter_contract_digest": ("modules.compose.validation_recipe", "parameter_contract_digest"),
    "read_delivery_start_options": ("modules.releases.requests", "read_delivery_start_options"),
    "read_release_validation": ("modules.releases.validation", "read_release_validation"),
    "read_source_acceptance": ("modules.releases.acceptance", "read_source_acceptance"),
    "read_source_verification": ("modules.releases.source_verifications", "read_source_verification"),
    "read_source_verification_by_id": ("modules.releases.source_verifications", "read_source_verification_by_id"),
    "record_development_result": ("modules.releases.requests", "record_development_result"),
    "record_source_acceptance": ("modules.releases.acceptance", "record_source_acceptance"),
    "register_release_workflows": ("modules.releases.workflows", "register_release_workflows"),
    "release_validations": ("modules.releases.tables", "release_validations"),
    "releases": ("modules.releases.tables", "releases"),
    "require_release_valid": ("modules.releases.validity", "require_release_valid"),
    "require_release_validation_progress": ("modules.releases.validation", "require_release_validation_progress"),
    "require_source_acceptance_valid": ("modules.releases.acceptance", "require_source_acceptance_valid"),
    "resume_after_push_in_uow": ("modules.releases.requests", "resume_after_push_in_uow"),
    "revoke_release": ("modules.releases.validity", "revoke_release"),
    "revoke_release_validation": ("modules.releases.validation", "revoke_release_validation"),
    "revoke_source_acceptance": ("modules.releases.acceptance", "revoke_source_acceptance"),
    "runtime_verification_digest": ("modules.compose.validation_recipe", "runtime_verification_digest"),
    "source_acceptances": ("modules.releases.tables", "source_acceptances"),
    "source_verification_workflow": ("modules.releases.workflows", "source_verification_workflow"),
    "source_verifications": ("modules.releases.tables", "source_verifications"),
    "start_project_delivery": ("modules.releases.requests", "start_project_delivery"),
    "stop_validation_group": ("modules.releases.validation", "stop_validation_group"),
    "validate_release_workflow": ("modules.releases.workflows", "validate_release_workflow"),
    "validation_config_file_content": ("modules.releases.validation", "validation_config_file_content"),
    "validation_secret_digest": ("modules.compose.validation_recipe", "validation_secret_digest"),
    "variant_digest": ("modules.compose.validation_recipe", "variant_digest"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str):
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    value = getattr(import_module(module_name), attr_name)
    globals()[name] = value
    return value
