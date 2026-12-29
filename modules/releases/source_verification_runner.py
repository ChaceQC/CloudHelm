"""独立源码验证 Worker 执行器：覆盖 commands、acceptance 与 ai_review 三种模式。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
import os
from pathlib import Path, PurePosixPath
import re
import signal
import shutil
import subprocess
import tempfile
import time
from typing import Any

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.builds import definition as build_definition
from modules.builds.queries import build_view, find_reusable_build, read_build_intent
from modules.builds.tables import build_runs
from modules.common.errors import BuildBoundaryError, TaskBoundaryError, WorkspaceFileError
from modules.common.git_objects import GitObjectStore
from modules.common.outcomes import make_bounded_dedupe_key
from modules.common.text_safety import safe_context_text
from modules.execution import engineering_registry
from modules.identity.actors import actor_for_command
from modules.identity.autopilot import source_permission_revision
from modules.projects.tables import projects
from modules.releases.acceptance import record_source_acceptance
from modules.releases.source_verification_ai import run_ai_code_review
from modules.releases.source_verifications import (
    read_source_verification_by_id,
    update_source_verification_in_uow,
)
from modules.repositories.revisions import read_source_revision
from modules.workflow.hooks import call_hook
from packages.contracts.projects.descriptor import (
    DESCRIPTOR_FILENAME,
    ProjectCommandSpec,
    ProjectDescriptor,
    parse_project_descriptor_bytes,
)
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.releases.build_records import (
    BuildFixedInputs,
    BuildSourceSpec,
    build_digest,
    compute_variant_digest,
)
from packages.contracts.releases.source_verifications import SourceVerificationView
from packages.contracts.releases.validations import RecordSourceAcceptanceRequest
from packages.contracts.workspaces.git import workspace_path

DEFAULT_COMMAND_TIMEOUT_SECONDS = 300
_MAX_STREAM_SNIPPET_BYTES = 8192
_SAFE_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,95}$")


@dataclass(frozen=True, slots=True)
class _CommandStepOutcome:
    step_id: str
    command_display: str
    working_dir: str
    exit_code: int
    passed: bool
    timed_out: bool
    duration_ms: int
    stdout: str
    stderr: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.step_id,
            "command": self.command_display,
            "working_dir": self.working_dir,
            "exit_code": self.exit_code,
            "passed": self.passed,
            "timed_out": self.timed_out,
            "duration_ms": self.duration_ms,
            "stdout": self.stdout,
            "stderr": self.stderr,
        }


def _classify_error_code(error: Exception) -> str:
    code = getattr(error, "code", None)
    if isinstance(code, str) and _SAFE_ERROR_CODE_RE.fullmatch(code):
        return code
    return "source_verification_execution_error"


def _truncate_stream(raw: str | bytes | None) -> str:
    if raw is None:
        return ""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    cleaned = safe_context_text(text.replace("\x00", ""))
    encoded = cleaned.encode("utf-8")
    if len(encoded) <= _MAX_STREAM_SNIPPET_BYTES:
        return cleaned
    suffix = "\n...(输出已截断)"
    budget = max(0, _MAX_STREAM_SNIPPET_BYTES - len(suffix.encode("utf-8")))
    return encoded[:budget].decode("utf-8", errors="ignore") + suffix


def _sanitized_subprocess_env(scratch_root: Path) -> dict[str, str]:
    home_dir = scratch_root / "home"
    tmp_dir = scratch_root / "tmp"
    home_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    return {
        "PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": str(home_dir),
        "TMPDIR": str(tmp_dir),
        "TMP": str(tmp_dir),
        "TEMP": str(tmp_dir),
        "PYTHONDONTWRITEBYTECODE": "1",
        "CI": "true",
        "NO_COLOR": "1",
    }


def _load_revision_files(runtime, resolved) -> tuple[dict[str, bytes], dict[str, str]]:
    rev = resolved.record
    try:
        with runtime.registry.admit(0) as storage, closing(GitObjectStore(storage.git_root)) as git:
            git.register_source(resolved.source)
            with git.open_revision(resolved.source, rev.source_revision_id, rev.commit_sha) as (tree, read_file):
                if tree.tree_id != rev.tree_id or tree.manifest_digest != rev.file_manifest_digest:
                    raise TaskBoundaryError("source_verification_content_mismatch")
                files: dict[str, bytes] = {}
                modes: dict[str, str] = {}
                for entry in tree.files:
                    files[entry.path] = read_file(entry)
                    modes[entry.path] = entry.mode
                return files, modes
    except WorkspaceFileError as error:
        raise TaskBoundaryError(error.code) from None
    except (OSError, engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise TaskBoundaryError("source_storage_unavailable", status_code=503) from None


def _unpack_files_to_directory(
    target_dir: Path,
    files: Mapping[str, bytes],
    modes: Mapping[str, str],
) -> None:
    target_resolved = target_dir.resolve()
    for rel_path, content in files.items():
        canonical = workspace_path(rel_path)
        dest = (target_dir / PurePosixPath(canonical)).resolve()
        if target_resolved not in dest.parents:
            raise TaskBoundaryError("source_verification_path_invalid")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        if os.name == "posix":
            os.chmod(dest, 0o755 if modes.get(rel_path) == "100755" else 0o644)


def _safe_working_dir(source_dir: Path, rel_dir: str) -> Path:
    if not rel_dir or rel_dir == ".":
        return source_dir
    canonical = workspace_path(rel_dir, allow_root=True)
    if canonical == ".":
        return source_dir
    resolved_root = source_dir.resolve()
    candidate = (source_dir / PurePosixPath(canonical)).resolve()
    if candidate != resolved_root and resolved_root not in candidate.parents:
        raise TaskBoundaryError("source_verification_working_dir_invalid")
    if not candidate.is_dir():
        raise TaskBoundaryError("source_verification_working_dir_missing")
    return candidate


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def _run_isolated_command(
    *,
    step_id: str,
    argv: Sequence[str],
    display_command: str,
    cwd: Path,
    working_dir_label: str,
    env: dict[str, str],
    timeout_seconds: int,
) -> _CommandStepOutcome:
    started = time.monotonic()
    timed_out = False
    proc = subprocess.Popen(
        list(argv),
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=(os.name == "posix"),
    )
    try:
        stdout_raw, stderr_raw = proc.communicate(timeout=max(1, int(timeout_seconds)))
        exit_code = int(proc.returncode if proc.returncode is not None else -1)
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        _kill_process_group(proc)
        try:
            tail_out, tail_err = proc.communicate(timeout=5)
        except Exception:
            tail_out, tail_err = "", ""
        stdout_raw = (exc.stdout or "") if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", errors="replace")
        stderr_raw = (exc.stderr or "") if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", errors="replace")
        if tail_out:
            stdout_raw += tail_out
        if tail_err:
            stderr_raw += tail_err
        exit_code = -1

    duration_ms = max(0, int((time.monotonic() - started) * 1000))
    return _CommandStepOutcome(
        step_id=step_id,
        command_display=safe_context_text(display_command),
        working_dir=working_dir_label,
        exit_code=exit_code,
        passed=(exit_code == 0 and not timed_out),
        timed_out=timed_out,
        duration_ms=duration_ms,
        stdout=_truncate_stream(stdout_raw),
        stderr=_truncate_stream(stderr_raw),
    )


def _shell_argv(command_text: str) -> list[str]:
    if os.name == "posix":
        return ["/bin/sh", "-c", command_text]
    return ["cmd", "/c", command_text]


def _render_command_report(
    *,
    title: str,
    source_revision_id: str,
    commit_sha: str,
    passed: bool,
    outcomes: Sequence[_CommandStepOutcome],
    total_duration_ms: int,
    note: str | None = None,
) -> str:
    status_label = "通过" if passed else "失败"
    lines = [
        f"## {title}",
        "",
        f"- 结论：{status_label}",
        f"- 源码版本：`{source_revision_id}`（`{commit_sha[:12]}`）",
        f"- 执行命令数：{len(outcomes)}，通过：{sum(1 for item in outcomes if item.passed)}，耗时：{total_duration_ms} ms",
    ]
    if note:
        lines.append(f"- 说明：{note}")
    for idx, item in enumerate(outcomes, start=1):
        step_state = "超时失败" if item.timed_out else ("通过" if item.passed else f"失败（退出码 {item.exit_code}）")
        lines.extend([
            "",
            f"### {idx}. `{item.step_id}` — {step_state}（{item.duration_ms} ms）",
            "",
            f"命令：`{item.command_display}`（目录：`{item.working_dir}`）",
        ])
        if item.stdout.strip():
            lines.extend(["", "**标准输出**", "```text", item.stdout.rstrip(), "```"])
        if item.stderr.strip():
            lines.extend(["", "**标准错误**", "```text", item.stderr.rstrip(), "```"])
    return "\n".join(lines).strip() + "\n"


def _cleanup_temp_root(temp_root: Path) -> None:
    if not temp_root.exists():
        return
    for current, dirs, files in os.walk(temp_root, topdown=True):
        cur_path = Path(current)
        try:
            os.chmod(cur_path, 0o700)
        except OSError:
            pass
        for name in files:
            try:
                os.chmod(cur_path / name, 0o600)
            except OSError:
                pass
        for name in dirs:
            try:
                os.chmod(cur_path / name, 0o700)
            except OSError:
                pass
    shutil.rmtree(temp_root, ignore_errors=True)


def _execute_commands_mode(
    record: SourceVerificationView,
    commit_sha: str,
    files: Mapping[str, bytes],
    modes: Mapping[str, str],
    *,
    timeout_seconds: int = DEFAULT_COMMAND_TIMEOUT_SECONDS,
) -> tuple[bool, dict[str, Any], str, str | None]:
    started = time.monotonic()
    temp_root = Path(tempfile.mkdtemp(prefix="cloudhelm-srcver-"))
    try:
        source_dir = temp_root / "source"
        source_dir.mkdir(mode=0o700)
        _unpack_files_to_directory(source_dir, files, modes)
        env = _sanitized_subprocess_env(temp_root / "scratch")

        outcomes: list[_CommandStepOutcome] = []
        for idx, cmd in enumerate(record.commands, start=1):
            outcomes.append(_run_isolated_command(
                step_id=f"cmd-{idx}",
                argv=_shell_argv(cmd),
                display_command=cmd,
                cwd=source_dir,
                working_dir_label=".",
                env=env,
                timeout_seconds=timeout_seconds,
            ))
    finally:
        _cleanup_temp_root(temp_root)

    total_ms = max(0, int((time.monotonic() - started) * 1000))
    all_passed = all(item.passed for item in outcomes)
    any_timeout = any(item.timed_out for item in outcomes)
    error_code = None if all_passed else (
        "source_verification_command_timeout" if any_timeout else "source_verification_command_failed"
    )
    summary = {
        "mode": "commands",
        "total_commands": len(outcomes),
        "passed_commands": sum(1 for item in outcomes if item.passed),
        "failed_commands": sum(1 for item in outcomes if not item.passed),
        "duration_ms": total_ms,
        "commands": [item.to_dict() for item in outcomes],
    }
    markdown = _render_command_report(
        title="独立源码命令验证报告",
        source_revision_id=record.source_revision_id,
        commit_sha=commit_sha,
        passed=all_passed,
        outcomes=outcomes,
        total_duration_ms=total_ms,
    )
    return all_passed, summary, markdown, error_code


def _is_verified_source_build(connection, project_id: str, source_revision_id: str, build_operation_id: str) -> bool:
    try:
        _, build_record = read_build_intent(connection, build_operation_id)
    except BuildBoundaryError:
        return False
    if (
        build_record.project_id != project_id
        or build_record.source_kind != "source_revision"
        or build_record.task_id is not None
        or build_record.source_revision_id != source_revision_id
    ):
        return False
    bview = build_view(connection, build_record)
    return (
        bview.state == "succeeded"
        and bview.content_verified
        and bview.content is not None
        and bview.content.applicable
        and bview.execution is not None
        and bview.execution.applicable
    )


def _find_verified_build_for_revision(
    control_engine,
    record: SourceVerificationView,
    resolved,
    files: Mapping[str, bytes],
    build_args: Mapping[str, str],
) -> str | None:
    rev = resolved.record
    with UnitOfWork(control_engine) as uow:
        if record.build_operation_id is not None and _is_verified_source_build(
            uow.connection, record.project_id, rev.source_revision_id, record.build_operation_id,
        ):
            return record.build_operation_id

        try:
            definition = build_definition.definition_for_source_revision(
                files, platform="linux/amd64", build_args=dict(build_args) or None,
            )
        except WorkspaceFileError:
            definition = None

        if definition is not None:
            effective_args = {**definition.build_args, **dict(build_args)}
            fixed = BuildFixedInputs(
                source_kind="source_revision",
                source=BuildSourceSpec(
                    source_kind="source_revision",
                    repository_id=rev.repository_id,
                    source_revision_id=rev.source_revision_id,
                    commit_sha=rev.commit_sha,
                    subdirectory=rev.subdirectory,
                    tree_id=rev.tree_id,
                    file_manifest_digest=rev.file_manifest_digest,
                ),
                definition=definition,
                build_args=effective_args,
                variant_digest=compute_variant_digest(definition, effective_args),
                task_context=None,
            )
            reusable = find_reusable_build(
                uow.connection,
                record.project_id,
                source_revision_id=rev.source_revision_id,
                build_input_digest=build_digest(fixed),
            )
            if reusable is not None:
                return reusable.record.operation_id

        op_ids = uow.connection.scalars(
            select(build_runs.c.operation_id)
            .where(
                build_runs.c.project_id == record.project_id,
                build_runs.c.source_kind == "source_revision",
                build_runs.c.source_revision_id == rev.source_revision_id,
            )
            .order_by(build_runs.c.accepted_at.desc(), build_runs.c.operation_id.desc())
            .limit(16)
        ).all()
        for op_id in op_ids:
            if not _is_verified_source_build(uow.connection, record.project_id, rev.source_revision_id, op_id):
                continue
            _, build_rec = read_build_intent(uow.connection, op_id)
            if not build_args or dict(build_rec.fixed_inputs.build_args) == dict(build_args):
                return op_id
    return None


def _run_descriptor_commands(
    specs: Sequence[ProjectCommandSpec],
    files: Mapping[str, bytes],
    modes: Mapping[str, str],
    *,
    timeout_cap: int = DEFAULT_COMMAND_TIMEOUT_SECONDS,
) -> list[_CommandStepOutcome]:
    temp_root = Path(tempfile.mkdtemp(prefix="cloudhelm-srcacc-"))
    try:
        source_dir = temp_root / "source"
        source_dir.mkdir(mode=0o700)
        _unpack_files_to_directory(source_dir, files, modes)
        env = _sanitized_subprocess_env(temp_root / "scratch")

        outcomes: list[_CommandStepOutcome] = []
        for spec in specs:
            work_dir = _safe_working_dir(source_dir, spec.working_dir)
            outcomes.append(_run_isolated_command(
                step_id=spec.id,
                argv=list(spec.command),
                display_command=" ".join(spec.command),
                cwd=work_dir,
                working_dir_label=spec.working_dir,
                env=env,
                timeout_seconds=min(spec.timeout_seconds, timeout_cap),
            ))
        return outcomes
    finally:
        _cleanup_temp_root(temp_root)


def _execute_acceptance_mode(
    runtime,
    record: SourceVerificationView,
    resolved,
    files: Mapping[str, bytes],
    modes: Mapping[str, str],
    delivery_policy: DeliveryPolicy,
    *,
    timeout_seconds: int = DEFAULT_COMMAND_TIMEOUT_SECONDS,
) -> tuple[bool, dict[str, Any], str, str | None, str | None, tuple[str, ...], tuple[str, ...]]:
    started = time.monotonic()
    raw_descriptor = files.get(DESCRIPTOR_FILENAME)
    if raw_descriptor is None:
        raise TaskBoundaryError("project_descriptor_required", status_code=422)
    try:
        descriptor: ProjectDescriptor = parse_project_descriptor_bytes(raw_descriptor)
    except ValueError:
        raise TaskBoundaryError("workspace_project_descriptor_invalid", status_code=422) from None

    build_args = record.summary.get("build_args") if isinstance(record.summary.get("build_args"), Mapping) else {}
    verified_build_op_id = _find_verified_build_for_revision(
        runtime.control_engine, record, resolved, files, build_args,
    )
    acceptance = descriptor.acceptance

    if acceptance.mode == "http_checks":
        if verified_build_op_id is None:
            total_ms = max(0, int((time.monotonic() - started) * 1000))
            md = (
                "## 独立源码验收报告\n\n"
                "- 结论：失败\n"
                f"- 源码版本：`{record.source_revision_id}`\n"
                "- 原因：项目配置了 `acceptance.mode = http_checks`，但当前源码版本尚未完成已核验的容器镜像构建。\n"
            )
            return (
                False,
                {"mode": "acceptance", "acceptance_mode": "http_checks", "duration_ms": total_ms},
                md,
                "source_verification_build_required",
                None,
                (),
                (),
            )
        http_runner = getattr(runtime, "source_http_check_runner", None)
        if http_runner is not None:
            passed, req_checks, pass_checks, fail_checks, detail_md = http_runner(
                record, descriptor, verified_build_op_id,
            )
            total_ms = max(0, int((time.monotonic() - started) * 1000))
            summary = {
                "mode": "acceptance",
                "acceptance_mode": "http_checks",
                "build_operation_id": verified_build_op_id,
                "required_checks": list(req_checks),
                "passed_checks": list(pass_checks),
                "failed_checks": list(fail_checks),
                "duration_ms": total_ms,
            }
            return (
                bool(passed),
                summary,
                detail_md,
                None if passed else "source_verification_acceptance_failed",
                verified_build_op_id,
                tuple(req_checks),
                tuple(pass_checks),
            )
        hook_result = call_hook(
            "releases.run_source_http_checks",
            runtime,
            record,
            descriptor,
            verified_build_op_id,
            default=None,
        )
        if hook_result is not None:
            passed, req_checks, pass_checks, fail_checks, detail_md = hook_result
            total_ms = max(0, int((time.monotonic() - started) * 1000))
            summary = {
                "mode": "acceptance",
                "acceptance_mode": "http_checks",
                "build_operation_id": verified_build_op_id,
                "required_checks": list(req_checks),
                "passed_checks": list(pass_checks),
                "failed_checks": list(fail_checks),
                "duration_ms": total_ms,
            }
            return (
                bool(passed),
                summary,
                detail_md,
                None if passed else "source_verification_acceptance_failed",
                verified_build_op_id,
                tuple(req_checks),
                tuple(pass_checks),
            )
        total_ms = max(0, int((time.monotonic() - started) * 1000))
        md = (
            "## 独立源码验收报告\n\n"
            "- 结论：失败\n"
            f"- 源码版本：`{record.source_revision_id}`\n"
            f"- 关联构建：`{verified_build_op_id}`\n"
            "- 原因：当前运行环境未启用独立 HTTP 容器验收执行器，无法自动执行 `http_checks`。\n"
        )
        return (
            False,
            {
                "mode": "acceptance",
                "acceptance_mode": "http_checks",
                "build_operation_id": verified_build_op_id,
                "duration_ms": total_ms,
            },
            md,
            "source_verification_http_checks_unavailable",
            verified_build_op_id,
            (),
            (),
        )

    if acceptance.mode == "commands":
        outcomes = _run_descriptor_commands(
            acceptance.commands, files, modes, timeout_cap=timeout_seconds,
        )
        total_ms = max(0, int((time.monotonic() - started) * 1000))
        required_checks = tuple(spec.id for spec in acceptance.commands)
        passed_checks = tuple(item.step_id for item in outcomes if item.passed)
        failed_checks = tuple(item.step_id for item in outcomes if not item.passed)
        all_passed = not failed_checks and set(required_checks) <= set(passed_checks)
        any_timeout = any(item.timed_out for item in outcomes)
        error_code = None if all_passed else (
            "source_verification_command_timeout" if any_timeout else "source_verification_acceptance_failed"
        )
        note = (
            f"已关联构建 `{verified_build_op_id}`，通过后将自动登记独立源码验收记录。"
            if verified_build_op_id is not None
            else "未发现已核验的构建记录，已在隔离沙箱中直接执行 `acceptance.commands`。"
        )
        summary = {
            "mode": "acceptance",
            "acceptance_mode": "commands",
            "build_operation_id": verified_build_op_id,
            "required_checks": list(required_checks),
            "passed_checks": list(passed_checks),
            "failed_checks": list(failed_checks),
            "total_commands": len(outcomes),
            "passed_commands": len(passed_checks),
            "failed_commands": len(failed_checks),
            "duration_ms": total_ms,
            "commands": [item.to_dict() for item in outcomes],
        }
        markdown = _render_command_report(
            title="独立源码验收报告（commands）",
            source_revision_id=record.source_revision_id,
            commit_sha=resolved.record.commit_sha,
            passed=all_passed,
            outcomes=outcomes,
            total_duration_ms=total_ms,
            note=note,
        )
        return all_passed, summary, markdown, error_code, verified_build_op_id, required_checks, passed_checks

    # acceptance.mode == "none"
    local_tests = tuple(spec for spec in descriptor.test_commands() if spec.service is None)
    if local_tests:
        outcomes = _run_descriptor_commands(
            local_tests, files, modes, timeout_cap=timeout_seconds,
        )
        total_ms = max(0, int((time.monotonic() - started) * 1000))
        required_checks = tuple(spec.id for spec in local_tests)
        passed_checks = tuple(item.step_id for item in outcomes if item.passed)
        failed_checks = tuple(item.step_id for item in outcomes if not item.passed)
        all_passed = not failed_checks
        error_code = None if all_passed else "source_verification_acceptance_failed"
        summary = {
            "mode": "acceptance",
            "acceptance_mode": "none",
            "build_operation_id": verified_build_op_id,
            "required_checks": list(required_checks),
            "passed_checks": list(passed_checks),
            "failed_checks": list(failed_checks),
            "total_commands": len(outcomes),
            "passed_commands": len(passed_checks),
            "failed_commands": len(failed_checks),
            "duration_ms": total_ms,
            "commands": [item.to_dict() for item in outcomes],
        }
        markdown = _render_command_report(
            title="独立源码验收报告（开发测试命令）",
            source_revision_id=record.source_revision_id,
            commit_sha=resolved.record.commit_sha,
            passed=all_passed,
            outcomes=outcomes,
            total_duration_ms=total_ms,
            note="项目声明 `acceptance.mode = none`，已自动执行 `dev_environment.test_commands`。",
        )
        return all_passed, summary, markdown, error_code, verified_build_op_id, required_checks, passed_checks

    total_ms = max(0, int((time.monotonic() - started) * 1000))
    req_checks: tuple[str, ...] = ("source-integrity",) if delivery_policy.acceptance == "required" else ()
    summary = {
        "mode": "acceptance",
        "acceptance_mode": "none",
        "build_operation_id": verified_build_op_id,
        "required_checks": list(req_checks),
        "passed_checks": list(req_checks),
        "failed_checks": [],
        "duration_ms": total_ms,
    }
    markdown = (
        "## 独立源码验收报告\n\n"
        "- 结论：通过\n"
        f"- 源码版本：`{record.source_revision_id}`（`{resolved.record.commit_sha[:12]}`）\n"
        "- 说明：项目声明 `acceptance.mode = none`，已完成源码完整性与项目描述符校验。\n"
    )
    return True, summary, markdown, None, verified_build_op_id, req_checks, req_checks


def _wake_delivery_after_verification_in_uow(uow, client, record: SourceVerificationView) -> None:
    if client is None or record.delivery_id is None:
        return
    from modules.releases.requests import enqueue_delivery_advance_in_uow

    permission = source_permission_revision(uow, record.project_id, record.command_id)
    enqueue_delivery_advance_in_uow(
        uow,
        client,
        project_id=record.project_id,
        delivery_id=record.delivery_id,
        source_command_id=record.command_id,
        permission_revision=permission,
        action="delivery.advance_source",
        dedupe_key=make_bounded_dedupe_key("auto-after-srcver", record.delivery_id, record.verification_id),
        subject_kind="delivery",
        subject_id=record.delivery_id,
        trigger_kind="source_verification_passed",
        related_object_kind="source_verification",
        related_object_id=record.verification_id,
    )


def execute_source_verification(
    runtime,
    verification_id: str,
    *,
    command_timeout_seconds: int = DEFAULT_COMMAND_TIMEOUT_SECONDS,
) -> SourceVerificationView:
    """执行单条独立源码验证（commands / acceptance / ai_review），并在通过时按需写入验收记录并唤醒交付。"""
    with UnitOfWork(runtime.control_engine) as uow:
        record = read_source_verification_by_id(uow.connection, verification_id)
        if record is None:
            raise TaskBoundaryError("source_verification_not_found", status_code=404)
        if record.status in {"succeeded", "failed", "cancelled"}:
            return record
        actor = actor_for_command(uow, record.command_id)
        resolved = read_source_revision(uow.connection, record.project_id, record.source_revision_id)
        policy_raw = uow.connection.scalar(
            select(projects.c.delivery_policy).where(projects.c.project_id == record.project_id)
        )
        delivery_policy = DeliveryPolicy.model_validate(policy_raw or {})

    with UnitOfWork(runtime.engine) as uow:
        record = update_source_verification_in_uow(
            uow.connection,
            verification_id,
            status="running",
            event_type="release.source_verification_running",
        )

    try:
        files, modes = _load_revision_files(runtime, resolved)
        now = datetime.now(UTC)

        if record.mode == "commands":
            passed, summary, markdown, error_code = _execute_commands_mode(
                record, resolved.record.commit_sha, files, modes, timeout_seconds=command_timeout_seconds,
            )
            with UnitOfWork(runtime.engine) as uow:
                return update_source_verification_in_uow(
                    uow.connection,
                    verification_id,
                    status="succeeded" if passed else "failed",
                    summary=summary,
                    output_markdown=markdown,
                    error_code=error_code,
                    finished_at=now,
                    event_type=(
                        "release.source_verification_succeeded"
                        if passed else "release.source_verification_failed"
                    ),
                )

        if record.mode == "ai_review":
            model_config_id = record.summary.get("model_config_id")
            if not isinstance(model_config_id, str):
                model_config_id = None
            report_md, summary = run_ai_code_review(
                runtime.control_engine,
                project_id=record.project_id,
                source_revision_id=record.source_revision_id,
                commit_sha=resolved.record.commit_sha,
                branch=resolved.record.branch,
                files=files,
                focus_prompt=record.prompt,
                model_config_id=model_config_id,
                transport=getattr(runtime, "ai_review_transport", None),
            )
            with UnitOfWork(runtime.engine) as uow:
                return update_source_verification_in_uow(
                    uow.connection,
                    verification_id,
                    status="succeeded",
                    summary=summary,
                    output_markdown=report_md,
                    error_code=None,
                    finished_at=now,
                    event_type="release.source_verification_succeeded",
                )

        # mode == "acceptance"
        (
            passed,
            summary,
            markdown,
            error_code,
            verified_build_op_id,
            required_checks,
            passed_checks,
        ) = _execute_acceptance_mode(
            runtime,
            record,
            resolved,
            files,
            modes,
            delivery_policy,
            timeout_seconds=command_timeout_seconds,
        )
        with UnitOfWork(runtime.engine) as uow:
            acceptance_id: str | None = None
            if passed and verified_build_op_id is not None and required_checks:
                acc = record_source_acceptance(
                    uow,
                    actor,
                    record.project_id,
                    RecordSourceAcceptanceRequest(
                        source_revision_id=record.source_revision_id,
                        build_operation_id=verified_build_op_id,
                        status="passed",
                        required_checks=required_checks,
                        passed_checks=passed_checks,
                        failed_checks=(),
                        test_environment={"runner": "source_verification", "mode": "acceptance"},
                        summary=f"由独立源码验证 {verification_id} 自动执行并通过全部 {len(passed_checks)} 项检查。",
                    ),
                    idempotency_key=f"src-ver-acc-{verification_id}",
                )
                acceptance_id = acc.acceptance_id
                summary["acceptance_id"] = acceptance_id

            settled = update_source_verification_in_uow(
                uow.connection,
                verification_id,
                status="succeeded" if passed else "failed",
                build_operation_id=verified_build_op_id if verified_build_op_id is not None else record.build_operation_id,
                acceptance_id=acceptance_id,
                summary=summary,
                output_markdown=markdown,
                error_code=error_code,
                finished_at=now,
                event_type=(
                    "release.source_verification_succeeded"
                    if passed else "release.source_verification_failed"
                ),
            )
            if passed and settled.delivery_id is not None:
                _wake_delivery_after_verification_in_uow(uow, getattr(runtime, "client", None), settled)
            return settled

    except Exception as error:
        code = _classify_error_code(error)
        now = datetime.now(UTC)
        fail_md = (
            "## 独立源码验证失败\n\n"
            f"- 源码版本：`{record.source_revision_id}`\n"
            f"- 模式：`{record.mode}`\n"
            f"- 错误码：`{code}`\n"
        )
        if code == "model_config_required":
            fail_md += "- 说明：当前项目及全局均未配置可用模型，请先在「模型配置」中登记并启用模型后重试。\n"
        with UnitOfWork(runtime.engine) as uow:
            return update_source_verification_in_uow(
                uow.connection,
                verification_id,
                status="failed",
                summary={**dict(record.summary), "mode": record.mode, "error_code": code},
                output_markdown=fail_md,
                error_code=code,
                finished_at=now,
                event_type="release.source_verification_failed",
            )
