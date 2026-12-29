"""各角色工具协议修订版与具名工具声明，供网关、前端展示与历史回放共用。"""

from dataclasses import dataclass, replace

from packages.contracts.agent.deployment_agent import (
    DeploymentCheckSpec,
    DeploymentReadResult,
    DeploymentReadSource,
    DeploymentReadTarget,
)
from packages.contracts.agent.review_agent import CandidateDiff, ReviewEvidence
from packages.contracts.agent.subagents import (
    AgentCancelRequest,
    AgentIntegrateRequest,
    AgentSendRequest,
    AgentSpawnRequest,
    AgentStatusRequest,
    AgentWaitRequest,
)
from packages.contracts.agent.turns import (
    AgentRunRole,
    AgentToolProtocolRevision,
    DEPLOYMENT_TOOL_PROTOCOL_REVISION,
    NAMED_FULL_TOOL_PROTOCOL_REVISION,
    NAMED_REVIEW_TOOL_PROTOCOL_REVISION,
    NAMED_SUBAGENT_READONLY_TOOL_PROTOCOL_REVISION,
    NAMED_SUBAGENT_WRITE_TOOL_PROTOCOL_REVISION,
    NAMED_VERIFY_TOOL_PROTOCOL_REVISION,
    OPERATOR_TOOL_PROTOCOL_REVISION,
    ToolDisplayKind as ToolDisplayKind,
    ToolGroup as ToolGroup,
)
from packages.contracts.agent.verification_agent import (
    CandidateListDirectory,
    CandidateReadFile,
    VerificationFinalize,
    VerificationQuery,
    VerificationRunPhase,
)
from packages.contracts.agent.web_tools import WebFetchRequest, WebSearchRequest
from packages.contracts.agent.workspace_edits import WorkspaceApplyPatch, WorkspaceCreateFile, WorkspaceDeleteFile
from packages.contracts.agent.workspace_ops import (
    BuildRequest,
    BuildResult,
    WorkspaceControlEnvironment,
    WorkspaceEnvironmentLogs,
    WorkspaceEnvironmentStatus,
    WorkspacePrepareEnvironment,
    WorkspaceSubmitCandidate,
)
from packages.contracts.agent.workspace_sandbox import (
    ComposeValidate,
    SandboxExec,
    WorkspaceDependencyPlan,
    WorkspaceHttpProbe,
    WorkspaceRunLint,
    WorkspaceRunTest,
)
from packages.contracts.agent.workspace_tools import (
    CodeListFiles,
    CodeReadFile,
    CodeRepoMap,
    CodeSearch,
    WorkspaceDiff,
    WorkspaceListDirectory,
    WorkspaceReadFile,
    WorkspaceRepoMap,
    WorkspaceSearch,
    WorkspaceStatusQuery,
)
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.operations.investigation import EvidenceRead, InvestigationRead


class TaskReadRequest(Contract):
    """读取当前任务目标、工作区编号与最新变更信息。"""


class WorkspaceOperationSubmit(Contract):
    """提交工作区物化操作并返回操作编号。"""

    workspace_id: Identifier


class OperationLookup(Contract):
    """按操作编号查询或等待异步操作。"""

    operation_id: Identifier


@dataclass(frozen=True)
class NamedToolDeclaration:
    action: str
    model_name: str
    parameters: type[Contract]
    role: AgentRunRole
    read_only: bool
    description: str | None = None
    display_kind: ToolDisplayKind = "json"
    tool_group: ToolGroup = "readonly"


