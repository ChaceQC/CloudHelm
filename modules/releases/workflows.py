"""发布模块的发布运行验证 DBOS 工作流注册与执行入口。"""

from dbos import DBOS, WorkflowSerializationFormat

_validator = None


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


def register_release_workflows(validator):
    global _validator
    if not callable(validator):
        raise TypeError("release_validation_executor_required")
    _validator = validator
