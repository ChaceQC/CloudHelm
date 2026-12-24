"""Tool protocol revisions and named action declarations shared with history readers."""

from dataclasses import dataclass
from typing import Literal

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p1.investigation import EvidenceRead, InvestigationRead
from packages.contracts.p2.deployment import (
    DeploymentCheckSpec, DeploymentReadResult, DeploymentReadSource, DeploymentReadTarget,
)
from packages.contracts.p2.messages import AwaitAnswer, InboxQuery, ProcessMessage, SendMessage
from packages.contracts.p2.review_agent import CandidateDiff, ReviewEvidence
from packages.contracts.p2.verification_agent import (
    CandidateListDirectory,
    CandidateReadFile,
    VerificationFinalize,
    VerificationQuery,
    VerificationRunPhase,
)
from packages.contracts.p2.web_tools import WebFetchRequest, WebSearchRequest
from packages.contracts.p2.workspace_builds import BuildRequest, BuildResult, WorkspaceSubmitCandidate
from packages.contracts.p2.workspace_edits import WorkspaceApplyPatch, WorkspaceCreateFile, WorkspaceDeleteFile
from packages.contracts.p2.workspace_environment import (
    WorkspaceControlEnvironment,
    WorkspaceEnvironmentLogs,
    WorkspaceEnvironmentStatus,
    WorkspacePrepareEnvironment,
)
from packages.contracts.p2.workspace_sandbox import (
    ComposeValidate,
    SandboxExec,
    WorkspaceDependencyPlan,
    WorkspaceHttpProbe,
    WorkspaceRunLint,
    WorkspaceRunTest,
)
from packages.contracts.p2.workspace_tools import (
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


NAMED_FULL_TOOL_PROTOCOL_REVISION = "named-r5"
NAMED_REVIEW_TOOL_PROTOCOL_REVISION = "named-review-r1"
NAMED_VERIFY_TOOL_PROTOCOL_REVISION = "named-verify-r1"
NAMED_COORDINATOR_TOOL_PROTOCOL_REVISION = "named-coordinator-r2"
OPERATOR_TOOL_PROTOCOL_REVISION = "p5-operations-tools-r2"
DEPLOYMENT_TOOL_PROTOCOL_REVISION = "deployment-tools-r2"

AgentRunRole = Literal["developer", "verifier", "reviewer", "coordinator", "operator", "deployment_planner"]
AgentToolProtocolRevision = Literal[
    "named-r5", "named-review-r1", "named-verify-r1", "named-coordinator-r2", "p5-operations-tools-r2",
    "deployment-tools-r2",
]


class TaskReadRequest(Contract):
    """Read current Task and WorkItem goal, workspace ID and human handoff summary."""


class WorkspaceOperationSubmit(Contract):
    """Submit workspace materialization and return its operation receipt."""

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
                         description="Read the current Task state, work item goal, workspace ID and human changes."),
    NamedToolDeclaration("submit_operation", "submit_operation", WorkspaceOperationSubmit, role="developer", read_only=False,
                         description="Materialize the workspace from the registered Git base commit."),
    NamedToolDeclaration("query_operation", "query_operation", OperationLookup, role="developer", read_only=True,
                         description="Check the status and any confirmed result of an existing operation."),
    NamedToolDeclaration("await_operation", "await_operation", OperationLookup, role="developer", read_only=False,
                         description="Wait for a confirmed result when an existing operation blocks the next step."),
    NamedToolDeclaration("workspace.list_directory", "workspace_list_directory", WorkspaceListDirectory, role="developer", read_only=True,
                         description="List direct children of a workspace directory."),
    NamedToolDeclaration("workspace.read_file", "workspace_read_file", WorkspaceReadFile, role="developer", read_only=True,
                         description="Read a bounded UTF-8 line range from one workspace file."),
    NamedToolDeclaration("workspace.search", "workspace_search", WorkspaceSearch, role="developer", read_only=True,
                         description="Search workspace text by literal or bounded regex, optionally filtered by glob or case_sensitive."),
    NamedToolDeclaration("workspace.status", "workspace_status", WorkspaceStatusQuery, role="developer", read_only=True,
                         description="List workspace files added, modified or deleted relative to the materialized base commit."),
    NamedToolDeclaration("workspace.diff", "workspace_diff", WorkspaceDiff, role="developer", read_only=True,
                         description="View a unified diff of one workspace file against the materialized base commit."),
    NamedToolDeclaration("workspace.repo_map", "workspace_repo_map", WorkspaceRepoMap, role="developer", read_only=True,
                         description="Inspect a bounded multi-language repository symbol map with file digests."),
    NamedToolDeclaration("workspace.create_file", "workspace_create_file", WorkspaceCreateFile, role="developer", read_only=False,
                         description="Create one new UTF-8 file; set create_parents=true to safely create missing parent directories."),
    NamedToolDeclaration("workspace.apply_patch", "workspace_apply_patch", WorkspaceApplyPatch, role="developer", read_only=False,
                         description="Apply one or up to 16 sequential unique literal replacements atomically to one file."),
    NamedToolDeclaration("workspace.delete_file", "workspace_delete_file", WorkspaceDeleteFile, role="developer", read_only=False,
                         description="Delete one existing workspace file matching its exact digest."),
    NamedToolDeclaration("workspace.prepare_environment", "workspace_prepare_environment", WorkspacePrepareEnvironment, role="developer", read_only=False,
                         description="Prepare the isolated development sandbox environment for this workspace."),
    NamedToolDeclaration("workspace.control_environment", "workspace_control_environment", WorkspaceControlEnvironment, role="developer", read_only=False,
                         description="Suspend, resume or dispose the workspace development environment."),
    NamedToolDeclaration("workspace.environment_status", "workspace_environment_status", WorkspaceEnvironmentStatus, role="developer", read_only=True,
                         description="Read the current development environment status and revisions."),
    NamedToolDeclaration("workspace.environment_logs", "workspace_environment_logs", WorkspaceEnvironmentLogs, role="developer", read_only=True,
                         description="Read bounded, redacted logs from a declared development container service."),
    NamedToolDeclaration("workspace.run_test", "workspace_run_test", WorkspaceRunTest, role="developer", read_only=False,
                         description="Run a project-declared test suite (e.g. unittest/pytest/vitest) inside the isolated sandbox container."),
    NamedToolDeclaration("workspace.run_lint", "workspace_run_lint", WorkspaceRunLint, role="developer", read_only=False,
                         description="Run a project-declared static check / lint target inside the isolated sandbox container."),
    NamedToolDeclaration("workspace.http_probe", "workspace_http_probe", WorkspaceHttpProbe, role="developer", read_only=False,
                         description="Send a bounded HTTP probe request to a declared service inside the isolated sandbox."),
    NamedToolDeclaration("sandbox.exec", "sandbox_exec", SandboxExec, role="developer", read_only=False,
                         description="Execute one allowlisted argv command (built-in or declared in cloudhelm.project.json dev_environment.allowed_executables) directly inside the isolated development container (never host shell)."),
    NamedToolDeclaration("compose.validate", "compose_validate", ComposeValidate, role="developer", read_only=True,
                         description="Validate a Compose file or draft against CloudHelm's safe subset and return fix suggestions."),
    NamedToolDeclaration("workspace.dependency_plan", "workspace_dependency_plan", WorkspaceDependencyPlan, role="developer", read_only=True,
                         description="Inspect declared dependency manifests/lockfiles for controlled offline cache updates."),
    NamedToolDeclaration("workspace.submit_candidate", "workspace_submit_candidate", WorkspaceSubmitCandidate, role="developer", read_only=False,
                         description="Freeze the current workspace snapshot into an immutable candidate."),
    NamedToolDeclaration("build.request", "build_request", BuildRequest, role="developer", read_only=False,
                         description="Request an immutable container build for a frozen candidate."),
    NamedToolDeclaration("build.result", "build_result", BuildResult, role="developer", read_only=True,
                         description="Inspect the status, artifacts and bounded diagnostics of a build operation."),
    NamedToolDeclaration("web.search", "web_search", WebSearchRequest, role="developer", read_only=True,
                         description="Search public technical docs and web pages via the Hub's configured SearXNG service."),
    NamedToolDeclaration("web.fetch", "web_fetch", WebFetchRequest, role="developer", read_only=True,
                         description="Fetch one public HTTP/HTTPS page and extract readable text."),
)

