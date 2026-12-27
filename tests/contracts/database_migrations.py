"""离线校验数据库 Alembic 线性迁移链、命名规范、表元数据覆盖及启动升级衔接。"""

from __future__ import annotations

import ast
import json
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from alembic.config import Config
from alembic.script import ScriptDirectory

from database.models import load_business_metadata
from database.readiness import DatabaseNotReady, load_migration_chain
from database.tables import BASELINE_REVISION, BUSINESS_REVISION
from scripts.stack import cli as stack_cli

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = ROOT / "database" / "migrations"
VERSIONS_DIR = MIGRATIONS_DIR / "versions"
BASELINE_SQL = MIGRATIONS_DIR / "hub_baseline.sql"

_FILENAME_PATTERN = re.compile(r"^([0-9]{4})_([a-z][a-z0-9_]*)\.py$")
_CREATE_TABLE_RE = re.compile(r"CREATE TABLE (?:IF NOT EXISTS )?cloudhelm\.([a-z0-9_]+)")
_DROP_TABLE_RE = re.compile(r"DROP TABLE (?:IF EXISTS )?cloudhelm\.([a-z0-9_]+)")
_CREATE_INDEX_RE = re.compile(
    r"CREATE (?:UNIQUE )?INDEX (?:IF NOT EXISTS )?([a-z0-9_]+)\s+ON cloudhelm\.([a-z0-9_]+)"
)
_DROP_INDEX_RE = re.compile(r"DROP INDEX (?:IF EXISTS )?cloudhelm\.([a-z0-9_]+)")

# 动态拼接拦截前缀，避免在测试代码本身残留旧代号字面量。
_FORBIDDEN_SEGMENT_PREFIXES = (
    "ph" + "ase",
    "st" + "age",
    "cu" + "t",
    "qr" + "y",
    "au" + "to",
)
_FORBIDDEN_EXACT_TOKENS = ("v2_" + "compat",)
_FORBIDDEN_PLAN_CODE_RE = re.compile(r"^p[0-9]+$")


def _has_forbidden_marker(name: str) -> bool:
    lowered = name.lower()
    if any(token in lowered for token in _FORBIDDEN_EXACT_TOKENS):
        return True
    for segment in lowered.split("_"):
        if _FORBIDDEN_PLAN_CODE_RE.fullmatch(segment):
            return True
        if any(segment.startswith(prefix) for prefix in _FORBIDDEN_SEGMENT_PREFIXES):
            return True
    return False


def _parse_migration_module(path: Path) -> dict[str, object]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    assignments: dict[str, object] = {}
    functions: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            functions.add(node.name)
        elif isinstance(node, ast.Assign):
            try:
                value = ast.literal_eval(node.value)
            except (ValueError, SyntaxError):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assignments[target.id] = value
    return {"assignments": assignments, "functions": functions}