NAMED_FULL_DEVELOPER_TOOLS: tuple[NamedToolDeclaration, ...] = (
    NamedToolDeclaration(
        "task.read", "task_read", TaskReadRequest, role="developer", read_only=True,
        description="读取当前任务状态、目标、可写范围、工作区编号与人工改动。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "submit_operation", "submit_operation", WorkspaceOperationSubmit, role="developer", read_only=False,
        description="从基准 Git 提交重新物化工作区。",
        display_kind="json", tool_group="delivery_web",
    ),
    NamedToolDeclaration(
        "query_operation", "query_operation", OperationLookup, role="developer", read_only=True,
        description="查询已有异步操作（如构建、环境准备、候选冻结）的状态和结果。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "await_operation", "await_operation", OperationLookup, role="developer", read_only=False,
        description="等待某个未完成的异步操作返回结果；操作未结束时会挂起并在完成后自动续跑。",
        display_kind="json", tool_group="delivery_web",
    ),
    NamedToolDeclaration(
        "workspace.list_directory", "workspace_list_directory", WorkspaceListDirectory, role="developer", read_only=True,
        description="列出工作区指定目录的直接子目录和文件。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.read_file", "workspace_read_file", WorkspaceReadFile, role="developer", read_only=True,
        description="按行号范围读取单个 UTF-8 文本文件。",
        display_kind="code", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.search", "workspace_search", WorkspaceSearch, role="developer", read_only=True,
        description="按关键词或正则搜索工作区文本，支持 glob 过滤与大小写选项。",
        display_kind="search", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.status", "workspace_status", WorkspaceStatusQuery, role="developer", read_only=True,
        description="查看当前工作区相对基准提交的新增、修改和删除文件清单及摘要。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.diff", "workspace_diff", WorkspaceDiff, role="developer", read_only=True,
        description="查看工作区单个文件相对基准提交的统一差异。",
        display_kind="code", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.repo_map", "workspace_repo_map", WorkspaceRepoMap, role="developer", read_only=True,
        description="分页查看工作区文件摘要和多语言符号索引。",
        display_kind="code", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.create_file", "workspace_create_file", WorkspaceCreateFile, role="developer", read_only=False,
        description="创建 UTF-8 文件（参数 path 与 content_utf8，默认自动建父目录）；覆盖已有文件传 overwrite=true，局部修改用 workspace_apply_patch。",
        display_kind="diff", tool_group="edit",
    ),
    NamedToolDeclaration(
        "workspace.apply_patch", "workspace_apply_patch", WorkspaceApplyPatch, role="developer", read_only=False,
        description="修改已有文件：同步执行 1 至 16 处精确文本替换并立即落盘，返回变更行数和最新摘要。",
        display_kind="diff", tool_group="edit",
    ),
    NamedToolDeclaration(
        "workspace.delete_file", "workspace_delete_file", WorkspaceDeleteFile, role="developer", read_only=False,
        description="删除工作区中的单个文件并立即落盘，返回最新工作区版本与摘要。",
        display_kind="diff", tool_group="edit",
    ),
    NamedToolDeclaration(
        "workspace.prepare_environment", "workspace_prepare_environment", WorkspacePrepareEnvironment, role="developer", read_only=False,
        description="传 workspace_id 准备断网隔离开发容器（异步，需配合 await_operation）。优先使用 cloudhelm.project.json 的 dev_environment.image/dockerfile，其次按 package.json/pyproject.toml 等探测，均无时回退 alpine:3.20；换镜像须先 dispose 再重新 prepare。",
        display_kind="json", tool_group="sandbox",
    ),
    NamedToolDeclaration(
        "workspace.control_environment", "workspace_control_environment", WorkspaceControlEnvironment, role="developer", read_only=False,
        description="传 workspace_id、environment_id 和 action，挂起（suspend）、恢复（resume）或销毁（dispose）开发容器环境（异步操作）。",
        display_kind="json", tool_group="sandbox",
    ),
    NamedToolDeclaration(
        "workspace.environment_status", "workspace_environment_status", WorkspaceEnvironmentStatus, role="developer", read_only=True,
        description="查看开发环境当前状态、版本号和已绑定代码摘要。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.environment_logs", "workspace_environment_logs", WorkspaceEnvironmentLogs, role="developer", read_only=True,
        description="读取开发容器指定服务的脱敏日志。",
        display_kind="terminal", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.run_test", "workspace_run_test", WorkspaceRunTest, role="developer", read_only=False,
        description="在隔离开发容器内运行项目声明的测试套件，代码改动会自动增量同步。",
        display_kind="terminal", tool_group="sandbox",
    ),
    NamedToolDeclaration(
        "workspace.run_lint", "workspace_run_lint", WorkspaceRunLint, role="developer", read_only=False,
        description="在隔离开发容器内运行项目声明的静态检查目标，代码改动会自动增量同步。",
        display_kind="terminal", tool_group="sandbox",
    ),
    NamedToolDeclaration(
        "workspace.http_probe", "workspace_http_probe", WorkspaceHttpProbe, role="developer", read_only=False,
        description="向隔离开发容器内指定服务发起 HTTP 探测请求。",
        display_kind="json", tool_group="sandbox",
    ),
    NamedToolDeclaration(
        "sandbox.exec", "sandbox_exec", SandboxExec, role="developer", read_only=False,
        description="在断网无密钥开发容器内执行测试或检查命令（禁止联网和 apk/apt/pip/npm install）；多步检查可直接用一条 sh -c 'cmd1 && cmd2' 合并执行。",
        display_kind="terminal", tool_group="sandbox",
    ),
    NamedToolDeclaration(
        "compose.validate", "compose_validate", ComposeValidate, role="developer", read_only=True,
        description="校验 Compose 文件及其 x-cloudhelm 运行配置声明并返回修正建议。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.dependency_plan", "workspace_dependency_plan", WorkspaceDependencyPlan, role="developer", read_only=True,
        description="查看项目声明的依赖清单与锁文件信息。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.submit_candidate", "workspace_submit_candidate", WorkspaceSubmitCandidate, role="developer", read_only=False,
        description="传 workspace_id，按当前最新工作区内容冻结为只读候选版本（异步操作，需配合 await_operation）。",
        display_kind="json", tool_group="delivery_web",
    ),
    NamedToolDeclaration(
        "build.request", "build_request", BuildRequest, role="developer", read_only=False,
        description="为已冻结的候选版本发起容器镜像构建（异步操作，共享宿主机需先 dispose 开发环境）。",
        display_kind="json", tool_group="delivery_web",
    ),
    NamedToolDeclaration(
        "build.result", "build_result", BuildResult, role="developer", read_only=True,
        description="查询构建任务状态、制品摘要与脱敏构建日志。",
        display_kind="json", tool_group="delivery_web",
    ),
    NamedToolDeclaration(
        "web.search", "web_search", WebSearchRequest, role="developer", read_only=True,
        description="通过 Hub 配置的搜索服务检索公开技术文档和网页。",
        display_kind="search", tool_group="delivery_web",
    ),
    NamedToolDeclaration(
        "web.fetch", "web_fetch", WebFetchRequest, role="developer", read_only=True,
        description="抓取单个公开 HTTP/HTTPS 页面并提取正文文本。",
        display_kind="code", tool_group="delivery_web",
    ),
)

