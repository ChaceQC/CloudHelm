"""Remote Agent 独立归档自包含性、依赖隔离与隔离运行契约测试。"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import tomllib

from modules.compose import step_planning
from modules.delivery import deployment_planning
from modules.delivery.remote_packager import build_remote_agent_bundle
from modules.recovery import recovery_compare
from packages.contracts.maintenance import recovery as recovery_contracts

METHOD = "remote-bundle-r1"
REPO_ROOT = Path(__file__).resolve().parents[2]
LOCAL_ROOTS = frozenset({"apps", "database", "modules", "packages", "scripts", "services"})
FORBIDDEN_TOP_MODULES = frozenset({"alembic", "database", "dbos", "fastapi", "pydantic_ai", "uvicorn"})
FORBIDDEN_INTERNAL_PREFIXES = (
    "database",
    "modules.artifacts.locations",
    "modules.artifacts.registry_store",
    "modules.artifacts.tables",
    "modules.delivery.deployment_planning",
    "modules.delivery.deployment_store",
    "modules.delivery.deployment_tables",
    "modules.delivery.target_facts",
    "modules.identity",
    "modules.maintenance",
    "modules.recovery",
    "modules.releases",
    "scripts.ops.backup_postgres",
    "scripts.ops.oci_backup",
    "scripts.ops.recovery",
)
STEP_PLANNING_FORBIDDEN = (
    "database",
    "dbos",
    "fastapi",
    "modules.artifacts",
    "modules.delivery.deployment_store",
    "modules.delivery.deployment_tables",
    "modules.delivery.target_facts",
    "modules.maintenance",
    "modules.releases",
    "pydantic_ai",
    "sqlalchemy",
)
EXPECTED_IMPORT_MODULES = (
    "services.remote-agent.backend",
    "services.remote-agent.runtime",
    "services.remote-agent.probes",
    "services.remote-agent.backups",
    "services.remote-agent.emergency",
    "services.remote-agent.archive_worker",
    "services.remote-agent.closeout",
    "services.remote-agent.restart",
    "scripts.ops.backup",
    "scripts.ops.target_inventory",
)
THIRD_PARTY_TO_DIST = {
    "httpx": "httpx",
    "psycopg": "psycopg[binary]",
    "pydantic": "pydantic",
    "rfc8785": "rfc8785",
    "sqlalchemy": "sqlalchemy",
    "yaml": "pyyaml",
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _matches_prefix(module_name: str, prefixes: tuple[str, ...]) -> bool:
    return any(module_name == p or module_name.startswith(p + ".") for p in prefixes)


def _is_type_checking_if(node: ast.If) -> bool:
    test = node.test
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _iter_runtime_imports(tree: ast.AST):
    def _walk(node: ast.AST):
        if isinstance(node, ast.If) and _is_type_checking_if(node):
            for child in node.orelse:
                yield from _walk(child)
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node
            return
        for child in ast.iter_child_nodes(node):
            yield from _walk(child)

    yield from _walk(tree)


def _resolve_module_in_root(root: Path, mod_name: str) -> Path | None:
    parts = mod_name.split(".")
    as_file = root.joinpath(*parts).with_suffix(".py")
    if as_file.is_file():
        return as_file
    as_pkg = root.joinpath(*parts, "__init__.py")
    if as_pkg.is_file():
        return as_pkg
    return None


def _parse_module_imports(root: Path, path: Path, current_mod: str) -> tuple[set[str], set[str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    internal: set[str] = set()
    external: set[str] = set()
    is_pkg = path.name == "__init__.py"
    pkg_parts = current_mod.split(".") if is_pkg else current_mod.split(".")[:-1]

    def record(mod_name: str, subnames: list[str] | tuple[str, ...] = ()) -> None:
        top = mod_name.split(".", 1)[0]
        if top in LOCAL_ROOTS:
            internal.add(mod_name)
            for sub in subnames:
                candidate = f"{mod_name}.{sub}"
                if _resolve_module_in_root(root, candidate) is not None:
                    internal.add(candidate)
        else:
            external.add(top)

    for node in _iter_runtime_imports(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                record(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                if node.module:
                    target = ".".join(base + node.module.split("."))
                    record(target, [a.name for a in node.names if a.name != "*"])
                else:
                    for alias in node.names:
                        if alias.name != "*":
                            record(".".join(base + [alias.name]))
            elif node.module:
                record(node.module, [a.name for a in node.names if a.name != "*"])
    return internal, external


def test_step_planning_purity_and_compat() -> None:
    src = REPO_ROOT / "modules/compose/step_planning.py"
    require(src.is_file(), "缺少 modules/compose/step_planning.py")
    internal, external = _parse_module_imports(REPO_ROOT, src, "modules.compose.step_planning")
    for mod in sorted(internal | external):
        require(
            not _matches_prefix(mod, STEP_PLANNING_FORBIDDEN),
            f"step_planning.py 包含禁止导入：{mod}",
        )
    for dep_symbol, step_symbol in (
        ("STEP_KINDS", "STEP_KINDS"),
        ("SUPPORTED_STEPS", "SUPPORTED_STEPS"),
        ("plan_steps", "plan_steps"),
        ("make_steps", "make_steps"),
        ("service_config_digest", "service_config_digest"),
        ("_service_config_digest", "service_config_digest"),
        ("_release_migrations", "release_migrations"),
        ("database_service_role", "database_service_role"),
        ("_database_related_secret_slots", "database_related_secret_slots"),
    ):
        require(
            getattr(deployment_planning, dep_symbol) is getattr(step_planning, step_symbol),
            f"deployment_planning.{dep_symbol} 未保持与 step_planning.{step_symbol} 一致",
        )


    require(
        recovery_compare.TargetRequest is recovery_contracts.TargetRequest
        and recovery_compare.TargetInventory is recovery_contracts.TargetInventory,
        "recovery_compare 应直接复用 packages.contracts.maintenance.recovery 中的 TargetRequest/TargetInventory",
    )


def _extract_bundle(archive_path: Path, dest: Path) -> list[str]:
    members: list[str] = []
    with tarfile.open(archive_path, mode="r:gz") as tar:
        for info in tar.getmembers():
            name = info.name
            parts = Path(name).parts
            require(
                not name.startswith("/") and ".." not in parts,
                f"归档包含非法路径：{name}",
            )
            require(info.isfile(), f"归档包含非普通文件条目：{name}")
            members.append(name)
        tar.extractall(dest, filter="data")
    return members


def _check_bundle_ast_closure(extract_dir: Path, members: list[str]) -> dict[str, object]:
    for member in members:
        require(
            not member.startswith((
                "database/",
                "modules/releases/",
                "modules/maintenance/",
                "modules/recovery/",
                "modules/identity/",
            )),
            f"归档泄漏控制面/数据库文件：{member}",
        )
    for forbidden_member in (
        "modules/delivery/deployment_planning.py",
        "services/remote-agent/release_validation.py",
        "scripts/ops/backup_postgres.py",
        "scripts/ops/oci_backup.py",
        "scripts/ops/recovery.py",
    ):
        require(
            forbidden_member not in members,
            f"归档不应包含控制面或 Hub 专用文件：{forbidden_member}",
        )
    for required_member in (
        "scripts/__init__.py",
        "scripts/ops/__init__.py",
        "scripts/ops/backup.py",
        "scripts/ops/target_inventory.py",
        "packages/contracts/maintenance/recovery.py",
        "remote-version.json",
    ):
        require(required_member in members, f"归档缺少远端运维必需文件：{required_member}")

    backup_script = extract_dir / "scripts/ops/backup.py"
    backup_internal, backup_external = _parse_module_imports(extract_dir, backup_script, "scripts.ops.backup")
    backup_third_party = sorted(ext for ext in backup_external if ext not in sys.stdlib_module_names)
    require(
        not backup_internal and not backup_third_party,
        f"scripts/ops/backup.py 顶层及静态 AST 仅允许标准库导入，实际发现：internal={sorted(backup_internal)} third_party={backup_third_party}",
    )

    inventory_script = extract_dir / "scripts/ops/target_inventory.py"
    inv_internal, _ = _parse_module_imports(extract_dir, inventory_script, "scripts.ops.target_inventory")
    inv_forbidden = sorted(mod for mod in inv_internal if mod.startswith(("modules.", "database.")))
    require(
        not inv_forbidden,
        f"scripts/ops/target_inventory.py 不得依赖 Hub 控制面模块：{inv_forbidden}",
    )

    seeds = [
        *sorted((extract_dir / "services/remote-agent").glob("*.py")),
        backup_script,
        inventory_script,
    ]
    require(bool(seeds), "归档内缺少 services/remote-agent/*.py")

    visited: set[Path] = set()
    queue: list[tuple[Path, str, list[str]]] = []
    for path in seeds:
        rel = path.relative_to(extract_dir).with_suffix("")
        mod = ".".join(rel.parts)
        queue.append((path, mod, [mod]))

    third_party: set[str] = set()
    stdlib = sys.stdlib_module_names
    while queue:
        path, mod, chain = queue.pop(0)
        if path in visited:
            continue
        visited.add(path)

        parts = mod.split(".")[:-1]
        for idx in range(1, len(parts) + 1):
            pkg_mod = ".".join(parts[:idx])
            pkg_init = extract_dir.joinpath(*parts[:idx], "__init__.py")
            require(pkg_init.is_file(), f"缺少父包标记文件：{pkg_init.relative_to(extract_dir)}")
            if pkg_init not in visited:
                queue.append((pkg_init, pkg_mod, [*chain, f"{pkg_mod}.__init__"]))

        internal, external = _parse_module_imports(extract_dir, path, mod)
        for ext in sorted(external):
            require(
                ext not in FORBIDDEN_TOP_MODULES,
                f"归档依赖泄漏禁止外部包 {ext}：{' -> '.join(chain)}",
            )
            if ext not in stdlib:
                third_party.add(ext)

        for dep in sorted(internal):
            require(
                not _matches_prefix(dep, FORBIDDEN_INTERNAL_PREFIXES),
                f"归档依赖泄漏禁止内部模块 {dep}：{' -> '.join(chain)}",
            )
            dep_path = _resolve_module_in_root(extract_dir, dep)
            require(
                dep_path is not None,
                f"归档缺少传递依赖 {dep}（调用链：{' -> '.join(chain)}）",
            )
            if dep_path not in visited:
                queue.append((dep_path, dep, [*chain, dep]))

    req_file = extract_dir / "requirements-remote.txt"
    require(req_file.is_file(), "归档缺少 requirements-remote.txt")
    req_names = {
        line.strip().split("==", 1)[0].lower()
        for line in req_file.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for forbidden in ("alembic", "dbos", "fastapi", "pydantic-ai", "pydantic-ai-slim", "uvicorn"):
        require(forbidden not in req_names, f"requirements-remote.txt 包含禁止依赖：{forbidden}")
    for pkg in sorted(third_party):
        require(pkg in THIRD_PARTY_TO_DIST, f"检测到未登记第三方依赖：{pkg}")
        expected_dist = THIRD_PARTY_TO_DIST[pkg]
        require(
            expected_dist in req_names,
            f"requirements-remote.txt 缺少第三方依赖 {expected_dist}（来自导入 {pkg}）",
        )
    return {
        "visited_files": len(visited),
        "remote_agent_files": len(seeds),
        "third_party_imports": sorted(third_party),
    }


def _check_isolated_execution(extract_dir: Path) -> dict[str, object]:
    # 1. 清空 PYTHONPATH 仅指向解压目录、cwd 设为解压目录，实际运行 -m services.remote-agent --help
    clean_env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("PYTHON")
    }
    clean_env["PYTHONPATH"] = str(extract_dir)
    help_proc = subprocess.run(
        [sys.executable, "-s", "-B", "-m", "services.remote-agent", "--help"],
        cwd=str(extract_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    require(
        help_proc.returncode == 0,
        f"隔离执行 --help 失败（rc={help_proc.returncode}）：{help_proc.stderr.strip() or help_proc.stdout.strip()}",
    )
    require(
        "CloudHelm Remote Agent" in help_proc.stdout and "--config" in help_proc.stdout,
        f"--help 输出不符合预期：{help_proc.stdout!r}",
    )

    # 1.5 验证远端运维脚本 target_inventory 与 backup 在隔离归档下可直接运行（backup 甚至零第三方依赖）
    inv_help = subprocess.run(
        [sys.executable, "-s", "-B", "-m", "scripts.ops.target_inventory", "--help"],
        cwd=str(extract_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    require(
        inv_help.returncode == 0,
        f"隔离执行 target_inventory --help 失败（rc={inv_help.returncode}）：{inv_help.stderr.strip() or inv_help.stdout.strip()}",
    )
    require(
        "--request" in inv_help.stdout and "--config" in inv_help.stdout,
        f"target_inventory --help 输出不符合预期：{inv_help.stdout!r}",
    )
    inv_bad = subprocess.run(
        [sys.executable, "-s", "-B", "-m", "scripts.ops.target_inventory", "--unknown-secret-flag=secret-value"],
        cwd=str(extract_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    require(
        inv_bad.returncode == 2
        and inv_bad.stderr.strip() == '{"code":"invalid_cli_arguments"}'
        and "secret-value" not in inv_bad.stderr,
        f"target_inventory 参数错误处理不符合脱敏要求：rc={inv_bad.returncode} stderr={inv_bad.stderr!r}",
    )

    backup_help = subprocess.run(
        [sys.executable, "-S", "-s", "-B", "-m", "scripts.ops.backup", "--help"],
        cwd=str(extract_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    require(
        backup_help.returncode == 0,
        f"隔离纯标准库执行 backup --help 失败（rc={backup_help.returncode}）：{backup_help.stderr.strip() or backup_help.stdout.strip()}",
    )
    require(
        all(token in backup_help.stdout for token in ("ledger", "verify", "restore")),
        f"backup --help 输出不符合预期：{backup_help.stdout!r}",
    )

    # 1.6 在解压后的隔离环境中真实执行一次 ledger 备份 -> list -> verify -> restore（全程 -S 禁用第三方库）
    expected_version = str(tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"])
    with tempfile.TemporaryDirectory(prefix="cloudhelm-isolated-ledger-") as ledger_tmp:
        work = Path(ledger_tmp)
        os.chmod(work, 0o700)
        state_dir = work / "state"
        records_dir = work / "records"
        backups_root = work / "backups"
        records_dir.mkdir(mode=0o700)
        backups_root.mkdir(mode=0o700)
        (records_dir / "handback.txt").write_text("isolated-handback-record\n", encoding="utf-8")

        init_ledger = subprocess.run(
            [
                sys.executable,
                "-s",
                "-B",
                "-c",
                (
                    "import importlib, sys; "
                    "ledger_mod = importlib.import_module('services.remote-agent.ledger'); "
                    "ledger = ledger_mod.Ledger(sys.argv[1], 'inst-isolated', initialize=True); "
                    "ledger.db.execute(\"INSERT INTO environments VALUES ('env-1', 'rev-1')\"); "
                    "ledger.db.commit(); ledger.close()"
                ),
                str(state_dir),
            ],
            cwd=str(extract_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        require(
            init_ledger.returncode == 0,
            f"隔离初始化 Remote Agent 账本失败：{init_ledger.stderr.strip() or init_ledger.stdout.strip()}",
        )

        backup_dir = backups_root / "node-ledger"
        backup_proc = subprocess.run(
            [
                sys.executable,
                "-S",
                "-s",
                "-B",
                "-m",
                "scripts.ops.backup",
                "ledger",
                str(backup_dir),
                "--executor-id",
                "isolated-node-1",
                "--ledger",
                str(state_dir / "ledger.sqlite3"),
                "--records",
                str(records_dir),
                "--freeze-id",
                "freeze-iso-01",
                "--code-ref",
                "deadbeef",
                "--escrow-id",
                "escrow-iso-01",
            ],
            cwd=str(extract_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        require(
            backup_proc.returncode == 0,
            f"隔离执行 backup ledger 失败（rc={backup_proc.returncode}）：{backup_proc.stderr.strip() or backup_proc.stdout.strip()}",
        )
        backup_out = json.loads(backup_proc.stdout)
        require(
            backup_out["kind"] == "ledger" and backup_out["object_id"] == "isolated-node-1",
            f"隔离 backup ledger 返回摘要异常：{backup_out}",
        )
        manifest_data = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
        require(
            manifest_data["cloudhelm_version"] == expected_version,
            f"隔离备份版本与 pyproject.toml 不符：{manifest_data['cloudhelm_version']} != {expected_version}",
        )

        verify_proc = subprocess.run(
            [
                sys.executable,
                "-S",
                "-s",
                "-B",
                "-m",
                "scripts.ops.backup",
                "verify",
                str(backup_dir),
                "--digest",
                backup_out["manifest_sha256"],
            ],
            cwd=str(extract_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        require(
            verify_proc.returncode == 0 and json.loads(verify_proc.stdout)["status"] == "verified",
            f"隔离执行 backup verify 失败：{verify_proc.stderr.strip() or verify_proc.stdout.strip()}",
        )

        list_proc = subprocess.run(
            [sys.executable, "-S", "-s", "-B", "-m", "scripts.ops.backup", "list", str(backups_root)],
            cwd=str(extract_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        require(
            list_proc.returncode == 0
            and len(json.loads(list_proc.stdout)["unchecked"]) == 1,
            f"隔离执行 backup list 失败：{list_proc.stderr.strip() or list_proc.stdout.strip()}",
        )

        restored_dir = work / "restored-ledger"
        restore_proc = subprocess.run(
            [
                sys.executable,
                "-S",
                "-s",
                "-B",
                "-m",
                "scripts.ops.backup",
                "restore",
                str(backup_dir),
                "--digest",
                backup_out["manifest_sha256"],
                "--to",
                str(restored_dir),
            ],
            cwd=str(extract_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        require(
            restore_proc.returncode == 0
            and json.loads(restore_proc.stdout)["status"] == "review_only"
            and (restored_dir / "ledger.review.sqlite3").is_file()
            and (restored_dir / "records" / "handback.txt").read_text(encoding="utf-8") == "isolated-handback-record\n",
            f"隔离执行 backup restore(ledger) 失败：{restore_proc.stderr.strip() or restore_proc.stdout.strip()}",
        )

    # 2. 使用 -I 彻底隔离环境变量与用户目录，仅将解压目录放入 sys.path[0]，导入核心模块并校验来源路径
    probe_script = r"""