NAMED_REVIEW_TOOLS: tuple[NamedToolDeclaration, ...] = (
    NamedToolDeclaration("task.read", "task_read", TaskReadRequest, role="reviewer", read_only=True,
                         description="Read current Task state and work item goal."),
    NamedToolDeclaration("candidate.list_directory", "candidate_list_directory", CandidateListDirectory, role="reviewer", read_only=True,
                         description="List direct children of a fixed candidate directory."),
    NamedToolDeclaration("candidate.read_file", "candidate_read_file", CandidateReadFile, role="reviewer", read_only=True,
                         description="Read a bounded UTF-8 range from a fixed candidate file."),
    NamedToolDeclaration("candidate.diff", "candidate_diff", CandidateDiff, role="reviewer", read_only=True,
                         description="View paginated diffs of the fixed candidate against its parent commit."),
    NamedToolDeclaration("review.evidence", "review_evidence", ReviewEvidence, role="reviewer", read_only=True,
                         description="Read server-bound build and verification evidence references for the fixed candidate."),
)

NAMED_VERIFY_TOOLS: tuple[NamedToolDeclaration, ...] = (
    NamedToolDeclaration("task.read", "task_read", TaskReadRequest, role="verifier", read_only=True,
                         description="Read current Task state and work item goal."),
    NamedToolDeclaration("candidate.list_directory", "candidate_list_directory", CandidateListDirectory, role="verifier", read_only=True,
                         description="List direct children of a fixed candidate directory."),
    NamedToolDeclaration("candidate.read_file", "candidate_read_file", CandidateReadFile, role="verifier", read_only=True,
                         description="Read a bounded UTF-8 range from a fixed candidate file."),
    NamedToolDeclaration("verification.run_phase", "verification_run_phase", VerificationRunPhase, role="verifier", read_only=False,
                         description="Execute the server-prepared formal verification phase on the fixed candidate."),
    NamedToolDeclaration("verification.finalize", "verification_finalize", VerificationFinalize, role="verifier", read_only=False,
                         description="Finalize the recorded phases into an immutable verification report."),
    NamedToolDeclaration("verification.result", "verification_result", VerificationQuery, role="verifier", read_only=True,
                         description="Query an existing verification report for this candidate and round."),
)