NAMED_SUBAGENT_ORCHESTRATION_TOOLS: tuple[NamedToolDeclaration, ...] = (
    NamedToolDeclaration(
        "subagent.spawn", "agent_spawn", AgentSpawnRequest, role="developer", read_only=False,
        description="派生一个写代码隔离工作区子 Agent 或只读子 Agent 并行执行指定目标。",
        display_kind="subagent", tool_group="subagent",
    ),
    NamedToolDeclaration(
        "subagent.send", "agent_send", AgentSendRequest, role="developer", read_only=False,
        description="向运行中或空闲的子 Agent 会话继续发送引导（steer）或排队（queue）消息。",
        display_kind="subagent", tool_group="subagent",
    ),
    NamedToolDeclaration(
        "subagent.status", "agent_status", AgentStatusRequest, role="developer", read_only=True,
        description="查看单个或全部子 Agent 会话的运行状态、当前工具、改动文件清单与消耗。",
        display_kind="subagent", tool_group="subagent",
    ),
    NamedToolDeclaration(
        "subagent.wait", "agent_wait", AgentWaitRequest, role="developer", read_only=False,
        description="等待指定子 Agent 会话完成当前阶段（all 或 any）；未完成时挂起并在满足条件后自动唤醒。",
        display_kind="subagent", tool_group="subagent",
    ),
    NamedToolDeclaration(
        "subagent.integrate", "agent_integrate", AgentIntegrateRequest, role="developer", read_only=False,
        description="将指定写代码子 Agent 的独立工作区改动用 Git 三方合并回主工作区；有冲突时返回冲突文件与片段。",
        display_kind="subagent", tool_group="subagent",
    ),
    NamedToolDeclaration(
        "subagent.cancel", "agent_cancel", AgentCancelRequest, role="developer", read_only=False,
        description="停止指定子 Agent 会话并释放其占用的工作区锁。",
        display_kind="subagent", tool_group="subagent",
    ),
)