import importlib, json, sys
from pathlib import Path

extract_dir = Path(sys.argv[1]).resolve()
repo_root = Path(sys.argv[2]).resolve()
targets = json.loads(sys.argv[3])

sys.path[:] = [
    str(extract_dir),
    *[
        entry for entry in sys.path
        if entry and not (
            Path(entry).resolve() == repo_root
            or (
                Path(entry).resolve().is_relative_to(repo_root)
                and ".venv" not in Path(entry).resolve().parts
            )
        )
    ],
]

imported = {}
for name in targets:
    mod = importlib.import_module(name)
    mod_file = Path(mod.__file__).resolve()
    assert mod_file.is_relative_to(extract_dir), f"module outside extract_dir: {name} -> {mod_file}"
    imported[name] = str(mod_file.relative_to(extract_dir))

backend_mod = sys.modules["services.remote-agent.backend"]
assert backend_mod.plan_steps.__module__ == "modules.compose.step_planning", backend_mod.plan_steps.__module__

forbidden_loaded = [
    name for name in sys.modules
    if name in {"alembic", "database", "dbos", "fastapi", "pydantic_ai", "uvicorn"}
    or name.startswith((
        "alembic.", "database.", "dbos.", "fastapi.", "pydantic_ai.", "uvicorn.",
        "modules.releases.", "modules.maintenance.", "modules.recovery.", "modules.identity.",
        "modules.delivery.deployment_planning",
    ))
    or name in {
        "modules.releases", "modules.maintenance", "modules.recovery", "modules.identity",
        "modules.delivery.deployment_planning",
    }
]
assert not forbidden_loaded, f"forbidden modules loaded: {forbidden_loaded}"

