"""架构边界守卫测试：校验控制面模块分层、无环依赖、零跨域私有导入与零跨域直接写表。"""

from __future__ import annotations

import ast
from collections import defaultdict, deque
from dataclasses import dataclass
import importlib
import json
from pathlib import Path
import re
from typing import Any

from sqlalchemy import Table

from database.models import TABLE_MODULES

METHOD = "architecture-boundaries-r1"
REPO_ROOT = Path(__file__).resolve().parents[2]
MODULES_DIR = REPO_ROOT / "modules"

# 允许被顶层装配和独立 HTTP 入口引用的模块顶层辅助文件（不归属任何业务域子目录）。
TOP_LEVEL_UTILITY_MODULES = frozenset({"bootstrap_hooks", "platform_paths", "secret_box"})
BOOTSTRAP_HOOK_CALLERS = frozenset({
    "modules/orchestration/remote_http.py",
    "modules/runner_gateway/runner_http.py",
})

# 阶段化代号拦截规则：匹配 p0/p1/p2/p4、phase<数字>、stage<数字>、cut<数字>、qry<数字>、auto<数字> 及 v2_compat。
_FORBIDDEN_STAGE_CODENAME_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:p|phase|stage|cut|qry|auto)_?[0-9]+(?:$|[^a-z0-9])"
)
_FORBIDDEN_EXACT_SUBSTRINGS = ("v2_compat",)
_SQL_WRITE_TABLE_RE = re.compile(
    r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+(?:cloudhelm\.)?([a-z_][a-z0-9_]*)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Violation:
    category: str
    file: str
    line: int
    detail: str


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _discover_domains() -> tuple[str, ...]:
    return tuple(
        sorted(
            entry.name
            for entry in MODULES_DIR.iterdir()
            if entry.is_dir() and not entry.name.startswith((".", "__"))
        )
    )


def _domain_of(path: Path, domains: set[str]) -> str | None:
    rel = path.relative_to(MODULES_DIR)
    if len(rel.parts) >= 2 and rel.parts[0] in domains:
        return rel.parts[0]
    return None


def _load_table_registry() -> tuple[dict[str, dict[str, tuple[str, str]]], dict[str, str]]:
    """反射加载全部数据库表定义模块（含工厂函数生成的表），建立符号与物理表到业务域的映射。"""
    by_module: dict[str, dict[str, tuple[str, str]]] = {}
    by_table_name: dict[str, str] = {}
    for mod_name in TABLE_MODULES:
        parts = mod_name.split(".")
        if len(parts) < 3 or parts[0] != "modules":
            continue
        domain = parts[1]
        mod = importlib.import_module(mod_name)
        symbols: dict[str, tuple[str, str]] = {}
        for attr_name, value in vars(mod).items():
            if isinstance(value, Table):
                symbols[attr_name] = (domain, value.name)
                by_table_name[value.name] = domain
        by_module[mod_name] = symbols
    return by_module, by_table_name


def _resolve_import_from(path: Path, node: ast.ImportFrom) -> str | None:
    rel = path.relative_to(REPO_ROOT)
    parts = list(rel.with_suffix("").parts)
    if path.name == "__init__.py":
        pkg_parts = parts[:-1]
    else:
        pkg_parts = parts[:-1]
    if node.level > 0:
        if node.level - 1 > len(pkg_parts):
            return None
        base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
        if node.module:
            return ".".join([*base, *node.module.split(".")])
        return ".".join(base)
    return node.module


def _extract_dynamic_module_literal(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and node.values:
        first = node.values[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _extract_dynamic_module_literal(node.left)
        right = _extract_dynamic_module_literal(node.right)
        if left is not None and right is not None:
            return left + right
        return left
    return None


def _is_forbidden_stage_identifier(name: str) -> bool:
    lowered = name.lower()
    if any(token in lowered for token in _FORBIDDEN_EXACT_SUBSTRINGS):
        return True
    return _FORBIDDEN_STAGE_CODENAME_RE.search(lowered) is not None


def _check_file(
    path: Path,
    domain: str | None,
    domains: set[str],
    tables_by_module: dict[str, dict[str, tuple[str, str]]],
    tables_by_name: dict[str, str],
) -> tuple[list[Violation], set[tuple[str, str, int, str]]]:
    rel_str = _rel(path)
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=rel_str)

    violations: list[Violation] = []
    # 记录跨业务域边：(source_domain, target_domain, lineno, target_module)
    domain_edges: set[tuple[str, str, int, str]] = set()

    # 1. 路径与函数名阶段化代号检查（仅对 modules/ 下目录、文件及顶层/类函数名生效）
    stem = path.stem
    if stem != "__init__" and _is_forbidden_stage_identifier(stem):
        violations.append(Violation("stage_codename", rel_str, 1, f"文件名包含禁止的阶段化代号：{path.name}"))
    for parent_part in path.relative_to(MODULES_DIR).parts[:-1]:
        if _is_forbidden_stage_identifier(parent_part):
            violations.append(Violation("stage_codename", rel_str, 1, f"目录名包含禁止的阶段化代号：{parent_part}"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _is_forbidden_stage_identifier(node.name):
                violations.append(
                    Violation("stage_codename", rel_str, node.lineno, f"函数名包含禁止的阶段化代号：{node.name}")
                )

    # 2. 扫描静态与动态导入，同时收集表符号、表模块别名和 SQLAlchemy 写函数别名
    sa_write_funcs: set[str] = set()
    sa_module_aliases: set[str] = set()
    table_var_domains: dict[str, set[tuple[str, str]]] = defaultdict(set)
    table_mod_aliases: dict[str, str] = {}

    def _record_module_target(target: str, lineno: int, imported_names: list[str] | None = None) -> None:
        if target == "services" or target.startswith("services."):
            violations.append(
                Violation("services_import", rel_str, lineno, f"业务域模块禁止导入 services：{target}")
            )
            return

        if target == "modules.bootstrap_hooks":
            if rel_str in {"modules/common/hooks.py", "modules/workflow/hooks.py"}:
                violations.append(
                    Violation("bootstrap_reverse_import", rel_str, lineno, "底层钩子注册表禁止反向导入 bootstrap_hooks")
                )
            elif domain is not None and rel_str not in BOOTSTRAP_HOOK_CALLERS:
                violations.append(
                    Violation(
                        "bootstrap_reverse_import",
                        rel_str,
                        lineno,
                        f"业务域模块不应直接导入顶层装配模块：{target}",
                    )
                )
            return

        parts = target.split(".")
        if parts[0] != "modules" or len(parts) < 2:
            return
        if parts[1] in TOP_LEVEL_UTILITY_MODULES:
            return
        target_domain = parts[1]
        if target_domain not in domains:
            return

        if domain is not None and target_domain != domain:
            domain_edges.add((domain, target_domain, lineno, target))
            for seg in parts[2:]:
                if seg.startswith("_") and not (seg.startswith("__") and seg.endswith("__")):
                    violations.append(
                        Violation(
                            "cross_domain_private_import",
                            rel_str,
                            lineno,
                            f"禁止跨域导入私有模块段：{target}",
                        )
                    )
            if imported_names:
                for name in imported_names:
                    if name.startswith("_") and not (name.startswith("__") and name.endswith("__")):
                        violations.append(
                            Violation(
                                "cross_domain_private_import",
                                rel_str,
                                lineno,
                                f"禁止跨域导入私有符号：{target}.{name}",
                            )
                        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = alias.name
                bound = alias.asname or target.split(".")[-1]
                _record_module_target(target, node.lineno)
                if target == "sqlalchemy" or target.startswith("sqlalchemy."):
                    sa_module_aliases.add(bound)
                if target in tables_by_module:
                    table_mod_aliases[bound] = target
        elif isinstance(node, ast.ImportFrom):
            resolved = _resolve_import_from(path, node)
            if not resolved:
                continue
            names = [alias.name for alias in node.names if alias.name != "*"]
            _record_module_target(resolved, node.lineno, imported_names=names)

            if resolved == "sqlalchemy" or resolved.startswith("sqlalchemy."):
                for alias in node.names:
                    if alias.name in {"insert", "update", "delete"}:
                        sa_write_funcs.add(alias.asname or alias.name)
            if resolved in tables_by_module:
                mod_tables = tables_by_module[resolved]
                for alias in node.names:
                    if alias.name in mod_tables:
                        table_var_domains[alias.asname or alias.name].add(mod_tables[alias.name])
            else:
                for alias in node.names:
                    candidate = f"{resolved}.{alias.name}"
                    if candidate in tables_by_module:
                        table_mod_aliases[alias.asname or alias.name] = candidate
                    elif resolved == "modules" and alias.name in domains:
                        _record_module_target(candidate, node.lineno)
        elif isinstance(node, ast.Call):
            fn = node.func
            is_dynamic = (
                (isinstance(fn, ast.Name) and fn.id in {"import_module", "__import__"})
                or (isinstance(fn, ast.Attribute) and fn.attr == "import_module")
            )
            if is_dynamic and node.args:
                mod_literal = _extract_dynamic_module_literal(node.args[0])
                if mod_literal:
                    _record_module_target(mod_literal, node.lineno)

    # 3. 跨域直接写他域表检查（仅针对业务域内部代码，含变量别名、容器解包和循环变量传播）
    if domain is None:
        return violations, domain_edges

    def _resolve_table_expr(expr: ast.AST, env: dict[str, set[tuple[str, str]]]) -> set[tuple[str, str]]:
        if isinstance(expr, ast.Name):
            return set(env.get(expr.id, ()))
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            mod_name = table_mod_aliases.get(expr.value.id)
            if mod_name and expr.attr in tables_by_module.get(mod_name, {}):
                return {tables_by_module[mod_name][expr.attr]}
        if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
            out: set[tuple[str, str]] = set()
            for elt in expr.elts:
                out.update(_resolve_table_expr(elt, env))
            return out
        if isinstance(expr, ast.Dict):
            out = set()
            for val in expr.values:
                if val is not None:
                    out.update(_resolve_table_expr(val, env))
            return out
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute):
            if expr.func.attr in {"values", "items", "get"}:
                return _resolve_table_expr(expr.func.value, env)
        if isinstance(expr, ast.Subscript):
            return _resolve_table_expr(expr.value, env)
        return set()

    def _bind_target(target: ast.AST, values: set[tuple[str, str]], env: dict[str, set[tuple[str, str]]]) -> None:
        if not values:
            return
        if isinstance(target, ast.Name):
            env.setdefault(target.id, set()).update(values)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                _bind_target(elt, values, env)

    # 按模块作用域与各函数作用域分别传播变量别名，避免不同函数的同名局部变量相互串扰
    def _propagate_scope(body_nodes: list[ast.stmt], base_env: dict[str, set[tuple[str, str]]]) -> dict[str, set[tuple[str, str]]]:
        local_env: dict[str, set[tuple[str, str]]] = {k: set(v) for k, v in base_env.items()}

        def _iter_scope_stmts(stmts: list[ast.stmt]):
            for stmt in stmts:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                yield stmt
                for field_name in ("body", "orelse", "finalbody"):
                    sub = getattr(stmt, field_name, None)
                    if isinstance(sub, list):
                        yield from _iter_scope_stmts(sub)
                handlers = getattr(stmt, "handlers", None)
                if isinstance(handlers, list):
                    for handler in handlers:
                        yield from _iter_scope_stmts(handler.body)

        scope_stmts = list(_iter_scope_stmts(body_nodes))
        for _ in range(3):
            changed = False
            for stmt in scope_stmts:
                if isinstance(stmt, ast.Assign):
                    resolved_vals = _resolve_table_expr(stmt.value, local_env)
                    if resolved_vals:
                        for tgt in stmt.targets:
                            before = sum(len(v) for v in local_env.values())
                            _bind_target(tgt, resolved_vals, local_env)
                            if sum(len(v) for v in local_env.values()) > before:
                                changed = True
                elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                    resolved_vals = _resolve_table_expr(stmt.value, local_env)
                    if resolved_vals:
                        before = sum(len(v) for v in local_env.values())
                        _bind_target(stmt.target, resolved_vals, local_env)
                        if sum(len(v) for v in local_env.values()) > before:
                            changed = True
                elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                    resolved_vals = _resolve_table_expr(stmt.iter, local_env)
                    if resolved_vals:
                        before = sum(len(v) for v in local_env.values())
                        _bind_target(stmt.target, resolved_vals, local_env)
                        if sum(len(v) for v in local_env.values()) > before:
                            changed = True
            if not changed:
                break
        return local_env

    def _scan_calls_in_scope(body_nodes: list[ast.stmt], scope_env: dict[str, set[tuple[str, str]]]) -> None:
        def _walk_exprs(node: ast.AST):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return
            if isinstance(node, ast.Call):
                fn = node.func
                target_tables: set[tuple[str, str]] = set()
                op_kind: str | None = None

                if isinstance(fn, ast.Name) and fn.id in sa_write_funcs and node.args:
                    op_kind = fn.id
                    target_tables = _resolve_table_expr(node.args[0], scope_env)
                elif isinstance(fn, ast.Attribute) and fn.attr in {"insert", "update", "delete"}:
                    if isinstance(fn.value, ast.Name) and fn.value.id in sa_module_aliases and node.args:
                        op_kind = fn.attr
                        target_tables = _resolve_table_expr(node.args[0], scope_env)
                    else:
                        direct = _resolve_table_expr(fn.value, scope_env)
                        if direct:
                            op_kind = fn.attr
                            target_tables = direct
                elif (
                    (isinstance(fn, ast.Name) and fn.id == "text")
                    or (isinstance(fn, ast.Attribute) and fn.attr == "text")
                ) and node.args:
                    sql_text = _extract_dynamic_module_literal(node.args[0])
                    if sql_text:
                        for match in _SQL_WRITE_TABLE_RE.finditer(sql_text):
                            table_name = match.group(1).lower()
                            owner = tables_by_name.get(table_name)
                            if owner is not None and owner != domain:
                                violations.append(
                                    Violation(
                                        "cross_domain_table_write",
                                        rel_str,
                                        node.lineno,
                                        f"域 {domain} 通过原始 SQL 直接写 {owner} 域表 {table_name}",
                                    )
                                )

                if op_kind and target_tables:
                    for owner_domain, table_name in sorted(target_tables):
                        if owner_domain != domain:
                            violations.append(
                                Violation(
                                    "cross_domain_table_write",
                                    rel_str,
                                    node.lineno,
                                    f"域 {domain} 通过 {op_kind}() 直接写 {owner_domain} 域表 {table_name}",
                                )
                            )
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.stmt):
                    continue
                _walk_exprs(child)

        for stmt in body_nodes:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_env = _propagate_scope(stmt.body, scope_env)
                _scan_calls_in_scope(stmt.body, fn_env)
            elif isinstance(stmt, ast.ClassDef):
                cls_env = _propagate_scope(stmt.body, scope_env)
                _scan_calls_in_scope(stmt.body, cls_env)
            else:
                _walk_exprs(stmt)
                for field_name in ("body", "orelse", "finalbody"):
                    sub = getattr(stmt, field_name, None)
                    if isinstance(sub, list):
                        _scan_calls_in_scope(sub, scope_env)
                handlers = getattr(stmt, "handlers", None)
                if isinstance(handlers, list):
                    for handler in handlers:
                        _scan_calls_in_scope(handler.body, scope_env)

    module_env = _propagate_scope(tree.body, table_var_domains)
    _scan_calls_in_scope(tree.body, module_env)

    return violations, domain_edges


def _tarjan_sccs(nodes: tuple[str, ...], adj: dict[str, set[str]]) -> list[list[str]]:
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal index_counter
        indices[node] = index_counter
        lowlink[node] = index_counter
        index_counter += 1
        stack.append(node)
        on_stack.add(node)

        for nxt in sorted(adj.get(node, ())):
            if nxt not in indices:
                strongconnect(nxt)
                lowlink[node] = min(lowlink[node], lowlink[nxt])
            elif nxt in on_stack:
                lowlink[node] = min(lowlink[node], indices[nxt])

        if lowlink[node] == indices[node]:
            component: list[str] = []
            while True:
                item = stack.pop()
                on_stack.remove(item)
                component.append(item)
                if item == node:
                    break
            sccs.append(sorted(component))

    for node in nodes:
        if node not in indices:
            strongconnect(node)
    return sccs


def _topological_levels(nodes: tuple[str, ...], depends_on: dict[str, set[str]]) -> list[dict[str, Any]]:
    """按依赖方向（低层 -> 高层）做 Kahn 拓扑分层，返回各层域列表。"""
    in_degree = {node: len(depends_on.get(node, ())) for node in nodes}
    dependents: dict[str, set[str]] = defaultdict(set)
    for high, lows in depends_on.items():
        for low in lows:
            dependents[low].add(high)

    level = 0
    layers: list[dict[str, Any]] = []
    queue = deque(sorted(node for node, deg in in_degree.items() if deg == 0))
    visited = 0
    while queue:
        current_layer = sorted(queue)
        queue.clear()
        layers.append({"level": level, "domains": current_layer})
        visited += len(current_layer)
        next_ready: list[str] = []
        for low in current_layer:
            for high in sorted(dependents.get(low, ())):
                in_degree[high] -= 1
                if in_degree[high] == 0:
                    next_ready.append(high)
        queue.extend(sorted(next_ready))
        level += 1

    if visited != len(nodes):
        return []
    return layers


def check_architecture_boundaries() -> dict[str, Any]:
    """执行全部架构边界守卫检查并返回汇总报告；发现任何违规时抛出 AssertionError。"""
    domains = _discover_domains()
    domain_set = set(domains)
    tables_by_module, tables_by_name = _load_table_registry()

    all_violations: list[Violation] = []
    edge_samples: dict[tuple[str, str], list[str]] = defaultdict(list)
    depends_on: dict[str, set[str]] = {d: set() for d in domains}
    file_count = 0

    for path in sorted(MODULES_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        file_count += 1
        domain = _domain_of(path, domain_set)
        file_violations, file_edges = _check_file(
            path, domain, domain_set, tables_by_module, tables_by_name,
        )
        all_violations.extend(file_violations)
        for src, dst, lineno, target in sorted(file_edges):
            depends_on[src].add(dst)
            edge_samples[(src, dst)].append(f"{_rel(path)}:{lineno} -> {target}")

    bidirectional_pairs: list[tuple[str, str]] = []
    for i, a in enumerate(domains):
        for b in domains[i + 1 :]:
            if b in depends_on[a] and a in depends_on[b]:
                bidirectional_pairs.append((a, b))
                all_violations.append(
                    Violation(
                        "bidirectional_dependency",
                        f"modules/{a} <-> modules/{b}",
                        0,
                        f"存在双向循环依赖：{a} -> {b}（例：{edge_samples[(a, b)][0]}）"
                        f" 且 {b} -> {a}（例：{edge_samples[(b, a)][0]}）",
                    )
                )

    sccs = [comp for comp in _tarjan_sccs(domains, depends_on) if len(comp) > 1]
    for comp in sccs:
        all_violations.append(
            Violation(
                "cycle_scc",
                ",".join(f"modules/{d}" for d in comp),
                0,
                f"业务域依赖图存在循环强连通分量（共 {len(comp)} 个域）：{' -> '.join(comp)}",
            )
        )

    counts = {
        "services_imports": sum(1 for v in all_violations if v.category == "services_import"),
        "cross_domain_private_imports": sum(
            1 for v in all_violations if v.category == "cross_domain_private_import"
        ),
        "cross_domain_table_writes": sum(1 for v in all_violations if v.category == "cross_domain_table_write"),
        "bidirectional_domain_pairs": len(bidirectional_pairs),
        "cycle_sccs": len(sccs),
        "bootstrap_reverse_imports": sum(1 for v in all_violations if v.category == "bootstrap_reverse_import"),
        "stage_codenames": sum(1 for v in all_violations if v.category == "stage_codename"),
    }

    if all_violations:
        lines = [f"架构边界检查未通过，共发现 {len(all_violations)} 处违规："]
        for item in all_violations:
            loc = f"{item.file}:{item.line}" if item.line else item.file
            lines.append(f"  [{item.category}] {loc} — {item.detail}")
        raise AssertionError("\n".join(lines))

    layers = _topological_levels(domains, depends_on)
    if not layers:
        raise AssertionError("业务域依赖图未能通过 Kahn 拓扑排序，请检查是否存在环。")

    return {
        "status": "passed",
        "method": METHOD,
        "domain_count": len(domains),
        "module_files_checked": file_count,
        "registered_tables_checked": len(tables_by_name),
        "domain_dependency_edges": sum(len(v) for v in depends_on.values()),
        "metrics": counts,
        "topological_layers": layers,
        "domains": list(domains),
    }


def main() -> int:
    try:
        report = check_architecture_boundaries()
    except AssertionError as error:
        print(str(error))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