NAMED_SUBAGENT_WRITE_TOOLS: tuple[NamedToolDeclaration, ...] = tuple(
    replace(tool, role="subagent_write") for tool in NAMED_FULL_DEVELOPER_TOOLS
)

NAMED_SUBAGENT_READONLY_TOOLS: tuple[NamedToolDeclaration, ...] = (
    NamedToolDeclaration(
        "task.read", "task_read", TaskReadRequest, role="subagent_readonly", read_only=True,
        description="读取当前任务状态、目标、工作区编号与变更信息。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.list_directory", "workspace_list_directory", WorkspaceListDirectory, role="subagent_readonly", read_only=True,
        description="列出工作区指定目录的直接子目录和文件。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.read_file", "workspace_read_file", WorkspaceReadFile, role="subagent_readonly", read_only=True,
        description="按行号范围读取工作区中的单个 UTF-8 文本文件。",
        display_kind="code", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.search", "workspace_search", WorkspaceSearch, role="subagent_readonly", read_only=True,
        description="按关键词或正则搜索工作区文本，支持 glob 过滤与大小写选项。",
        display_kind="search", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.status", "workspace_status", WorkspaceStatusQuery, role="subagent_readonly", read_only=True,
        description="查看当前工作区相对基准提交的新增、修改和删除文件清单及摘要。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.diff", "workspace_diff", WorkspaceDiff, role="subagent_readonly", read_only=True,
        description="查看工作区单个文件相对基准提交的统一差异。",
        display_kind="code", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "workspace.repo_map", "workspace_repo_map", WorkspaceRepoMap, role="subagent_readonly", read_only=True,
        description="分页查看工作区文件摘要和多语言符号索引。",
        display_kind="code", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "code.list_files", "code_list_files", CodeListFiles, role="subagent_readonly", read_only=True,
        description="列出基准提交下指定目录的直接子目录和文件。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "code.read_file", "code_read_file", CodeReadFile, role="subagent_readonly", read_only=True,
        description="按行号范围只读查看基准提交中的单个文本文件。",
        display_kind="code", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "code.search", "code_search", CodeSearch, role="subagent_readonly", read_only=True,
        description="按关键字或正则表达式在基准提交源码中搜索。",
        display_kind="search", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "code.repo_map", "code_repo_map", CodeRepoMap, role="subagent_readonly", read_only=True,
        description="分页查看基准提交的仓库文件摘要和多语言符号索引。",
        display_kind="code", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "web.search", "web_search", WebSearchRequest, role="subagent_readonly", read_only=True,
        description="通过 Hub 配置的搜索服务检索公开技术文档和网页。",
        display_kind="search", tool_group="delivery_web",
    ),
    NamedToolDeclaration(
        "web.fetch", "web_fetch", WebFetchRequest, role="subagent_readonly", read_only=True,
        description="抓取单个公开 HTTP/HTTPS 页面并提取正文文本。",
        display_kind="code", tool_group="delivery_web",
    ),
)

NAMED_REVIEW_TOOLS: tuple[NamedToolDeclaration, ...] = (
    NamedToolDeclaration(
        "task.read", "task_read", TaskReadRequest, role="reviewer", read_only=True,
        description="读取当前任务状态与审查目标。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "candidate.list_directory", "candidate_list_directory", CandidateListDirectory, role="reviewer", read_only=True,
        description="列出候选版本指定目录的直接子项。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "candidate.read_file", "candidate_read_file", CandidateReadFile, role="reviewer", read_only=True,
        description="按行号范围读取候选版本中的单个文本文件。",
        display_kind="code", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "candidate.diff", "candidate_diff", CandidateDiff, role="reviewer", read_only=True,
        description="分页查看候选版本相对父提交的代码差异。",
        display_kind="code", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "review.evidence", "review_evidence", ReviewEvidence, role="reviewer", read_only=True,
        description="读取该候选版本绑定的构建与验收证据。",
        display_kind="json", tool_group="readonly",
    ),
)