for name, mod in list(sys.modules.items()):
    if name.split(".", 1)[0] not in {"services", "modules", "packages", "scripts"}:
        continue
    mod_file = getattr(mod, "__file__", None)
    if mod_file is not None:
        resolved = Path(mod_file).resolve()
        assert resolved.is_relative_to(extract_dir), f"transitive module from repo: {name} -> {resolved}"

for blocked in (
    "database.connection",
    "modules.delivery.deployment_planning",
    "modules.compose.validation_recipe",
    "modules.releases.commands",
    "modules.recovery.recovery_compare",
    "modules.identity.cli",
    "scripts.ops.backup_postgres",
    "scripts.ops.oci_backup",
    "scripts.ops.recovery",
):
    try:
        importlib.import_module(blocked)
    except ModuleNotFoundError:
        pass
    else:
        raise AssertionError(f"blocked module unexpectedly importable: {blocked}")

print(json.dumps({"imported_count": len(imported), "imported": imported}, ensure_ascii=False))
"""
    import_proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            probe_script,
            str(extract_dir),
            str(REPO_ROOT),
            json.dumps(list(EXPECTED_IMPORT_MODULES)),
        ],
        cwd=str(extract_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    require(
        import_proc.returncode == 0,
        f"隔离导入测试失败（rc={import_proc.returncode}）：{import_proc.stderr.strip() or import_proc.stdout.strip()}",
    )
    payload = json.loads(import_proc.stdout)
    return {
        "cli_help_ok": True,
        "target_inventory_cli_ok": True,
        "backup_ledger_isolated_ok": True,
        "imported_count": payload["imported_count"],
    }


def main() -> int:
    try:
        test_step_planning_purity_and_compat()
        with tempfile.TemporaryDirectory(prefix="cloudhelm-remote-bundle-") as tmp:
            tmp_path = Path(tmp)
            out_dir = tmp_path / "dist"
            extract_dir = tmp_path / "extracted"
            extract_dir.mkdir(parents=True)

            bundle = build_remote_agent_bundle(repo_root=REPO_ROOT, output_dir=out_dir)
            bundle_again = build_remote_agent_bundle(repo_root=REPO_ROOT, output_dir=out_dir)
            require(bundle.archive_path.is_file(), "归档文件未生成")
            require(bundle.sha256.startswith("sha256:") and len(bundle.sha256) == 71, "归档 sha256 格式异常")
            require(bundle == bundle_again, "同源重复打包结果应完全一致")

            members = _extract_bundle(bundle.archive_path, extract_dir)
            require(len(members) == bundle.file_count, "解压文件数与归档元数据不符")
            ast_summary = _check_bundle_ast_closure(extract_dir, members)
            exec_summary = _check_isolated_execution(extract_dir)

        print(json.dumps({
            "status": "passed",
            "method": METHOD,
            "bundle_sha256": bundle.sha256,
            "file_count": bundle.file_count,
            "size_bytes": bundle.size_bytes,
            "ast": ast_summary,
            "isolated_exec": exec_summary,
        }, ensure_ascii=False))
        return 0
    except Exception as error:
        print(json.dumps({
            "status": "failed",
            "method": METHOD,
            "error": f"{type(error).__name__}: {error}",
        }, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