NAMED_COORDINATOR_TOOLS: tuple[NamedToolDeclaration, ...] = (
    NamedToolDeclaration("task.read", "task_read", TaskReadRequest, role="coordinator", read_only=True,
                         description="读取当前任务目标、可写文件清单和各工作项进度，用于制定分工或返工建议。"),
    NamedToolDeclaration("code.list_files", "code_list_files", CodeListFiles, role="coordinator", read_only=True,
                         description="列出基准提交下指定目录的直接子目录和文件，用于了解仓库结构。"),
    NamedToolDeclaration("code.read_file", "code_read_file", CodeReadFile, role="coordinator", read_only=True,
                         description="按行号范围只读查看基准提交中的单个文本文件，自动过滤敏感内容。"),
    NamedToolDeclaration("code.search", "code_search", CodeSearch, role="coordinator", read_only=True,
                         description="按关键字或正则表达式在基准提交源码中搜索，可按目录或 glob 过滤。"),
    NamedToolDeclaration("code.repo_map", "code_repo_map", CodeRepoMap, role="coordinator", read_only=True,
                         description="分页查看基准提交的仓库文件摘要和多语言符号索引。"),
    NamedToolDeclaration("web.search", "web_search", WebSearchRequest, role="coordinator", read_only=True,
                         description="Search public technical docs and web pages via the Hub's configured SearXNG service."),
    NamedToolDeclaration("web.fetch", "web_fetch", WebFetchRequest, role="coordinator", read_only=True,
                         description="Fetch one public HTTP/HTTPS page and extract readable text."),
)

NAMED_TOOL_PROTOCOLS: dict[AgentToolProtocolRevision, tuple[NamedToolDeclaration, ...]] = {
    NAMED_FULL_TOOL_PROTOCOL_REVISION: (
        *NAMED_FULL_DEVELOPER_TOOLS,
        NamedToolDeclaration("message.send", "message_send", SendMessage, role="developer", read_only=False,
                             description="向同任务的开发项提问或回复。重试沿用原 message_id。回复时将原问题编号传入 reply_to。"),
        NamedToolDeclaration("message.inbox", "message_inbox", InboxQuery, role="developer", read_only=False,
                             description="读取自己的收件箱并登记送达。返回消息数组，含发件人、原问题编号和处理状态。"),
        NamedToolDeclaration("message.process", "message_process", ProcessMessage, role="developer", read_only=False,
                             description="将已处理的来信标记为已处理。回复问题时平台会自动标记。"),
        NamedToolDeclaration("message.await", "message_await", AwaitAnswer, role="developer", read_only=False,
                             description="需要答案才能继续时，用提问返回的 message_id 等待回复。有答案就返回，否则结束本轮，收到后续接。"),
        NamedToolDeclaration("peer.diff", "peer_diff", PeerDiff, role="developer", read_only=True,
                             description="用 task_read 返回的 collaboration.peer_candidates 中的候选编号查看同事的代码差异。"
                                         "翻页时沿用候选编号、路径和页大小，把 next_offset 和 next_cursor 分别传给 offset 和 cursor。"),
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
        NamedToolDeclaration("web.search", "web_search", WebSearchRequest, role="deployment_planner", read_only=True,
                             description="Search public technical docs and web pages via the Hub's configured SearXNG service."),
        NamedToolDeclaration("web.fetch", "web_fetch", WebFetchRequest, role="deployment_planner", read_only=True,
                             description="Fetch one public HTTP/HTTPS page and extract readable text."),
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
