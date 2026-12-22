"""部署分析只提出建议。原文件摘要和差异由 Hub 根据本次提交补充。"""

from typing import Annotated

from pydantic import AfterValidator, Field, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier
from packages.contracts.p1.project_descriptor import ServiceKey
from packages.contracts.p1.workspace_git import workspace_path


Path = Annotated[str, AfterValidator(workspace_path)]
Description = Annotated[str, Field(max_length=1024, pattern=r"\S")]
LineNumber = Annotated[int, Field(strict=True, ge=1)]


class DeploymentReadSource(Contract):
    """按仓库相对路径读取本次应用的部署材料。行号从 1 开始。"""

    path: Path
    start_line: LineNumber = 1
    max_lines: int = Field(default=120, strict=True, ge=1, le=160)


class DeploymentCheckSpec(Contract):
    """检查源 Compose 或 cloudhelm.project.json 的完整草稿。"""

    path: Path
    content: str = Field(max_length=65536, pattern=r"\S", repr=False)


class DeploymentReadTarget(Contract):
    """读取本轮指定环境最近一次上报的时间、平台、资源额度、能力和服务状态。"""

    binding_id: Identifier


class DeploymentReadResult(Contract):
    """读取本轮指定的构建、验收、部署计划或部署操作，可按服务和检查编号筛选。"""

    result_id: Identifier
    service: ServiceKey | None = None
    check_id: Identifier | None = None


class DeploymentEvidence(Contract):
    """引用本轮读过的文件片段，包含首尾两行。"""

    path: Path
    start_line: LineNumber
    end_line: LineNumber

    @model_validator(mode="after")
    def check_range(self):
        if self.end_line < self.start_line:
            raise ValueError("deployment_evidence_range_invalid")
        return self


class DeploymentFinding(Contract):
    description: Description
    evidence: tuple[DeploymentEvidence, ...] = Field(min_length=1, max_length=8)


class DeploymentChange(Contract):
    path: Path
    reason: Description
    content: str = Field(max_length=65536, pattern=r"\S", repr=False)


class VerifiedDeploymentChange(DeploymentChange):
    base_digest: Digest | None
    diff: str = Field(repr=False)


class DeploymentRequiredInput(Contract):
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_.-]{0,127}$")
    purpose: Description
    provider: Description
    sensitive: bool = Field(strict=True)
    impact: Description


class DeploymentOption(Contract):
    choice: Description
    impact: Description


class DeploymentQuestion(Contract):
    question: Description
    options: tuple[DeploymentOption, ...] = Field(max_length=8)


class DeploymentHandoff(Contract):
    """本次分析的发现、缺失输入和开发建议。没有内容的列表填空数组。"""

    summary: str = Field(max_length=2048, pattern=r"\S")
    findings: tuple[DeploymentFinding, ...] = Field(max_length=32)
    proposed_changes: tuple[DeploymentChange, ...] = Field(max_length=16)
    required_inputs: tuple[DeploymentRequiredInput, ...] = Field(max_length=32)
    questions: tuple[DeploymentQuestion, ...] = Field(max_length=16)
    unsupported: tuple[DeploymentFinding, ...] = Field(max_length=32)
    checks_to_repeat: tuple[Description, ...] = Field(max_length=32)


class VerifiedDeploymentHandoff(DeploymentHandoff):
    """缺失文件以分析时的原提交为准，建议内容尚未写入。"""

    missing_files: tuple[Path, ...]
    observed_refs: tuple[Identifier, ...] = ()
    proposed_changes: tuple[VerifiedDeploymentChange, ...] = Field(max_length=16)
