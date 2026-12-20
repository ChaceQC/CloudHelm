"""从独立目录核对本轮验收文件，执行便签任务的附加检查。"""

from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from time import monotonic

from modules.collaboration.revision_inputs import (
    RevisionAssets, _CASES, _COPY, _HTTP, _KEYWORD, _MIGRATION, _ORM, _PAGE, _SEED, _UPGRADE,
)
from modules.projects.reference_assets import _digest, _read_public_file
from modules.workspaces.reference_seed import _seed_root


# 独立脚本用 SystemExit 报告比对差异，Playwright 用 AssertionError 报告页面差异。
# 两者都可能带上实际返回值，子进程只把分类和输出摘要交给 Hub。
_RUN_CHECK = """\
from contextlib import redirect_stdout
import hashlib, io, json, os, runpy, sys

if os.name == "nt":
    # WSL 调用 Windows 程序时会重新带入 Windows 用户环境。
    keep = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PROGRAMFILES", "PROGRAMFILES(X86)",
            "PROGRAMDATA", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "COMSPEC"}
    for key in set(os.environ) - keep:
        del os.environ[key]
    from playwright.sync_api import TimeoutError as PageTimeout
else:
    PageTimeout = TimeoutError

sys.argv.pop(0)
sys.path.insert(0, os.path.dirname(sys.argv[0]))
with redirect_stdout(io.StringIO()) as output:
    try:
        runpy.run_path(sys.argv[0], run_name="__main__")
        status = "passed"
    except SystemExit as error:
        if not isinstance(error.code, str):
            raise SystemExit(1)
        if error.code.startswith("需要专用空库。"):
            status = "not_empty"
        else:
            status = "page" if error.code.partition(" 失败，")[0].endswith(" 查询参数") else "http"
    except json.JSONDecodeError:
        status = "http"
    except AssertionError:
        status = "page"
    except (TimeoutError, PageTimeout):
        status = "timeout"
print(status, hashlib.sha256(output.getvalue().encode("utf-8")).hexdigest())
"""


def _execute(entry: Path, profile: str, base_url: str, deadline: float) -> bytes:
    def run(command):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, 0)
        return subprocess.run(
            command, cwd=entry.parent, env={"LANG": "C.UTF-8", "HOME": str(entry.parent)}, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=remaining,
        ).stdout.strip()

    args = ["--base-url", base_url]
    if profile != "keyword":
        args.extend(["--round", profile])
    if entry.name == Path(_HTTP).name:
        interpreter, script = [sys.executable, "-S"], str(entry)
    elif python := shutil.which("python.exe"):
        interpreter = [python]
        script = run(["/usr/bin/wslpath", "-w", str(entry)]).decode("utf-8")
    else:
        # 独立 Linux Runner 使用当前 Python 安装的 Playwright 和宿主的 Edge。
        if not shutil.which("microsoft-edge"):
            raise FileNotFoundError
        interpreter, script = [sys.executable], str(entry)
    return run([*interpreter, "-I", "-B", "-X", "utf8", "-c", _RUN_CHECK, script, *args])


def collect_notes_checks(
    repository, assets: RevisionAssets, *, base_url: str, deadline: float, instance,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], str]:
    """调用方已核对本机验收地址。缺少完整结果的检查留给报告列为待核。"""
    if assets.family == "migration":
        paths = (_MIGRATION, _SEED, _ORM, _UPGRADE)
    elif assets.family == "copy":
        paths = (_COPY, _HTTP)
        entries = ((_COPY, assets.extra_check_ids),)
    else:
        http, page = assets.extra_check_ids
        keyword = assets.profile == "keyword"
        entries = ((_KEYWORD, (http, page)),) if keyword else ((_HTTP, (http,)), (_PAGE, (page,)))
        paths = (_CASES, _HTTP, _KEYWORD if keyword else _PAGE)
    expected = dict(assets.file_digests)
    try:
        with _seed_root(repository) as root:
            files = {path: _read_public_file(root, path) for path in paths}
    except (ValueError, OSError):
        return (), (), ("reference_assets_before_execution_invalid",), _digest(b"")
    if any(_digest(data) != expected.get(path) for path, data in files.items()):
        return (), (), ("reference_assets_before_execution_invalid",), _digest(b"")

    if assets.family == "migration":
        if instance is None:
            return (), (), ("verification_migration_instance_required",), _digest(b"")
        checks, output = instance.check_migration(
            assets.profile.removeprefix("migration-"), files[_MIGRATION], files[_SEED], files[_ORM], files[_UPGRADE],
            deadline=deadline,
        )
        results = dict(zip(assets.extra_check_ids, checks, strict=True))
        return (tuple(key for key, ok in results.items() if ok),
                tuple(key for key, ok in results.items() if not ok), (), _digest(output))

    passed, failed, errors, outputs = [], [], [], []
    try:
        with tempfile.TemporaryDirectory(prefix="cloudhelm-notes-", dir="/tmp") as directory:
            for path, data in files.items():
                target = Path(directory) / Path(path).parent.name / Path(path).name
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(data)
            for path, checks in entries:
                entry = Path(directory) / Path(path).parent.name / Path(path).name
                output = _execute(entry, assets.profile.removeprefix("copy-"), base_url, deadline)
                if not re.fullmatch(rb"(passed|http|page|timeout|not_empty) [0-9a-f]{64}", output):
                    errors.append("reference_output_invalid")
                    break
                outputs.append(output)
                status = output.partition(b" ")[0]
                if status == b"not_empty":
                    errors.append("copy_database_not_empty" if assets.family == "copy" else "search_database_not_empty")
                    break
                if status == b"timeout":
                    errors.append("reference_execution_timeout")
                    break
                if status == b"passed":
                    passed.extend(checks)
                else:
                    # keyword 脚本同时核对两项，提前退出时只能确认实际失败的一项。
                    failed.append(checks[-1] if status == b"page" else checks[0])
    except subprocess.TimeoutExpired:
        errors.append("reference_execution_timeout")
    except (OSError, subprocess.SubprocessError, UnicodeError):
        errors.append("reference_execution_unavailable")
    return tuple(passed), tuple(failed), tuple(errors), _digest(b"\n".join(outputs))