NAMED_VERIFY_TOOLS: tuple[NamedToolDeclaration, ...] = (
    NamedToolDeclaration(
        "task.read", "task_read", TaskReadRequest, role="verifier", read_only=True,
        description="读取当前任务状态与验收目标。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "candidate.list_directory", "candidate_list_directory", CandidateListDirectory, role="verifier", read_only=True,
        description="列出候选版本指定目录的直接子项。",
        display_kind="json", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "candidate.read_file", "candidate_read_file", CandidateReadFile, role="verifier", read_only=True,
        description="按行号范围读取候选版本中的单个文本文件。",
        display_kind="code", tool_group="readonly",
    ),
    NamedToolDeclaration(
        "verification.run_phase", "verification_run_phase", VerificationRunPhase, role="verifier", read_only=False,
        description="执行服务端准备好的正式验收阶段并获取实际检查结果。",
        display_kind="terminal", tool_group="sandbox",
    ),
    NamedToolDeclaration(
        "verification.finalize", "verification_finalize", VerificationFinalize, role="verifier", read_only=False,
        description="汇总已执行阶段并生成只读验收报告。",
        display_kind="json", tool_group="delivery_web",
    ),
    NamedToolDeclaration(
        "verification.result", "verification_result", VerificationQuery, role="verifier", read_only=True,
        description="查询本轮候选版本已生成的验收报告。",
        display_kind="json", tool_group="readonly",
    ),
)

NAMED_TOOL_PROTOCOLS: dict[AgentToolProtocolRevision, tuple[NamedToolDeclaration, ...]] = {
    NAMED_FULL_TOOL_PROTOCOL_REVISION: (
        *NAMED_FULL_DEVELOPER_TOOLS,
        *NAMED_SUBAGENT_ORCHESTRATION_TOOLS,
    ),
    NAMED_SUBAGENT_WRITE_TOOL_PROTOCOL_REVISION: NAMED_SUBAGENT_WRITE_TOOLS,
    NAMED_SUBAGENT_READONLY_TOOL_PROTOCOL_REVISION: NAMED_SUBAGENT_READONLY_TOOLS,
    NAMED_REVIEW_TOOL_PROTOCOL_REVISION: NAMED_REVIEW_TOOLS,
    NAMED_VERIFY_TOOL_PROTOCOL_REVISION: NAMED_VERIFY_TOOLS,
    DEPLOYMENT_TOOL_PROTOCOL_REVISION: (
        NamedToolDeclaration(
            "deployment.read_source", "deployment_read_source", DeploymentReadSource,
            role="deployment_planner", read_only=True, description=DeploymentReadSource.__doc__,
            display_kind="json", tool_group="readonly",
        ),
        NamedToolDeclaration(
            "deployment.check_spec", "deployment_check_spec", DeploymentCheckSpec,
            role="deployment_planner", read_only=True, description=DeploymentCheckSpec.__doc__,
            display_kind="json", tool_group="readonly",
        ),
        NamedToolDeclaration(
            "deployment.read_target", "deployment_read_target", DeploymentReadTarget,
            role="deployment_planner", read_only=True, description=DeploymentReadTarget.__doc__,
            display_kind="json", tool_group="readonly",
        ),
        NamedToolDeclaration(
            "deployment.read_result", "deployment_read_result", DeploymentReadResult,
            role="deployment_planner", read_only=True, description=DeploymentReadResult.__doc__,
            display_kind="json", tool_group="readonly",
        ),
    ),
    OPERATOR_TOOL_PROTOCOL_REVISION: (
        NamedToolDeclaration(
            "incident.read", "incident_read", InvestigationRead, role="operator", read_only=True,
            description="查看当前故障、预设诊断和最新探测结果。",
            display_kind="json", tool_group="readonly",
        ),
        NamedToolDeclaration(
            "incident.version", "incident_version", InvestigationRead, role="operator", read_only=True,
            description="核对故障发生时的发布版本和目标机最近一次上报的各服务版本及状态。",
            display_kind="json", tool_group="readonly",
        ),
        NamedToolDeclaration(
            "incident.evidence", "incident_evidence", EvidenceRead, role="operator", read_only=True,
            description="查看故障附近指定服务的脱敏日志、指标和事件，留意缺口和截断。",
            display_kind="terminal", tool_group="readonly",
        ),
    ),
}

NAMED_TOOL_ACTIONS = {tool.model_name: tool.action for tools in NAMED_TOOL_PROTOCOLS.values() for tool in tools}