def _check_linear_migration_directory() -> tuple[str, ...]:
    files = sorted(path for path in VERSIONS_DIR.glob("*.py") if path.name != "__init__.py")
    assert files, "未找到任何 Alembic 迁移脚本。"

    scripts_by_rev: dict[str, dict[str, object]] = {}
    down_to_children: dict[str | None, list[str]] = {}
    for path in files:
        match = _FILENAME_PATTERN.fullmatch(path.name)
        assert match is not None, f"迁移脚本文件名不符合四位序号蛇形规范：{path.name}"
        seq_num = int(match.group(1))
        stem = path.stem
        assert not _has_forbidden_marker(stem), f"迁移脚本文件名包含禁用阶段标记：{path.name}"

        parsed = _parse_migration_module(path)
        assignments = parsed["assignments"]
        functions = parsed["functions"]
        assert {"upgrade", "downgrade"}.issubset(functions), f"迁移脚本缺少 upgrade/downgrade：{path.name}"

        revision = assignments.get("revision")
        down_revision = assignments.get("down_revision")
        branch_labels = assignments.get("branch_labels")
        depends_on = assignments.get("depends_on")

        assert isinstance(revision, str) and revision == stem, f"revision 与文件名不一致：{path.name}"
        assert len(revision) <= 32, f"revision 长度超过 32 字符限制：{revision}"
        assert not _has_forbidden_marker(revision), f"revision 包含禁用阶段标记：{revision}"
        assert branch_labels is None and depends_on is None, f"线性迁移链禁止配置分支或跨链依赖：{path.name}"
        assert down_revision is None or isinstance(down_revision, str), f"禁止合并分叉迁移：{path.name}"
        assert revision not in scripts_by_rev, f"存在重复 revision：{revision}"

        scripts_by_rev[revision] = {
            "seq": seq_num,
            "down_revision": down_revision,
            "path": path,
        }
        down_to_children.setdefault(down_revision, []).append(revision)

    roots = down_to_children.get(None, [])
    assert roots == [BASELINE_REVISION], f"迁移链必须以 {BASELINE_REVISION} 为唯一根，当前为：{roots}"
    for parent, children in down_to_children.items():
        assert len(children) == 1, f"迁移链在 {parent} 处出现分叉：{children}"

    ordered: list[str] = []
    current: str | None = BASELINE_REVISION
    while current is not None:
        ordered.append(current)
        next_list = down_to_children.get(current, [])
        current = next_list[0] if next_list else None

    assert len(ordered) == len(scripts_by_rev), "存在未接入主链的孤立迁移脚本。"
    for index, rev in enumerate(ordered, start=1):
        assert scripts_by_rev[rev]["seq"] == index, f"迁移序号不连续：{rev} 预期序号 {index:04d}"
    assert ordered[-1] == BUSINESS_REVISION, f"最新 head 必须等于 BUSINESS_REVISION（{BUSINESS_REVISION}），当前为：{ordered[-1]}"

    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    script_dir = ScriptDirectory.from_config(config)
    assert tuple(script_dir.get_bases()) == (BASELINE_REVISION,), "Alembic 根版本校验失败。"
    assert tuple(script_dir.get_heads()) == (BUSINESS_REVISION,), "Alembic 头版本校验失败。"

    chain = load_migration_chain()
    assert chain == tuple(ordered), f"load_migration_chain 返回顺序不匹配：{chain} != {tuple(ordered)}"
    return chain


def _check_negative_chain_guards() -> None:
    def _write_env(root: Path) -> Path:
        versions = root / "versions"
        versions.mkdir(parents=True, exist_ok=True)
        (root / "env.py").write_text("", encoding="utf-8")
        return versions

    # 1. 分叉（双 head）必须被拒绝
    with tempfile.TemporaryDirectory(prefix="cloudhelm-mig-fork-") as tmp:
        versions = _write_env(Path(tmp))
        (versions / "0001_hub_baseline.py").write_text(
            'revision = "0001_hub_baseline"\ndown_revision = None\nbranch_labels = None\ndepends_on = None\n',
            encoding="utf-8",
        )
        (versions / "0002_branch_a.py").write_text(
            'revision = "0002_branch_a"\ndown_revision = "0001_hub_baseline"\nbranch_labels = None\ndepends_on = None\n',
            encoding="utf-8",
        )
        (versions / "0003_branch_b.py").write_text(
            'revision = "0003_branch_b"\ndown_revision = "0001_hub_baseline"\nbranch_labels = None\ndepends_on = None\n',
            encoding="utf-8",
        )
        try:
            load_migration_chain(Path(tmp))
        except DatabaseNotReady as exc:
            assert str(exc) == "migration_chain_invalid"
        else:
            raise AssertionError("分叉迁移目录应当被拒绝。")

    # 2. 非约定根版本必须被拒绝
    with tempfile.TemporaryDirectory(prefix="cloudhelm-mig-root-") as tmp:
        versions = _write_env(Path(tmp))
        (versions / "0001_wrong_root.py").write_text(
            'revision = "0001_wrong_root"\ndown_revision = None\nbranch_labels = None\ndepends_on = None\n',
            encoding="utf-8",
        )
        try:
            load_migration_chain(Path(tmp))
        except DatabaseNotReady as exc:
            assert str(exc) == "migration_chain_invalid"
        else:
            raise AssertionError("非约定根版本的迁移目录应当被拒绝。")

    # 3. 阶段标记命名检测函数自检
    for bad in ("0003_" + "p" + "2" + "_sample", "0003_" + "ph" + "ase4_init", "0003_" + "cu" + "t01_demo"):
        assert _has_forbidden_marker(bad), f"未能识别禁用阶段标记：{bad}"


