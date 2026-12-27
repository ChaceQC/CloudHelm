"""各角色工具协议修订版与具名工具声明，供网关与历史回放共用。"""

from dataclasses import dataclass

from packages.contracts.agent.deployment_agent import (
    DeploymentCheckSpec,
    DeploymentReadResult,
    DeploymentReadSource,
    DeploymentReadTarget,
)
from packages.contracts.agent.review_agent import CandidateDiff, ReviewEvidence
from packages.contracts.agent.turns import (
    AgentRunRole,
    AgentToolProtocolRevision,
    DEPLOYMENT_TOOL_PROTOCOL_REVISION,
    NAMED_COORDINATOR_TOOL_PROTOCOL_REVISION,
    NAMED_FULL_TOOL_PROTOCOL_REVISION,
    NAMED_REVIEW_TOOL_PROTOCOL_REVISION,
    NAMED_VERIFY_TOOL_PROTOCOL_REVISION,
    OPERATOR_TOOL_PROTOCOL_REVISION,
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
from packages.contracts.tasks.messages import AwaitAnswer, InboxQuery, ProcessMessage, SendMessage
from packages.contracts.tasks.proposals import (
    AwaitInterfaceProposal,
    ListInterfaceProposals,
    ProposeInterfaceChange,
)


class TaskReadRequest(Contract):
    """读取当前任务目标、工作项分工、工作区编号与协作信息。"""


class WorkspaceOperationSubmit(Contract):
    """提交工作区物化操作并返回操作回执。"""

    workspace_id: Identifier


class OperationLookup(Contract):
    operation_id: Identifier


class PeerDiff(CandidateDiff):
    """按同一任务中其他开发项提交的候选编号，分页查看相对起始提交的改动。"""

    candidate_id: Identifier


@dataclass(frozen=True)
class NamedToolDeclaration:
    action: str
    model_name: str
    parameters: type[Contract]
    role: AgentRunRole
    read_only: bool
    description: str | None = None


NAMED_FULL_DEVELOPER_TOOLS: tuple[NamedToolDeclaration, ...] = (
    NamedToolDeclaration("task.read", "task_read", TaskReadRequest, role="developer", read_only=True,
                         description="读取当前任务状态、工作项目标、可写范围、工作区编号与人工改动。"),
    NamedToolDeclaration("submit_operation", "submit_operation", WorkspaceOperationSubmit, role="developer", read_only=False,
                         description="从基准 Git 提交重新物化工作区。"),
    NamedToolDeclaration("query_operation", "query_operation", OperationLookup, role="developer", read_only=True,
                         description="查询已有异步操作（如构建、环境准备、候选冻结）的状态和结果。"),
    NamedToolDeclaration("await_operation", "await_operation", OperationLookup, role="developer", read_only=False,
                         description="等待某个未完成的异步操作返回结果；操作未结束时会挂起并在完成后自动续跑。"),
    NamedToolDeclaration("workspace.list_directory", "workspace_list_directory", WorkspaceListDirectory, role="developer", read_only=True,
                         description="列出工作区指定目录的直接子目录和文件。"),
    NamedToolDeclaration("workspace.read_file", "workspace_read_file", WorkspaceReadFile, role="developer", read_only=True,
                         description="按行号范围读取单个 UTF-8 文本文件。"),
    NamedToolDeclaration("workspace.search", "workspace_search", WorkspaceSearch, role="developer", read_only=True,
                         description="按关键词或正则搜索工作区文本，支持 glob 过滤与大小写选项。"),
    NamedToolDeclaration("workspace.status", "workspace_status", WorkspaceStatusQuery, role="developer", read_only=True,
                         description="查看当前工作区相对基准提交的新增、修改和删除文件清单及摘要。"),
    NamedToolDeclaration("workspace.diff", "workspace_diff", WorkspaceDiff, role="developer", read_only=True,
                         description="查看工作区单个文件相对基准提交的统一差异。"),
    NamedToolDeclaration("workspace.repo_map", "workspace_repo_map", WorkspaceRepoMap, role="developer", read_only=True,
                         description="分页查看工作区文件摘要和多语言符号索引。"),
    NamedToolDeclaration("workspace.create_file", "workspace_create_file", WorkspaceCreateFile, role="developer", read_only=False,
                         description="仅用于新建尚不存在的 UTF-8 文件并同步落盘（已有文件请直接用 workspace_apply_patch）；目录不存在时传 create_parents=true。"),
    NamedToolDeclaration("workspace.apply_patch", "workspace_apply_patch", WorkspaceApplyPatch, role="developer", read_only=False,
                         description="修改已有文件：同步执行 1 至 16 处精确文本替换并立即落盘返回变更行数和最新摘要。"),
    NamedToolDeclaration("workspace.delete_file", "workspace_delete_file", WorkspaceDeleteFile, role="developer", read_only=False,
                         description="同步删除工作区中的单个文件并立即落盘返回最新工作区版本与摘要。"),
    NamedToolDeclaration("workspace.prepare_environment", "workspace_prepare_environment", WorkspacePrepareEnvironment, role="developer", read_only=False,
                         description="只需传 workspace_id，为当前工作区准备隔离开发容器环境（异步操作，需配合 await_operation）。"),
    NamedToolDeclaration("workspace.control_environment", "workspace_control_environment", WorkspaceControlEnvironment, role="developer", read_only=False,
                         description="只需传 workspace_id、environment_id 和 action，挂起（suspend）、恢复（resume）或销毁（dispose）开发容器环境（异步操作）。"),
    NamedToolDeclaration("workspace.environment_status", "workspace_environment_status", WorkspaceEnvironmentStatus, role="developer", read_only=True,
                         description="查看开发环境当前状态、版本号和已绑定代码摘要。"),
    NamedToolDeclaration("workspace.environment_logs", "workspace_environment_logs", WorkspaceEnvironmentLogs, role="developer", read_only=True,
                         description="读取开发容器指定服务的脱敏日志。"),
    NamedToolDeclaration("workspace.run_test", "workspace_run_test", WorkspaceRunTest, role="developer", read_only=False,
                         description="在隔离开发容器内运行项目声明的测试套件，代码改动会自动增量同步。"),
    NamedToolDeclaration("workspace.run_lint", "workspace_run_lint", WorkspaceRunLint, role="developer", read_only=False,
                         description="在隔离开发容器内运行项目声明的静态检查目标，代码改动会自动增量同步。"),
    NamedToolDeclaration("workspace.http_probe", "workspace_http_probe", WorkspaceHttpProbe, role="developer", read_only=False,
                         description="向隔离开发容器内指定服务发起 HTTP 探测请求。"),
    NamedToolDeclaration("sandbox.exec", "sandbox_exec", SandboxExec, role="developer", read_only=False,
                         description="在断网无密钥的隔离开发容器内执行测试或调试命令（支持 env 环境变量与常规工具）。"),
    NamedToolDeclaration("compose.validate", "compose_validate", ComposeValidate, role="developer", read_only=True,
                         description="校验 Compose 文件及其 x-cloudhelm 运行配置声明并返回修正建议。"),
    NamedToolDeclaration("workspace.dependency_plan", "workspace_dependency_plan", WorkspaceDependencyPlan, role="developer", read_only=True,
                         description="查看项目声明的依赖清单与锁文件信息。"),
    NamedToolDeclaration("workspace.submit_candidate", "workspace_submit_candidate", WorkspaceSubmitCandidate, role="developer", read_only=False,
                         description="只需传 workspace_id，按当前最新工作区内容冻结为只读候选版本（异步操作，需配合 await_operation）。"),
    NamedToolDeclaration("build.request", "build_request", BuildRequest, role="developer", read_only=False,
                         description="为已冻结的候选版本发起容器镜像构建（异步操作，共享宿主机需先 dispose 开发环境）。"),
    NamedToolDeclaration("build.result", "build_result", BuildResult, role="developer", read_only=True,
                         description="查询构建任务状态、制品摘要与脱敏构建日志。"),
    NamedToolDeclaration("web.search", "web_search", WebSearchRequest, role="developer", read_only=True,
                         description="通过 Hub 配置的搜索服务检索公开技术文档和网页。"),
    NamedToolDeclaration("web.fetch", "web_fetch", WebFetchRequest, role="developer", read_only=True,
                         description="抓取单个公开 HTTP/HTTPS 页面并提取正文文本。"),
)

NAMED_REVIEW_TOOLS: tuple[NamedToolDeclaration, ...] = (
    NamedToolDeclaration("task.read", "task_read", TaskReadRequest, role="reviewer", read_only=True,
                         description="读取当前任务状态与审查目标。"),
    NamedToolDeclaration("candidate.list_directory", "candidate_list_directory", CandidateListDirectory, role="reviewer", read_only=True,
                         description="列出候选版本指定目录的直接子项。"),
    NamedToolDeclaration("candidate.read_file", "candidate_read_file", CandidateReadFile, role="reviewer", read_only=True,
                         description="按行号范围读取候选版本中的单个文本文件。"),
    NamedToolDeclaration("candidate.diff", "candidate_diff", CandidateDiff, role="reviewer", read_only=True,
                         description="分页查看候选版本相对父提交的代码差异。"),
    NamedToolDeclaration("review.evidence", "review_evidence", ReviewEvidence, role="reviewer", read_only=True,
                         description="读取该候选版本绑定的构建与验收证据。"),
)

NAMED_VERIFY_TOOLS: tuple[NamedToolDeclaration, ...] = (
    NamedToolDeclaration("task.read", "task_read", TaskReadRequest, role="verifier", read_only=True,
                         description="读取当前任务状态与验收目标。"),
    NamedToolDeclaration("candidate.list_directory", "candidate_list_directory", CandidateListDirectory, role="verifier", read_only=True,
                         description="列出候选版本指定目录的直接子项。"),
    NamedToolDeclaration("candidate.read_file", "candidate_read_file", CandidateReadFile, role="verifier", read_only=True,
                         description="按行号范围读取候选版本中的单个文本文件。"),
    NamedToolDeclaration("verification.run_phase", "verification_run_phase", VerificationRunPhase, role="verifier", read_only=False,
                         description="执行服务端准备好的正式验收阶段并获取实际检查结果。"),
    NamedToolDeclaration("verification.finalize", "verification_finalize", VerificationFinalize, role="verifier", read_only=False,
                         description="汇总已执行阶段生成不可变验收报告。"),
    NamedToolDeclaration("verification.result", "verification_result", VerificationQuery, role="verifier", read_only=True,
                         description="查询本轮候选版本已生成的验收报告。"),
)

NAMED_COORDINATOR_TOOLS: tuple[NamedToolDeclaration, ...] = (
    NamedToolDeclaration("task.read", "task_read", TaskReadRequest, role="coordinator", read_only=True,
                         description="读取当前任务目标、可写文件清单、工作项进度、已提交候选与待复核接口变更提案。"),
    NamedToolDeclaration("code.list_files", "code_list_files", CodeListFiles, role="coordinator", read_only=True,
                         description="列出基准提交下指定目录的直接子目录和文件。"),
    NamedToolDeclaration("code.read_file", "code_read_file", CodeReadFile, role="coordinator", read_only=True,
                         description="按行号范围只读查看基准提交中的单个文本文件。"),
    NamedToolDeclaration("code.search", "code_search", CodeSearch, role="coordinator", read_only=True,
                         description="按关键字或正则表达式在基准提交源码中搜索。"),
    NamedToolDeclaration("code.repo_map", "code_repo_map", CodeRepoMap, role="coordinator", read_only=True,
                         description="分页查看基准提交的仓库文件摘要和多语言符号索引。"),
    NamedToolDeclaration("proposal.list", "proposal_list", ListInterfaceProposals, role="coordinator", read_only=True,
                         description="查看当前任务的公共接口变更提案列表及历史裁决。"),
    NamedToolDeclaration("peer.diff", "peer_diff", PeerDiff, role="coordinator", read_only=True,
                         description="按开发项已提交的候选编号分页查看相对基准提交的代码改动。"),
    NamedToolDeclaration("web.search", "web_search", WebSearchRequest, role="coordinator", read_only=True,
                         description="通过 Hub 配置的搜索服务检索公开技术文档。"),
    NamedToolDeclaration("web.fetch", "web_fetch", WebFetchRequest, role="coordinator", read_only=True,
                         description="抓取单个公开 HTTP/HTTPS 页面并提取正文文本。"),
)

NAMED_TOOL_PROTOCOLS: dict[AgentToolProtocolRevision, tuple[NamedToolDeclaration, ...]] = {
    NAMED_FULL_TOOL_PROTOCOL_REVISION: (
        *NAMED_FULL_DEVELOPER_TOOLS,
        NamedToolDeclaration("message.send", "message_send", SendMessage, role="developer", read_only=False,
                             description="向同任务的开发项提问或回复。重试沿用原 message_id，回复时将原问题编号传入 reply_to。"),
        NamedToolDeclaration("message.inbox", "message_inbox", InboxQuery, role="developer", read_only=False,
                             description="读取收件箱来信并登记送达。"),
        NamedToolDeclaration("message.process", "message_process", ProcessMessage, role="developer", read_only=False,
                             description="将已处理的来信标记为已处理（回复问题时会自动标记）。"),
        NamedToolDeclaration("message.await", "message_await", AwaitAnswer, role="developer", read_only=False,
                             description="等待同事回复：有答案立即返回，否则挂起并在收到回复后续跑。"),
        NamedToolDeclaration("peer.diff", "peer_diff", PeerDiff, role="developer", read_only=True,
                             description="按 task_read 返回的 collaboration.peer_candidates 中的候选编号查看同事的代码差异。"),
        NamedToolDeclaration("proposal.submit", "proposal_submit", ProposeInterfaceChange, role="developer", read_only=False,
                             description="向协调者提交跨模块公共接口或可写路径变更提案，重试沿用相同 proposal_key。"),
        NamedToolDeclaration("proposal.await", "proposal_await", AwaitInterfaceProposal, role="developer", read_only=False,
                             description="等待协调者复核指定的接口变更提案：已裁决立即返回，否则挂起并在生效后续跑。"),
        NamedToolDeclaration("proposal.list", "proposal_list", ListInterfaceProposals, role="developer", read_only=True,
                             description="查看当前任务的公共接口变更提案与裁决结果。"),
    ),
    NAMED_REVIEW_TOOL_PROTOCOL_REVISION: NAMED_REVIEW_TOOLS,
    NAMED_VERIFY_TOOL_PROTOCOL_REVISION: NAMED_VERIFY_TOOLS,
    NAMED_COORDINATOR_TOOL_PROTOCOL_REVISION: NAMED_COORDINATOR_TOOLS,
    DEPLOYMENT_TOOL_PROTOCOL_REVISION: (
        NamedToolDeclaration("deployment.read_source", "deployment_read_source", DeploymentReadSource,
                             role="deployment_planner", read_only=True, description=DeploymentReadSource.__doc__),
        NamedToolDeclaration("deployment.check_spec", "deployment_check_spec", DeploymentCheckSpec,
                             role="deployment_planner", read_only=True, description=DeploymentCheckSpec.__doc__),
        NamedToolDeclaration("deployment.read_target", "deployment_read_target", DeploymentReadTarget,
                             role="deployment_planner", read_only=True, description=DeploymentReadTarget.__doc__),
        NamedToolDeclaration("deployment.read_result", "deployment_read_result", DeploymentReadResult,
                             role="deployment_planner", read_only=True, description=DeploymentReadResult.__doc__),
    ),
    OPERATOR_TOOL_PROTOCOL_REVISION: (
        NamedToolDeclaration("incident.read", "incident_read", InvestigationRead, role="operator", read_only=True,
                             description="查看当前故障、预设诊断和最新探测结果。"),
        NamedToolDeclaration("incident.version", "incident_version", InvestigationRead, role="operator", read_only=True,
                             description="核对故障发生时的发布版本和目标机最近一次上报的各服务版本及状态。"),
        NamedToolDeclaration("incident.evidence", "incident_evidence", EvidenceRead, role="operator", read_only=True,
                             description="查看故障附近指定服务的脱敏日志、指标和事件，留意缺口和截断。"),
    ),
}

NAMED_TOOL_ACTIONS = {tool.model_name: tool.action for tools in NAMED_TOOL_PROTOCOLS.values() for tool in tools}
