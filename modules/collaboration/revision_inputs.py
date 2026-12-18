"""登记用户确认的便签需求和独立验收规则。任务何时切换版本由调用方决定。"""

from dataclasses import dataclass
import json
from pathlib import Path

import rfc8785

from modules.collaboration.command_support import TaskCommandContext
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.records import register_fact_source, validate_declaration_references
from modules.collaboration.reference_inputs import RegisteredReferenceTaskInputs, _archive, _identity, _ref
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.projects.reference_assets import _digest, _read_public_file, load_reference_assets
from modules.workspaces.reference_seed import _seed_root
from packages.contracts.p0.engineering_contracts import EngineeringRef, InputSet, input_set_digest
from packages.contracts.p1.task_facts import (
    AcceptanceMetadata, InputSetMetadata, MethodMetadata, RequirementMetadata, TaskFactSource,
)
from packages.contracts.p1.task_requests import TaskDeclaration

_REPOSITORY = Path(__file__).resolve().parents[2]
_CASES = "docs/acceptance/p3/search-cases.json"
_HTTP = "docs/acceptance/p3/verify_search.py"
_PAGE = "docs/acceptance/p3/verify_page.py"
_KEYWORD = "docs/acceptance/p3/verify_keyword.py"
_SEARCH_CHECKS = {
    profile: (f"P3-search.{profile}.http", f"P3-search.{profile}.page")
    for profile in ("title", "body", "keyword")
}


@dataclass(frozen=True, slots=True)
class SearchAssets:
    profile: str
    parameter: str
    requirement: str
    method: MethodMetadata
    bundle_digest: str
    file_digests: tuple[tuple[str, str], ...]
    reference_check_ids: tuple[str, ...]

    @property
    def required_check_ids(self) -> tuple[str, ...]:
        return self.reference_check_ids + _SEARCH_CHECKS[self.profile]

    def acceptance(self, method_ref: EngineeringRef) -> AcceptanceMetadata:
        return AcceptanceMetadata(required_check_ids=self.required_check_ids, method_ref=method_ref)


def load_search_assets(profile: str, repository=_REPOSITORY) -> SearchAssets:
    """在事务外读取 Hub 仓库的检查脚本和样例，只登记本轮所用的文件。"""
    if profile not in _SEARCH_CHECKS:
        raise TaskBoundaryError("search_profile_invalid", status_code=422)
    keyword = profile == "keyword"
    parameter = "keyword" if keyword else "q"
    sample = "title" if keyword else profile
    try:
        base = load_reference_assets(repository)
        with _seed_root(repository) as root:
            files = {path: _read_public_file(root, path) for path in (_CASES, _HTTP, _KEYWORD if keyword else _PAGE)}
        rule = json.loads(files[_CASES].decode("utf-8"))["rounds"][sample]["requirement"]
    except (ValueError, KeyError, TypeError):
        raise TaskBoundaryError("search_assets_unavailable") from None
    if not isinstance(rule, str) or not rule.strip() or len(base.required_check_ids) != 50:
        raise TaskBoundaryError("search_assets_unavailable")
    if keyword:
        rule = rule.removeprefix("第一轮") + "查询参数改为 keyword。"
    digests = base.file_digests + tuple((path, _digest(data)) for path, data in files.items())
    bundle = _digest(rfc8785.dumps({"profile": profile, "files": dict(digests)}))
    entry = (f"用 {_KEYWORD} 核对有命中和无命中的请求、响应及页面，复用 {_HTTP} 的便签读写。"
             if keyword else f"分别运行 {_HTTP} 和 {_PAGE}，均传入 --round {profile}。")
    method = MethodMetadata(description=(
        f"保留 docs/acceptance/reference/r1/verify_http.py 的 50 项检查。"
        f"搜索样例见 {_CASES} 的 {sample} 轮。{rule}{entry}文件和轮次摘要 {bundle}。"
    ))
    return SearchAssets(profile, parameter, rule, method, bundle, digests, base.required_check_ids)


def register_revision_inputs(
    context: TaskCommandContext, *, goal: str, assets: SearchAssets,
) -> RegisteredReferenceTaskInputs:
    """在调用方的事务内保存新引用，不写任务声明、输入绑定或验收结论。"""
    uow, actor, task = context.uow, context.actor, context.task
    project_id = task["project_id"]
    resource = AuthoritativeResource(project_id, "project", project_id)
    management = authorize_current(uow, actor, resource, "project.manage")
    archive = authorize_current(uow, actor, resource, "fact.archive")
    previous = read_declaration(uow.connection, task)
    records = validate_declaration_references(uow.connection, project_id, previous)
    previous_checks = set(records["acceptance_assets_ref"].metadata.required_check_ids)
    base = set(assets.reference_check_ids)
    if previous_checks != base and not any(previous_checks == base.union(pair) for pair in _SEARCH_CHECKS.values()):
        raise TaskBoundaryError("search_checks_mismatch")

    revision = _identity(task["task_id"], context.envelope.command_id, assets.bundle_digest)
    name = f"p3-search-{assets.profile}"
    method_ref = _ref("method", name + "-method", revision, "integration", assets.method)
    requirement = RequirementMetadata(statement=goal)
    requirement_ref = _ref("requirement", name + "-requirement", revision, "projects", requirement)
    acceptance = assets.acceptance(method_ref)
    acceptance_ref = _ref("acceptance_assets", name + "-acceptance", revision, "integration", acceptance)
    declaration = TaskDeclaration(
        title=previous.title, goal=goal, budget=previous.budget, requirement_ref=requirement_ref,
        acceptance_assets_ref=acceptance_ref, source_ref=previous.source_ref,
        resource_scope_ref=previous.resource_scope_ref, human_test_policy_ref=previous.human_test_policy_ref,
    )
    refs = (requirement_ref, acceptance_ref, previous.source_ref, previous.resource_scope_ref,
            previous.human_test_policy_ref, method_ref)
    digest = input_set_digest(refs)
    inputs = InputSet(input_set_id="p3-search-input-" + digest[7:], references=refs, set_digest=digest)
    metadata = InputSetMetadata(input_set=inputs)
    input_ref = _ref("input_set", inputs.input_set_id, revision, "collaboration", metadata)

    sources = {}
    for domain in ("projects", "integration", "collaboration"):
        source = TaskFactSource(
            project_id=project_id, source_id=f"p3-search-{domain}-{revision}", producer_domain=domain,
            authority=domain, principal=actor.principal, purpose="product", method_ref=method_ref,
        )
        sources[domain] = register_fact_source(uow.connection, source, authorization=management.envelope)
    for ref, data, record_id in (
        (method_ref, assets.method, assets.bundle_digest), (requirement_ref, requirement, requirement_ref.digest),
        (acceptance_ref, acceptance, acceptance_ref.digest), (input_ref, metadata, digest),
    ):
        _archive(uow, project_id, sources[ref.authority], ref, data, record_id, archive)
    scope = records["resource_scope_ref"].metadata.resource_scope_ids[0]
    return RegisteredReferenceTaskInputs(declaration, input_ref, scope)
