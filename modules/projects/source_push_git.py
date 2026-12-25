"""从托管仓库推送指定提交，失败或中断时只查询原远端分支。"""

from contextlib import closing
import os
from pathlib import Path
import shutil
import subprocess

from modules.workspaces.git_objects import GitObjectStore, managed_repository_slot
from modules.workspaces.git_url_import import _prepare_git_auth_env


def _run_controlled_git(args: list[str], *, cwd: Path, credential=None, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": "/nonexistent",
        "XDG_CONFIG_HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/false",
        "GIT_ALLOW_PROTOCOL": "https:http:ssh",
    }
    explicit_proxy = os.environ.get("CLOUDHELM_GIT_PROXY", "").strip()
    if explicit_proxy and not any(ch in explicit_proxy for ch in ("\r", "\n", "\x00")):
        env["HTTP_PROXY"] = explicit_proxy
        env["HTTPS_PROXY"] = explicit_proxy
        env["http_proxy"] = explicit_proxy
        env["https_proxy"] = explicit_proxy
    else:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            value = os.environ.get(key, "").strip()
            if value and not any(ch in value for ch in ("\r", "\n", "\x00")):
                env[key] = value
    no_proxy = (
        os.environ.get("CLOUDHELM_GIT_NO_PROXY", "").strip()
        or os.environ.get("NO_PROXY", "").strip()
        or os.environ.get("no_proxy", "").strip()
        or "127.0.0.1,localhost"
    )
    if not any(ch in no_proxy for ch in ("\r", "\n", "\x00")):
        env["NO_PROXY"] = no_proxy
        env["no_proxy"] = no_proxy
    tmp_dir: Path | None = None
    try:
        if credential is not None:
            tmp_dir = _prepare_git_auth_env(env, credential)
        return subprocess.run(
            ["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false",
             "-c", "credential.helper=", *args],
            cwd=cwd, env=env, stdin=subprocess.DEVNULL, umask=0o077,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, check=False,
        )
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def push_or_reconcile(registry, intent, credential, *, reconcile: bool) -> tuple[str, str, str | None]:
    remote_ref = intent.remote_branch
    if not remote_ref.startswith("refs/"):
        remote_ref = f"refs/heads/{remote_ref}"
    success = ("pushed", "source_push_succeeded", None)
    if not reconcile:
        # pin 只保持存储挂载。读取本地提交后即释放 Git 根目录锁。
        with registry.pin() as storage:
            with closing(GitObjectStore(storage.git_root)) as git:
                if git.read_commit_metadata(intent.source, commit=intent.source_commit) is None:
                    return "failed", "git_push_commit_missing", "托管仓库中找不到受理时记录的提交。"
            repo_path = storage.git_root / managed_repository_slot(intent.source)
            args = ["push", "--porcelain"]
            if intent.force_with_lease:
                args.append("--force-with-lease")
            args.extend(["--", intent.repository_url, f"{intent.source_commit}:{remote_ref}"])
            try:
                pushed = _run_controlled_git(args, cwd=repo_path, credential=credential)
            except (subprocess.TimeoutExpired, OSError):
                pass
            else:
                if pushed.returncode == 0:
                    return success
                # 远端明确拒绝时不再查询。即使分支已有同一提交，也不能把权限拒绝记成成功。
                error = (pushed.stdout + "\n" + pushed.stderr).lower()
                if any(reason in error for reason in ("non-fast-forward", "fetch first", "stale info")):
                    return "failed", "git_push_non_fast_forward", "远端分支已变化，请先核对远端提交。"
                if any(reason in error for reason in (
                    "authentication failed", "permission denied", "could not read username",
                    "error: 403", "error: 401", "invalid username or password", "host key verification failed",
                    "write access to repository not granted",
                )):
                    return "failed", "git_push_auth_failed", "远端拒绝访问，请检查 Git 凭据和仓库权限。"
                if "[rejected]" in pushed.stdout or "[remote rejected]" in pushed.stdout:
                    return "failed", "git_push_failed", "远端拒绝更新目标分支。"

    # 远端已写入但响应丢失时仍可确认成功。超时后分支不匹配并不能证明写入已停止。
    try:
        remote = _run_controlled_git(
            ["ls-remote", "--refs", "--", intent.repository_url, remote_ref],
            cwd=Path("/"), credential=credential, timeout=30,
        )
    except (subprocess.TimeoutExpired, OSError):
        remote = None
    if remote is not None and remote.returncode == 0:
        if f"{intent.source_commit}\t{remote_ref}" in remote.stdout.splitlines():
            return success
    return "unknown", "git_push_result_unknown", "尚未确认远端分支是否已更新，已暂停推送。"
