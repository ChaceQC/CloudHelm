"""文档、代码事实一致性与阶段化命名守卫测试。

从代码与锁定配置动态提取权威事实（零魔法数字），校验：
1. 软件版本、工作流版本、DBOS SDK/队列/定时任务、三份 OpenAPI 统计、Alembic 迁移头及表/索引数、
   核心协议版本与现行文档一致，且设计书与决策文档遵守单一来源边界；
2. 全部现行 Markdown 文档的相对路径链接与标题锚点无断链；
3. 全仓代码、脚本、测试及现行手册无残留或新增的阶段化标记；
4. 已清理的阶段草稿目录不会回流。
"""

from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass
import importlib
import json
from pathlib import Path
import re
import tomllib
from typing import Any
from urllib.parse import unquote

from database.models import load_business_metadata
from database.readiness import load_migration_chain
from database.tables import BASELINE_REVISION, BUSINESS_REVISION
from modules.workflow.preflight import MAINTENANCE_SCHEDULES
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SDK_VERSION
from packages.contracts.agent.model_configs import MODEL_CONFIG_SCHEMA_REVISION
from packages.contracts.agent.sessions import AGENT_SESSION_STREAM_SCHEMA_REVISION
from packages.contracts.agent.turns import (
    DEPLOYMENT_TOOL_PROTOCOL_REVISION,
    NAMED_FULL_TOOL_PROTOCOL_REVISION,
    NAMED_SUBAGENT_READONLY_TOOL_PROTOCOL_REVISION,
    NAMED_SUBAGENT_WRITE_TOOL_PROTOCOL_REVISION,
    OPERATOR_TOOL_PROTOCOL_REVISION,
)
from packages.contracts.common.primitives import PROTOCOL_REVISION as DECISIONS_PROTOCOL_REVISION
from packages.contracts.deployments.records import ReleaseManifest
from packages.contracts.execution import protocol as execution_protocol
from packages.contracts.integration.verification import VERIFICATION_SCHEMA
from packages.contracts.nodes import runner_channel
from packages.contracts.projects.descriptor import DESCRIPTOR_SCHEMA_REVISION
from packages.contracts.queries.inbox import INBOX_SCHEMA
from packages.contracts.queries.overview import OVERVIEW_SCHEMA
from packages.contracts.queries.sync import SYNC_SCHEMA
from packages.contracts.releases.build_requests import BUILD_DEFINITION_SCHEMA
from packages.contracts.releases.compose import COMPOSE_CONTRACT, PARSER_REVISION

METHOD = "docs-consistency-r1"
REPO_ROOT = Path(__file__).resolve().parents[2]

EXCLUDED_DOCS = frozenset({
    "PROJECT_PROGRESS.md",
    "docs/implementation/real-world-readiness-plan.md",
})

CODE_SCAN_ROOTS = (
    "database",
    "modules",
    "services",
    "packages",
    "scripts",
    "tests",
    "apps/desktop/src",
    "apps/desktop/src-tauri/src",
)
SKIP_DIR_NAMES = frozenset({"__pycache__", "node_modules", ".venv", "dist", "target", ".git"})

# 允许在守卫或防回归负向测试中出现禁用模式构造的文件白名单（精确路径 -> 原因）。
STAGE_MARKER_ALLOWLIST: dict[str, str] = {
    "tests/contracts/node_scripts.py": "验证节点脚本拒绝旧环境变量与历史字面量的防回归负向测试",
    "tests/contracts/stack_runtime.py": "验证运行栈脚本与反代模板不含历史硬编码标记的防回归负向测试",
    "tests/contracts/architecture_boundaries.py": "架构边界守卫自身的阶段化代号拦截规则定义",
    "tests/contracts/database_migrations.py": "数据库迁移命名守卫自身的负向自检样例",
    "tests/contracts/docs_consistency.py": "本守卫脚本自身的规则与拦截词表定义",
}

FORBIDDEN_LEGACY_DIRS = (
    "docs/implementation/backend-refactor",
    "docs/acceptance/backend-refactor",
)

# 阶段化标记正则：严格按词边界匹配，避免误伤 task_stage、r1/r2/r3、sha256、ipv4、p12、utf8、pg16/18、oauth2、http2、ed25519。
_STAGE_IDENT_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:p[0124]|phase_?[0-9]+|stage_?[0-9]+|cut_?[0-9]+|qry_?[0-9]+|auto_?[0-9]+|chp4|v2_compat)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)
_STAGE_ENV_LITERAL_RE = re.compile(
    r"(?:P4_SFTP_[A-Za-z0-9_]*|P4_NODE_[A-Za-z0-9_]*|(?<![A-Za-z0-9_])chp4(?![A-Za-z0-9_])|v2_compat)",
    re.IGNORECASE,
)
_TS_RS_DECL_RE = re.compile(
    r"\b(?:function|const|let|var|type|interface|class|fn|struct|enum|mod)\s+([A-Za-z_][A-Za-z0-9_]*)"
)

