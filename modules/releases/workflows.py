"""发布模块的发布运行验证与独立源码验证 DBOS 工作流注册与执行入口。"""

from dbos import DBOS, WorkflowSerializationFormat

_validator = None
_source_verifier = None


@DBOS.step(name="releases.run_validation.v1", retries_allowed=False)
def _validate_step(operation_id: str):
    if _validator is None:
        raise RuntimeError("release_validation_workflow_not_configured")
    return _validator(operation_id)


@DBOS.workflow(
    name="releases.validate.v1",
    serialization_type=WorkflowSerializationFormat.PORTABLE,
    max_recovery_attempts=3,
)
def validate_release_workflow(operation_id: str):
    return _validate_step(operation_id)


@DBOS.step(name="releases.run_source_verification.v1", retries_allowed=False)
def _source_verification_step(verification_id: str):
    if _source_verifier is None:
        raise RuntimeError("source_verification_workflow_not_configured")
    return _source_verifier(verification_id)


@DBOS.workflow(
    name="releases.source_verification.v1",
    serialization_type=WorkflowSerializationFormat.PORTABLE,
    max_recovery_attempts=3,
)
def source_verification_workflow(verification_id: str):
    return _source_verification_step(verification_id)


def register_release_workflows(validator, source_verifier=None):
    global _validator, _source_verifier
    if not callable(validator):
        raise TypeError("release_validation_executor_required")
    if source_verifier is not None and not callable(source_verifier):
        raise TypeError("source_verification_executor_required")
    _validator = validator
    if source_verifier is not None:
        _source_verifier = source_verifier
