"""冻结工作区候选版本、发起镜像构建与管理开发环境的 Agent 工具参数。"""

from typing import Literal

from pydantic import Field

from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.projects.descriptor import ServiceKey
from packages.contracts.sandboxes.development import DevelopmentEnvironmentId


class WorkspaceSubmitCandidate(Contract):
    """按当前工作区内容冻结只读候选版本。"""

    workspace_id: Identifier


class BuildRequest(Contract):
    """为已冻结的候选版本发起容器镜像构建。"""

    workspace_id: Identifier
    candidate_id: Identifier


class BuildResult(Contract):
    """查询构建状态并分页读取脱敏构建日志。"""

    operation_id: Identifier
    log_role: ServiceKey | None = None
    log_offset: int = Field(default=0, strict=True, ge=0)
    max_bytes: int = Field(default=8192, strict=True, ge=4, le=8192)


WORKSPACE_BUILD_SCHEMAS = {
    "workspace.submit_candidate": WorkspaceSubmitCandidate,
    "build.request": BuildRequest,
    "build.result": BuildResult,
}

WORKSPACE_BUILD_WRITES = {"workspace.submit_candidate", "build.request"}


class WorkspacePrepareEnvironment(Contract):
    """为当前工作区准备隔离开发环境。"""

    workspace_id: Identifier


class WorkspaceControlEnvironment(WorkspacePrepareEnvironment):
    """挂起、恢复或销毁已有的隔离开发环境。"""

    environment_id: DevelopmentEnvironmentId
    action: Literal["suspend", "resume", "dispose"]


class WorkspaceEnvironmentStatus(Contract):
    """读取当前工作区最近的开发环境状态。"""

    workspace_id: Identifier


class WorkspaceEnvironmentLogs(WorkspaceEnvironmentStatus):
    """读取开发环境中指定服务的脱敏日志。"""

    environment_id: DevelopmentEnvironmentId
    service: ServiceKey
    max_lines: int = Field(default=80, strict=True, ge=1, le=160)


WORKSPACE_ENVIRONMENT_SCHEMAS = {
    "workspace.prepare_environment": WorkspacePrepareEnvironment,
    "workspace.control_environment": WorkspaceControlEnvironment,
    "workspace.environment_status": WorkspaceEnvironmentStatus,
    "workspace.environment_logs": WorkspaceEnvironmentLogs,
}

WORKSPACE_ENVIRONMENT_WRITES = {
    "workspace.prepare_environment", "workspace.control_environment",
}