_MANUAL_FORBIDDEN_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_])(?:chp4|P4_SFTP_[A-Za-z0-9_]*|P4_NODE_[A-Za-z0-9_]*|v2_compat|"
    r"phase4_pipeline|phase5_environment|phase6_operations|phase7_queries_and_auto06|"
    r"_group1_qry01|_group2_qry03|_group3_auto06_waking|_group4_auto06_e2e|"
    r"cut01_stack_collaboration|cut02_dev_ab|cut02_release_cap_cd|cut02_deploy_ef|"
    r"cut02_ops_gh|cut02_scale_i|cut02_config_j_docker|"
    r"CUT-0[12]|QRY-0[1-3]|AUTO-0[1-6]|REL-0[1-5]|ENV-0[1-5]|OPS-0[1-4]|"
    r"phase_?[0-9]+|stage_?[0-9]+)(?![A-Za-z0-9_])|tests\.integration\.cutover)",
    re.IGNORECASE,
)

_HUB_API_REV_RE = re.compile(r"\bhub-api-r(\d+)\b")
_QUEUE_COUNT_RE = re.compile(
    r"(?:DBOS\s+`?(?P<n1>[二三四五六七八九十\d]+)`?\s*(?:条|个)?队列"
    r"|`?(?P<n2>[二三四五六七八九十\d]+)`?\s*(?:条|个)?\s*(?:DBOS\s*)?队列)"
)
_TABLE_COUNT_RE = re.compile(
    r"(?:\b(?P<t1>\d+)\s*张\s*(?:业务)?表"
    r"|\b(?P<t2>\d+)\s*表空库"
    r"|业务表[^\n]{0,20}?\b(?P<t3>\d+)\s*张)"
)
_INDEX_COUNT_RE = re.compile(r"\b(\d+)\s*个?\s*索引\b")
_OPENAPI_PATH_COUNT_RE = re.compile(r"\b(\d+)\s*条路径\b")
_ALEMBIC_HEAD_CLAIM_RE = re.compile(
    r"(?:迁移头|最新版本为?|Alembic\s*头|→\s*当前|→)[^\n]{0,24}?`?(000\d_[a-z][a-z0-9_]*)`?"
)
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\n]+)\)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")

_CN_NUMS = {
    "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
    "十一": 11, "十二": 12,
}


@dataclass(frozen=True, slots=True)
class Violation:
    category: str
    file: str
    line: int
    detail: str


@dataclass(frozen=True, slots=True)
class OpenApiStats:
    name: str
    version: str
    schema_revision: str | None
    paths: int
    operations: int
    schemas: int


@dataclass(frozen=True, slots=True)
class AuthoritativeFacts:
    software_version: str
    application_name: str
    application_version: str
    dbos_sdk_version: str
    worker_queues: tuple[str, ...]
    maintenance_schedules: tuple[str, ...]
    hub_api_schema_revision: str
    openapi: dict[str, OpenApiStats]
    alembic_baseline: str
    alembic_head: str
    alembic_chain: tuple[str, ...]
    business_tables_count: int
    business_indexes_count: int
    protocols: dict[str, frozenset[str]]


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _parse_int_token(token: str) -> int | None:
    if token.isdigit():
        return int(token)
    return _CN_NUMS.get(token)


def _strip_inline_code(line: str) -> str:
    return re.sub(r"`[^`]*`", "", line)


def _iter_markdown_non_code_lines(text: str):
    in_fence = False
    fence_char = ""
    fence_len = 0
    for lineno, line in enumerate(text.splitlines(), start=1):
        match = _FENCE_RE.match(line)
        if match:
            marker = match.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            continue
        if not in_fence:
            yield lineno, line


def _github_slug(heading: str) -> str:
    cleaned = re.sub(r"`([^`]*)`", r"\1", heading)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = cleaned.strip().lower()
    out: list[str] = []
    for ch in cleaned:
        if ch.isalnum() or ch in {" ", "-", "_"} or "\u4e00" <= ch <= "\u9fff":
            out.append("-" if ch == " " else ch)
    return "".join(out)


def _extract_heading_slugs(path: Path, cache: dict[Path, set[str]]) -> set[str]:
    if path in cache:
        return cache[path]
    slugs: set[str] = set()
    counts: Counter[str] = Counter()
    text = path.read_text(encoding="utf-8")
    for _, line in _iter_markdown_non_code_lines(text):
        match = _HEADING_RE.match(line)
        if not match:
            continue
        base = _github_slug(match.group(2))
        if not base:
            continue
        seen = counts[base]
        counts[base] += 1
        slugs.add(base if seen == 0 else f"{base}-{seen}")
    cache[path] = slugs
    return slugs