def _check_metadata_coverage(chain: tuple[str, ...]) -> dict[str, int]:
    metadata = load_business_metadata()
    sql_text = BASELINE_SQL.read_text(encoding="utf-8")
    tables = set(_CREATE_TABLE_RE.findall(sql_text))
    indexes = set(_CREATE_INDEX_RE.findall(sql_text))

    for revision in chain[1:]:
        script_text = (VERSIONS_DIR / f"{revision}.py").read_text(encoding="utf-8")
        tables.update(_CREATE_TABLE_RE.findall(script_text))
        tables.difference_update(_DROP_TABLE_RE.findall(script_text))
        indexes.update(_CREATE_INDEX_RE.findall(script_text))
        dropped_indexes = set(_DROP_INDEX_RE.findall(script_text))
        if dropped_indexes:
            indexes = {pair for pair in indexes if pair[0] not in dropped_indexes}

    metadata_tables = {table.name for table in metadata.tables.values()}
    assert tables == metadata_tables, (
        f"迁移表集合与 SQLAlchemy metadata 不一致："
        f"仅迁移存在={sorted(tables - metadata_tables)}，仅模型存在={sorted(metadata_tables - tables)}"
    )

    metadata_indexes = {(idx.name, table.name) for table in metadata.tables.values() for idx in table.indexes}
    assert indexes == metadata_indexes, (
        f"迁移索引集合与 SQLAlchemy metadata 不一致："
        f"仅迁移存在={sorted(indexes - metadata_indexes)}，仅模型存在={sorted(metadata_indexes - indexes)}"
    )

    baseline_table = metadata.tables["cloudhelm.runtime_baseline"]
    assert "upgraded_at" in baseline_table.c, "runtime_baseline 缺少 upgraded_at 列。"
    mode_checks = [
        str(constraint.sqltext)
        for constraint in baseline_table.constraints
        if getattr(constraint, "name", None) in {"runtime_mode", "ck_runtime_baseline_runtime_mode"}
    ]
    assert mode_checks and "'upgrading'" in mode_checks[0], "runtime_baseline 的 mode 约束未包含 upgrading。"

    history_table = metadata.tables["cloudhelm.schema_migration_history"]
    expected_history_columns = {
        "migration_id", "operation_id", "from_revision", "to_revision",
        "application_version", "status", "started_at", "finished_at",
    }
    assert set(history_table.c.keys()) == expected_history_columns, "schema_migration_history 列定义不匹配。"
    assert {idx.name for idx in history_table.indexes} == {"ix_schema_migration_history_started_at"}
    return {"tables": len(tables), "indexes": len(indexes)}


def _check_stack_cli_upgrade_handoff() -> None:
    with tempfile.TemporaryDirectory(prefix="cloudhelm-stack-db-") as tmp:
        root = Path(tmp)
        cfg = SimpleNamespace(run_dir=root)
        paths = {"migrator_url": root / "migrator_url"}

        calls: list[str] = []

        def fake_manage(_cfg, _paths, action: str):
            calls.append(action)
            if action == "status":
                return 0, {
                    "status": "upgrade_required",
                    "current_revision": BASELINE_REVISION,
                    "target_revision": BUSINESS_REVISION,
                }
            if action == "upgrade":
                return 0, {"status": "ready", "business_revision": BUSINESS_REVISION}
            raise AssertionError(f"意外调用动作：{action}")

        with (
            patch.object(stack_cli, "pid_alive", return_value=False),
            patch.object(stack_cli, "_run_db_manage", side_effect=fake_manage),
        ):
            action, state = stack_cli._ensure_database_ready(cfg, paths)
        assert action == "upgrade" and state["status"] == "ready"
        assert calls == ["status", "upgrade"]

        # Worker 仍在运行时拒绝在启动流程中直接升级
        with (
            patch.object(stack_cli, "pid_alive", return_value=True),
            patch.object(
                stack_cli,
                "_run_db_manage",
                return_value=(0, {"status": "upgrade_required", "current_revision": BASELINE_REVISION}),
            ),
        ):
            try:
                stack_cli._ensure_database_ready(cfg, paths)
            except RuntimeError as exc:
                assert "Hub Worker" in str(exc)
            else:
                raise AssertionError("Worker 运行中时应当拒绝自动执行数据库升级。")


def main() -> int:
    chain = _check_linear_migration_directory()
    _check_negative_chain_guards()
    counts = _check_metadata_coverage(chain)
    _check_stack_cli_upgrade_handoff()
    print(json.dumps({
        "status": "passed",
        "method": "database-migrations-contract",
        "chain": list(chain),
        "head": chain[-1],
        **counts,
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