def _collect_facts() -> tuple[AuthoritativeFacts, list[Violation]]:
    violations: list[Violation] = []

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    software_version = str(pyproject["project"]["version"])
    desktop_pkg = json.loads((REPO_ROOT / "apps/desktop/package.json").read_text(encoding="utf-8"))
    cargo_toml = tomllib.loads((REPO_ROOT / "apps/desktop/src-tauri/Cargo.toml").read_text(encoding="utf-8"))
    tauri_conf = json.loads((REPO_ROOT / "apps/desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))

    version_sources = (
        ("apps/desktop/package.json", str(desktop_pkg["version"])),
        ("apps/desktop/src-tauri/Cargo.toml", str(cargo_toml["package"]["version"])),
        ("apps/desktop/src-tauri/tauri.conf.json", str(tauri_conf["version"])),
    )
    for rel_file, ver in version_sources:
        if ver != software_version:
            violations.append(
                Violation(
                    "version_mismatch",
                    rel_file,
                    1,
                    f"软件版本与 pyproject.toml ({software_version}) 不一致：{ver}",
                )
            )

    uv_lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    dbos_locked = [pkg["version"] for pkg in uv_lock.get("package", ()) if pkg.get("name") == "dbos"]
    if dbos_locked != [DBOS_SDK_VERSION]:
        violations.append(
            Violation(
                "version_mismatch",
                "uv.lock",
                1,
                f"uv.lock 中 dbos 版本 {dbos_locked} 与 modules/workflow/version.py ({DBOS_SDK_VERSION}) 不一致",
            )
        )

    worker_runtime = importlib.import_module("services.hub-worker.runtime")
    hub_contracts = importlib.import_module("services.hub-api.contracts")
    worker_queues = tuple(worker_runtime.WORKER_QUEUES)
    maintenance_schedules = tuple(sorted(MAINTENANCE_SCHEDULES.keys()))
    hub_api_rev = str(hub_contracts.API_SCHEMA_REVISION)

    http_methods = {"get", "post", "put", "patch", "delete", "options", "head"}
    openapi_map: dict[str, OpenApiStats] = {}
    for name in ("hub", "remote", "runner"):
        snap_path = REPO_ROOT / "packages/contracts/openapi" / f"{name}.json"
        doc = json.loads(snap_path.read_text(encoding="utf-8"))
        paths = doc.get("paths", {})
        stats = OpenApiStats(
            name=name,
            version=str(doc["info"]["version"]),
            schema_revision=doc.get("x-cloudhelm-schema-revision"),
            paths=len(paths),
            operations=sum(len(http_methods.intersection(item)) for item in paths.values()),
            schemas=len(doc.get("components", {}).get("schemas", {})),
        )
        openapi_map[name] = stats
    if openapi_map["hub"].schema_revision != hub_api_rev:
        violations.append(
            Violation(
                "version_mismatch",
                "packages/contracts/openapi/hub.json",
                1,
                f"hub.json 协议版本 ({openapi_map['hub'].schema_revision}) 与 contracts.py ({hub_api_rev}) 不一致",
            )
        )

    chain = load_migration_chain()
    if chain[0] != BASELINE_REVISION or chain[-1] != BUSINESS_REVISION:
        violations.append(
            Violation(
                "version_mismatch",
                "database/tables.py",
                1,
                f"迁移链端点 ({chain[0]} -> {chain[-1]}) 与常量 ({BASELINE_REVISION} -> {BUSINESS_REVISION}) 不一致",
            )
        )
    metadata = load_business_metadata()
    business_tables_count = len(metadata.tables)
    business_indexes_count = sum(len(tbl.indexes) for tbl in metadata.tables.values())

    release_manifest_rev = str(ReleaseManifest.model_fields["schema_revision"].default)
    protocols: dict[str, frozenset[str]] = {
        "decisions": frozenset({DECISIONS_PROTOCOL_REVISION}),
        "sync": frozenset({SYNC_SCHEMA}),
        "overview": frozenset({OVERVIEW_SCHEMA}),
        "inbox": frozenset({INBOX_SCHEMA}),
        "agent-session-stream": frozenset({AGENT_SESSION_STREAM_SCHEMA_REVISION}),
        "named": frozenset({NAMED_FULL_TOOL_PROTOCOL_REVISION}),
        "named-subagent-write": frozenset({NAMED_SUBAGENT_WRITE_TOOL_PROTOCOL_REVISION}),
        "named-subagent-readonly": frozenset({NAMED_SUBAGENT_READONLY_TOOL_PROTOCOL_REVISION}),
        "deployment-tools": frozenset({DEPLOYMENT_TOOL_PROTOCOL_REVISION}),
        "operations-tools": frozenset({OPERATOR_TOOL_PROTOCOL_REVISION}),
        "cloudhelm.compose": frozenset({COMPOSE_CONTRACT}),
        "compose-parser": frozenset({PARSER_REVISION}),
        "build-definition": frozenset({BUILD_DEFINITION_SCHEMA}),
        "project-descriptor": frozenset({DESCRIPTOR_SCHEMA_REVISION}),
        "release-manifest": frozenset({release_manifest_rev}),
        "runner-channel": frozenset({runner_channel.PROTOCOL}),
        "resources": frozenset({execution_protocol.PROTOCOL, execution_protocol.LIFECYCLE_PROTOCOL}),
        "model-config": frozenset({MODEL_CONFIG_SCHEMA_REVISION}),
        "verification": frozenset({VERIFICATION_SCHEMA}),
    }

    facts = AuthoritativeFacts(
        software_version=software_version,
        application_name=APPLICATION_NAME,
        application_version=APPLICATION_VERSION,
        dbos_sdk_version=DBOS_SDK_VERSION,
        worker_queues=worker_queues,
        maintenance_schedules=maintenance_schedules,
        hub_api_schema_revision=hub_api_rev,
        openapi=openapi_map,
        alembic_baseline=BASELINE_REVISION,
        alembic_head=BUSINESS_REVISION,
        alembic_chain=chain,
        business_tables_count=business_tables_count,
        business_indexes_count=business_indexes_count,
        protocols=protocols,
    )
    return facts, violations


def _discover_active_docs() -> tuple[list[Path], set[str], set[str]]:
    docs: set[Path] = set()
    for fixed in (
        "README.md",
        "AGENTS.md",
        "PROJECT_PLAN.md",
        "云舵 CloudHelm 毕设设计书.md",
        "packages/contracts/README.md",
        "apps/desktop/README.md",
    ):
        path = REPO_ROOT / fixed
        if path.is_file():
            docs.add(path)
    for pattern in (
        "docs/design/*.md",
        "docs/decisions/*.md",
        "docs/development/*.md",
        "docs/acceptance/*.md",
        "services/*/README.md",
    ):
        for path in REPO_ROOT.glob(pattern):
            if path.is_file():
                docs.add(path)

    active = sorted(p for p in docs if _rel(p) not in EXCLUDED_DOCS)
    single_source_restricted = {
        _rel(p)
        for p in active
        if _rel(p) == "云舵 CloudHelm 毕设设计书.md"
        or _rel(p).startswith(("docs/design/", "docs/decisions/"))
    }
    manuals_and_readmes = {
        _rel(p)
        for p in active
        if _rel(p) in {
            "README.md",
            "docs/acceptance/support-matrix.md",
            "packages/contracts/README.md",
            "apps/desktop/README.md",
        }
        or _rel(p).startswith(("docs/development/", "services/"))
    }
    return active, single_source_restricted, manuals_and_readmes


def _check_authoritative_docs(facts: AuthoritativeFacts) -> list[Violation]:
    violations: list[Violation] = []
    hub_oa = facts.openapi["hub"]
    remote_oa = facts.openapi["remote"]
    runner_oa = facts.openapi["runner"]

    # 1. docs/acceptance/support-matrix.md
    matrix_path = REPO_ROOT / "docs/acceptance/support-matrix.md"
    if not matrix_path.is_file():
        violations.append(Violation("doc_fact_mismatch", "docs/acceptance/support-matrix.md", 1, "缺少支持矩阵权威文档"))
    else:
        matrix_text = matrix_path.read_text(encoding="utf-8")
        required_matrix_tokens = (
            (facts.software_version, "软件版本"),
            (f"{facts.application_name}/{facts.application_version}", "工作流应用版本"),
            (facts.dbos_sdk_version, "DBOS SDK 版本"),
            (facts.alembic_head, "Alembic 迁移头"),
            (f"{facts.business_tables_count} 张业务表", "业务表数量"),
            (f"{facts.business_indexes_count} 个索引", "业务索引数量"),
            (facts.hub_api_schema_revision, "Hub API 协议版本"),
        )
        for token, label in required_matrix_tokens:
            if token not in matrix_text:
                violations.append(
                    Violation(
                        "doc_fact_mismatch",
                        "docs/acceptance/support-matrix.md",
                        1,
                        f"权威支持矩阵缺少或未对齐 {label}：{token}",
                    )
                )
        q_cnt = len(facts.worker_queues)
        s_cnt = len(facts.maintenance_schedules)
        if not re.search(rf"`?{q_cnt}`?\s*(?:条|个)?\s*(?:DBOS\s*)?队列", matrix_text):
            violations.append(
                Violation(
                    "doc_fact_mismatch",
                    "docs/acceptance/support-matrix.md",
                    1,
                    f"权威支持矩阵缺少或未对齐 DBOS 队列数：{q_cnt}",
                )
            )
        if not re.search(rf"`?{s_cnt}`?\s*(?:项|个)?\s*(?:DBOS\s*)?定时(?:调度|任务)", matrix_text):
            violations.append(
                Violation(
                    "doc_fact_mismatch",
                    "docs/acceptance/support-matrix.md",
                    1,
                    f"权威支持矩阵缺少或未对齐 DBOS 定时调度数：{s_cnt}",
                )
            )
        openapi_row_checks = (
            ("Hub 公开 OpenAPI", hub_oa),
            ("Remote Agent 公开 OpenAPI", remote_oa),
            ("Dev Runner 公开 OpenAPI", runner_oa),
        )
        for row_prefix, stats in openapi_row_checks:
            row = next((ln for ln in matrix_text.splitlines() if row_prefix in ln), None)
            if row is None:
                violations.append(
                    Violation("doc_fact_mismatch", "docs/acceptance/support-matrix.md", 1, f"缺少 {row_prefix} 基线行")
                )
                continue
            expected_bits = (
                stats.version,
                f"{stats.paths} 条路径",
                f"{stats.operations} 个操作",
                f"{stats.schemas} 个模型",
            )
            missing = [bit for bit in expected_bits if bit not in row]
            if missing:
                violations.append(
                    Violation(
                        "doc_fact_mismatch",
                        "docs/acceptance/support-matrix.md",
                        1,
                        f"{row_prefix} 行与 OpenAPI 事实不一致，缺少：{', '.join(missing)}",
                    )
                )

    # 2. docs/development/hub.md（数据库迁移、DBOS 队列与定时调度清单权威出处；组件版本基线引用支持矩阵）
    hub_doc_path = REPO_ROOT / "docs/development/hub.md"
    if not hub_doc_path.is_file():
        violations.append(Violation("doc_fact_mismatch", "docs/development/hub.md", 1, "缺少 Hub 开发手册权威文档"))
    else:
        hub_text = hub_doc_path.read_text(encoding="utf-8")
        required_hub_tokens = (
            ("support-matrix.md", "支持矩阵基线链接"),
            (facts.hub_api_schema_revision, "Hub API 协议版本"),
            (facts.alembic_head, "Alembic 迁移头"),
            (f"{facts.business_tables_count} 张业务表", "业务表数量"),
            (f"{facts.business_indexes_count} 个索引", "业务索引数量"),
            (f"{len(facts.worker_queues)} 个 DBOS 队列", "DBOS 队列数量"),
            (f"{len(facts.maintenance_schedules)} 项 DBOS 定时调度", "DBOS 定时调度数量"),
        )
        for token, label in required_hub_tokens:
            if token not in hub_text:
                violations.append(
                    Violation(
                        "doc_fact_mismatch",
                        "docs/development/hub.md",
                        1,
                        f"Hub 开发手册缺少或未对齐 {label}：{token}",
                    )
                )
        for queue_name in facts.worker_queues:
            if f"`{queue_name}`" not in hub_text:
                violations.append(
                    Violation("doc_fact_mismatch", "docs/development/hub.md", 1, f"Hub 手册队列清单缺少队列：`{queue_name}`")
                )
        for sched_name in facts.maintenance_schedules:
            if f"`{sched_name}`" not in hub_text:
                violations.append(
                    Violation(
                        "doc_fact_mismatch",
                        "docs/development/hub.md",
                        1,
                        f"Hub 手册定时调度清单缺少调度：`{sched_name}`",
                    )
                )

    return violations


def _check_doc_facts_and_single_source(
    facts: AuthoritativeFacts,
    active_docs: list[Path],
    single_source_restricted: set[str],
) -> list[Violation]:
    violations = _check_authoritative_docs(facts)
    family_patterns = {
        family: re.compile(rf"(?<![A-Za-z0-9_.-])({re.escape(family)}-r\d+)(?![A-Za-z0-9_.-])")
        for family in facts.protocols
    }
    deprecated_protocol_patterns = (
        (
            re.compile(r"(?<![A-Za-z0-9_.-])(agent-stream-r\d+)(?![A-Za-z0-9_.-])"),
            AGENT_SESSION_STREAM_SCHEMA_REVISION,
        ),
        (
            re.compile(r"(?<![A-Za-z0-9_.-])(named-coordinator-r\d+)(?![A-Za-z0-9_.-])"),
            NAMED_FULL_TOOL_PROTOCOL_REVISION,
        ),
    )
    historic_mid_revs = set(facts.alembic_chain[1:-1])

    for path in active_docs:
        rel_str = _rel(path)
        text = path.read_text(encoding="utf-8")
        is_restricted = rel_str in single_source_restricted

        for lineno, line in _iter_markdown_non_code_lines(text):
            # a. 任意现行文档中的 hub-api-rN 必须等于当前协议版本；设计书/决策文档禁止硬编码
            for m in _HUB_API_REV_RE.finditer(line):
                found = m.group(0)
                if is_restricted:
                    violations.append(
                        Violation(
                            "single_source_violation",
                            rel_str,
                            lineno,
                            f"设计/决策文档不得硬编码易漂移协议版本 {found}，请链接引用支持矩阵与 Hub 手册",
                        )
                    )
                elif found != facts.hub_api_schema_revision:
                    violations.append(
                        Violation(
                            "stale_hub_api_revision",
                            rel_str,
                            lineno,
                            f"Hub API 协议版本过时：{found}，当前代码为 {facts.hub_api_schema_revision}",
                        )
                    )

            # b. 任意现行文档中的 DBOS 队列总数必须等于当前代码队列数
            for m in _QUEUE_COUNT_RE.finditer(line):
                raw_num = m.group("n1") or m.group("n2")
                count = _parse_int_token(raw_num)
                if count is not None and count >= 2 and count != len(facts.worker_queues):
                    violations.append(
                        Violation(
                            "stale_dbos_queue_count",
                            rel_str,
                            lineno,
                            f"DBOS 队列数量过时：{m.group(0)}（解析为 {count}），当前代码为 {len(facts.worker_queues)}",
                        )
                    )

            # c1. 业务表数检查 + 单一来源检查
            for m in _TABLE_COUNT_RE.finditer(line):
                count = int(m.group("t1") or m.group("t2") or m.group("t3"))
                if is_restricted:
                    violations.append(
                        Violation(
                            "single_source_violation",
                            rel_str,
                            lineno,
                            f"设计/决策文档不得硬编码具体业务表数量（{m.group(0)}），请链接引用权威出处",
                        )
                    )
                elif count != facts.business_tables_count:
                    violations.append(
                        Violation(
                            "stale_table_count",
                            rel_str,
                            lineno,
                            f"业务表数量过时：{m.group(0)}，当前代码为 {facts.business_tables_count}",
                        )
                    )

            # c2. 业务索引数检查 + 单一来源检查
            for m in _INDEX_COUNT_RE.finditer(line):
                count = int(m.group(1))
                if count < 10:
                    continue
                if is_restricted:
                    violations.append(
                        Violation(
                            "single_source_violation",
                            rel_str,
                            lineno,
                            f"设计/决策文档不得硬编码具体索引数量（{m.group(0)}），请链接引用权威出处",
                        )
                    )
                elif count != facts.business_indexes_count:
                    violations.append(
                        Violation(
                            "stale_index_count",
                            rel_str,
                            lineno,
                            f"业务索引数量过时：{m.group(0)}，当前代码为 {facts.business_indexes_count}",
                        )
                    )

            # d. 设计/决策文档不得硬编码 OpenAPI 路径数量
            if is_restricted:
                for m in _OPENAPI_PATH_COUNT_RE.finditer(line):
                    violations.append(
                        Violation(
                            "single_source_violation",
                            rel_str,
                            lineno,
                            f"设计/决策文档不得硬编码 OpenAPI 路径数（{m.group(0)}），请链接引用支持矩阵",
                        )
                    )

            # c3. Alembic 迁移头声明一致性
            for m in _ALEMBIC_HEAD_CLAIM_RE.finditer(line):
                rev = m.group(1)
                if rev in facts.alembic_chain and rev != facts.alembic_head:
                    violations.append(
                        Violation(
                            "stale_alembic_head",
                            rel_str,
                            lineno,
                            f"Alembic 迁移头声明过时：{rev}，当前头为 {facts.alembic_head}",
                        )
                    )
            for mid_rev in historic_mid_revs:
                if mid_rev in line and "基础上" not in line and "迁移至" not in line and "升至" not in line:
                    violations.append(
                        Violation(
                            "stale_alembic_head",
                            rel_str,
                            lineno,
                            f"文档仍引用历史迁移版本 {mid_rev}，当前最新迁移头为 {facts.alembic_head}",
                        )
                    )

            # c4. 核心协议版本一致性与已下线协议检查
            for family, pat in family_patterns.items():
                allowed = facts.protocols[family]
                for m in pat.finditer(line):
                    token = m.group(1)
                    if token not in allowed:
                        violations.append(
                            Violation(
                                "stale_protocol_revision",
                                rel_str,
                                lineno,
                                f"协议版本过时：{token}，当前生效版本为 {sorted(allowed)}",
                            )
                        )
            for pat, replacement in deprecated_protocol_patterns:
                for m in pat.finditer(line):
                    token = m.group(1)
                    violations.append(
                        Violation(
                            "stale_protocol_revision",
                            rel_str,
                            lineno,
                            f"协议已下线：{token}，请改用 {replacement}",
                        )
                    )

    return violations


def _check_markdown_links(active_docs: list[Path]) -> list[Violation]:
    violations: list[Violation] = []
    heading_cache: dict[Path, set[str]] = {}
    root_resolved = REPO_ROOT.resolve()

    for path in active_docs:
        rel_str = _rel(path)
        text = path.read_text(encoding="utf-8")
        for lineno, line in _iter_markdown_non_code_lines(text):
            cleaned_line = _strip_inline_code(line)
            for match in _MD_LINK_RE.finditer(cleaned_line):
                raw_target = match.group(1).strip()
                if raw_target.startswith("<") and ">" in raw_target:
                    raw_target = raw_target[1 : raw_target.index(">")].strip()
                else:
                    # 剥离可选 Markdown 链接标题（如 path "title"）
                    raw_target = re.split(r'\s+["\']', raw_target, maxsplit=1)[0].strip()
                if not raw_target or raw_target.startswith(("#", "http://", "https://", "mailto:", "tel:")):
                    continue
                if "://" in raw_target:
                    continue

                path_part, _, anchor = raw_target.partition("#")
                decoded_path = unquote(path_part)
                if not decoded_path:
                    continue
                target = (path.parent / decoded_path).resolve()
                try:
                    target.relative_to(root_resolved)
                except ValueError:
                    violations.append(
                        Violation("broken_link", rel_str, lineno, f"相对链接越出仓库根目录：{raw_target}")
                    )
                    continue

                if not target.exists():
                    violations.append(
                        Violation("broken_link", rel_str, lineno, f"相对路径目标不存在：{raw_target}")
                    )
                    continue

                # 若链接带标题锚点且指向 Markdown 文件（排除 #L12 / #L12-L34 行号锚点），同时校验锚点存在
                if anchor and target.is_file() and target.suffix.lower() == ".md":
                    decoded_anchor = unquote(anchor)
                    if not re.fullmatch(r"L\d+(?:-L\d+)?", decoded_anchor):
                        slugs = _extract_heading_slugs(target, heading_cache)
                        if decoded_anchor.lower() not in slugs:
                            violations.append(
                                Violation(
                                    "broken_anchor",
                                    rel_str,
                                    lineno,
                                    f"目标文档 {_rel(target)} 中未找到标题锚点 #{decoded_anchor}",
                                )
                            )

    return violations


def _extract_joined_string(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _extract_joined_string(node.left)
        right = _extract_joined_string(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _check_python_stage_markers(path: Path, rel_str: str) -> list[Violation]:
    violations: list[Violation] = []
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=rel_str)

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _STAGE_IDENT_RE.search(node.name):
                violations.append(
                    Violation("code_stage_marker", rel_str, node.lineno, f"函数名包含阶段化代号：{node.name}")
                )
        elif isinstance(node, ast.ClassDef):
            if _STAGE_IDENT_RE.search(node.name):
                violations.append(
                    Violation("code_stage_marker", rel_str, node.lineno, f"类名包含阶段化代号：{node.name}")
                )
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            if _STAGE_IDENT_RE.search(node.id):
                violations.append(
                    Violation("code_stage_marker", rel_str, node.lineno, f"变量名包含阶段化代号：{node.id}")
                )
        elif isinstance(node, ast.arg):
            if _STAGE_IDENT_RE.search(node.arg):
                violations.append(
                    Violation("code_stage_marker", rel_str, node.lineno, f"参数名包含阶段化代号：{node.arg}")
                )
        elif isinstance(node, ast.alias):
            bound = node.asname or node.name
            if _STAGE_IDENT_RE.search(bound):
                violations.append(
                    Violation("code_stage_marker", rel_str, node.lineno, f"导入标识包含阶段化代号：{bound}")
                )
        elif isinstance(node, (ast.Constant, ast.BinOp)):
            joined = _extract_joined_string(node)
            if joined and _STAGE_ENV_LITERAL_RE.search(joined):
                violations.append(
                    Violation(
                        "code_stage_marker",
                        rel_str,
                        getattr(node, "lineno", 1),
                        f"字符串字面量包含禁用阶段化标记：{joined[:80]}",
                    )
                )

    return violations


def _check_stage_markers(manuals_and_readmes: set[str]) -> tuple[list[Violation], list[Violation]]:
    code_violations: list[Violation] = []
    manual_violations: list[Violation] = []

    for root_name in CODE_SCAN_ROOTS:
        root_dir = REPO_ROOT / root_name
        if not root_dir.exists():
            continue
        for path in sorted(root_dir.rglob("*")):
            if SKIP_DIR_NAMES.intersection(path.parts):
                continue
            rel_str = _rel(path)
            if path.is_dir():
                if _STAGE_IDENT_RE.search(path.name):
                    code_violations.append(
                        Violation("code_stage_marker", rel_str, 1, f"目录名包含阶段化代号：{path.name}")
                    )
                continue

            stem = path.stem
            if stem != "__init__" and _STAGE_IDENT_RE.search(stem):
                code_violations.append(
                    Violation("code_stage_marker", rel_str, 1, f"文件名包含阶段化代号：{path.name}")
                )

            if rel_str in STAGE_MARKER_ALLOWLIST:
                continue

            if path.suffix == ".py":
                code_violations.extend(_check_python_stage_markers(path, rel_str))
            elif path.suffix in {".ts", ".tsx", ".js", ".mjs", ".rs", ".sh"}:
                text = path.read_text(encoding="utf-8")
                for lineno, line in enumerate(text.splitlines(), start=1):
                    if _STAGE_ENV_LITERAL_RE.search(line):
                        code_violations.append(
                            Violation("code_stage_marker", rel_str, lineno, f"源码包含禁用阶段化标记：{line.strip()[:100]}")
                        )
                    for m in _TS_RS_DECL_RE.finditer(line):
                        ident = m.group(1)
                        if _STAGE_IDENT_RE.search(ident):
                            code_violations.append(
                                Violation("code_stage_marker", rel_str, lineno, f"标识符包含阶段化代号：{ident}")
                            )

    for rel_str in sorted(manuals_and_readmes):
        path = REPO_ROOT / rel_str
        text = path.read_text(encoding="utf-8")
        for lineno, line in _iter_markdown_non_code_lines(text):
            match = _MANUAL_FORBIDDEN_RE.search(line)
            if match:
                manual_violations.append(
                    Violation(
                        "manual_stage_marker",
                        rel_str,
                        lineno,
                        f"现行手册/README 残留阶段化代号或旧测试名：{match.group(0)}",
                    )
                )

    return code_violations, manual_violations


def _check_forbidden_legacy_dirs() -> list[Violation]:
    violations: list[Violation] = []
    for rel_dir in FORBIDDEN_LEGACY_DIRS:
        if (REPO_ROOT / rel_dir).exists():
            violations.append(
                Violation("legacy_dir_present", rel_dir, 1, f"已清理的阶段草稿目录不得回流：{rel_dir}")
            )
    return violations


def run_check() -> dict[str, Any]:
    facts, fact_violations = _collect_facts()
    active_docs, single_source_restricted, manuals_and_readmes = _discover_active_docs()
    doc_fact_violations = _check_doc_facts_and_single_source(facts, active_docs, single_source_restricted)
    link_violations = _check_markdown_links(active_docs)
    code_stage_violations, manual_stage_violations = _check_stage_markers(manuals_and_readmes)
    legacy_dir_violations = _check_forbidden_legacy_dirs()

    all_violations = [
        *fact_violations,
        *doc_fact_violations,
        *link_violations,
        *code_stage_violations,
        *manual_stage_violations,
        *legacy_dir_violations,
    ]
    by_category = Counter(v.category for v in all_violations)

    return {
        "status": "passed" if not all_violations else "failed",
        "method": METHOD,
        "facts": {
            "software_version": facts.software_version,
            "workflow_application": f"{facts.application_name}/{facts.application_version}",
            "dbos_sdk_version": facts.dbos_sdk_version,
            "worker_queue_count": len(facts.worker_queues),
            "maintenance_schedule_count": len(facts.maintenance_schedules),
            "hub_api_schema_revision": facts.hub_api_schema_revision,
            "openapi": {
                name: {
                    "version": stats.version,
                    "paths": stats.paths,
                    "operations": stats.operations,
                    "schemas": stats.schemas,
                }
                for name, stats in facts.openapi.items()
            },
            "alembic_head": facts.alembic_head,
            "business_tables_count": facts.business_tables_count,
            "business_indexes_count": facts.business_indexes_count,
            "protocols": {k: sorted(v) for k, v in facts.protocols.items()},
        },
        "checked": {
            "active_docs_count": len(active_docs),
            "single_source_restricted_count": len(single_source_restricted),
            "manuals_and_readmes_count": len(manuals_and_readmes),
            "code_scan_roots": list(CODE_SCAN_ROOTS),
            "stage_marker_allowlist": STAGE_MARKER_ALLOWLIST,
        },
        "summary": {
            "total_violations": len(all_violations),
            "code_stage_marker_violations": len(code_stage_violations),
            "manual_stage_marker_violations": len(manual_stage_violations),
            "doc_fact_violations": len(fact_violations) + len(doc_fact_violations),
            "link_violations": len(link_violations),
            "legacy_dir_violations": len(legacy_dir_violations),
            "by_category": dict(sorted(by_category.items())),
        },
        "violations": [
            {"category": v.category, "file": v.file, "line": v.line, "detail": v.detail}
            for v in all_violations
        ],
    }


def main() -> int:
    report = run_check()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
