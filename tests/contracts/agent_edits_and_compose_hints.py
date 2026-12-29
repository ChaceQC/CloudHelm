"""针对 Agent 文件创建/覆写、项目描述符提示、Compose 诊断与空白仓首轮骨架的单元测试。"""

from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import re
import tempfile

from modules.agent_runtime.code_editing import prepare_workspace_edit
from modules.agent_runtime.compose_tools import COMPOSE_SCHEMA_HINT, inspect_workspace_tool
from modules.agent_runtime.context import (
    MAX_PROMPT_BYTES,
    PRIMARY_AGENT_INSTRUCTIONS,
    SUBAGENT_WRITE_INSTRUCTIONS,
    ContextReadSpec,
    assemble_context,
)
from modules.agent_runtime.tool_errors import rejected_response
from modules.common.errors import WorkspaceFileError
from modules.common.safe_paths import PrivateRoot
from modules.compose.compose_compiler import validate_compose_source
from packages.contracts.agent.runtime import (
    ContextPackage,
    RunPolicy,
    RuntimeInput,
    RuntimeStartRequest,
)
from packages.contracts.agent.tool_protocol import (
    NAMED_FULL_TOOL_PROTOCOL_REVISION,
    NAMED_SUBAGENT_READONLY_TOOL_PROTOCOL_REVISION,
    NAMED_SUBAGENT_WRITE_TOOL_PROTOCOL_REVISION,
    NAMED_TOOL_PROTOCOLS,
)
from packages.contracts.agent.workspace_edits import WorkspaceCreateFile
from packages.contracts.agent.workspace_sandbox import ComposeValidate
from packages.contracts.common.references import EngineeringRef
from packages.contracts.projects.descriptor import (
    DESCRIPTOR_FILENAME,
    PROJECT_DESCRIPTOR_SCHEMA_HINT,
    parse_project_descriptor_bytes,
)
from packages.contracts.tasks.facts import (
    AcceptanceMetadata,
    MethodMetadata,
    RegisteredReference,
    RequirementMetadata,
)
from packages.contracts.tasks.work_items import WorkItemRunSpec
from packages.contracts.workspaces.git import RegisteredGitSource, WorkspaceBinding

DIGEST = "sha256:" + "a" * 64
COMMIT = "a" * 40


def _binding() -> WorkspaceBinding:
    return WorkspaceBinding(
        workspace_id="ws-unit-1",
        project_id="proj-unit",
        task_id="task-unit",
        work_item_id="wi-unit",
        owner_user_id="user-unit",
        source_id="src-unit",
        source_revision=1,
        source_revision_id="srev-" + "1" * 32,
        base_commit=COMMIT,
        workspace_revision=1,
        write_generation=1,
    )


def _expect_workspace_error(call, expected_code: str) -> WorkspaceFileError:
    try:
        call()
    except WorkspaceFileError as error:
        assert error.code == expected_code, f"expected {expected_code}, got {error.code} ({error.details})"
        return error
    raise AssertionError(f"expected WorkspaceFileError({expected_code}), but succeeded")


def check_workspace_create_and_overwrite() -> None:
    req_default = WorkspaceCreateFile(
        workspace_id="ws-unit-1",
        path="src/engine/core.js",
        content_utf8="export const ok = true;\n",
    )
    assert req_default.create_parents is True
    assert req_default.overwrite is False

    err_msg = rejected_response("workspace_file_already_exists")["message"]
    assert "workspace_apply_patch" in err_msg and "overwrite=true" in err_msg, err_msg

    binding = _binding()
    with tempfile.TemporaryDirectory(prefix="ch-code-edit-") as tmp:
        root = Path(tmp)
        ws = root / "ws"
        ws.mkdir(mode=0o700)
        (ws / "README.md").write_text("line1\nline2\n", encoding="utf-8")
        (ws / "bin.dat").write_bytes(b"\x89PNG\x00\x01\x02")
        (ws / "huge.txt").write_bytes(b"a" * (262144 + 10))
        (ws / "notes_existing.txt").write_text(
            "token = 'sk-proj-abcdefghijklmnopqrstuvwxyz1234567890'\n",
            encoding="utf-8",
        )
        (ws / "sub").mkdir(mode=0o755)
        (ws / "sub" / "child.txt").write_text("child\n", encoding="utf-8")

        storage = PrivateRoot(ws)
        try:
            with storage.shared() as files_fd:
                # 1. 默认 create_parents=True，缺父目录直接允许创建
                before, replacement, data, summary = prepare_workspace_edit(
                    files_fd, binding, "workspace.create_file", req_default,
                )
                assert before is None and replacement is not None and data == b"export const ok = true;\n"
                assert summary["lines_added"] == 1 and summary["lines_removed"] == 0 and summary["total_lines"] == 1

                # 2. 显式 create_parents=False 仍拒绝缺父目录
                err_parent = _expect_workspace_error(
                    lambda: prepare_workspace_edit(
                        files_fd,
                        binding,
                        "workspace.create_file",
                        WorkspaceCreateFile(
                            workspace_id="ws-unit-1",
                            path="src/engine/core.js",
                            content_utf8="export const ok = true;\n",
                            create_parents=False,
                        ),
                    ),
                    "storage_path_unavailable",
                )
                assert err_parent.details.get("missing_parent") == "src/engine", err_parent.details

                # 3. 写已有文件且 overwrite=False -> 拒绝并提示 apply_patch 与 overwrite=true
                err_exists = _expect_workspace_error(
                    lambda: prepare_workspace_edit(
                        files_fd,
                        binding,
                        "workspace.create_file",
                        WorkspaceCreateFile(
                            workspace_id="ws-unit-1",
                            path="README.md",
                            content_utf8="new content\n",
                        ),
                    ),
                    "workspace_file_already_exists",
                )
                hint = err_exists.details.get("hint", "")
                assert "workspace_apply_patch" in hint and "overwrite=true" in hint, err_exists.details

                # 4. overwrite=True 覆写已有普通文件 -> 准确计算 before/replacement 与行统计
                before, replacement, data, summary = prepare_workspace_edit(
                    files_fd,
                    binding,
                    "workspace.create_file",
                    WorkspaceCreateFile(
                        workspace_id="ws-unit-1",
                        path="README.md",
                        content_utf8="line1\nline2-updated\nline3\n",
                        overwrite=True,
                    ),
                )
                assert before is not None and before.path == "README.md"
                assert replacement is not None and replacement.content_digest != before.content_digest
                assert data == b"line1\nline2-updated\nline3\n"
                assert summary["before_file_digest"] == before.content_digest
                assert summary["after_file_digest"] == replacement.content_digest
                assert summary["lines_added"] == 2 and summary["lines_removed"] == 1 and summary["total_lines"] == 3

                # 5. overwrite=True 内容完全一致 -> workspace_edit_unchanged
                _expect_workspace_error(
                    lambda: prepare_workspace_edit(
                        files_fd,
                        binding,
                        "workspace.create_file",
                        WorkspaceCreateFile(
                            workspace_id="ws-unit-1",
                            path="README.md",
                            content_utf8="line1\nline2\n",
                            overwrite=True,
                        ),
                    ),
                    "workspace_edit_unchanged",
                )

                # 6. overwrite=True 拒绝二进制文件、超大文件、敏感路径、含密钥原文件/新内容、目录
                _expect_workspace_error(
                    lambda: prepare_workspace_edit(
                        files_fd,
                        binding,
                        "workspace.create_file",
                        WorkspaceCreateFile(
                            workspace_id="ws-unit-1",
                            path="bin.dat",
                            content_utf8="text\n",
                            overwrite=True,
                        ),
                    ),
                    "workspace_code_not_text",
                )
                _expect_workspace_error(
                    lambda: prepare_workspace_edit(
                        files_fd,
                        binding,
                        "workspace.create_file",
                        WorkspaceCreateFile(
                            workspace_id="ws-unit-1",
                            path="huge.txt",
                            content_utf8="small\n",
                            overwrite=True,
                        ),
                    ),
                    "workspace_code_file_too_large",
                )
                _expect_workspace_error(
                    lambda: prepare_workspace_edit(
                        files_fd,
                        binding,
                        "workspace.create_file",
                        WorkspaceCreateFile(
                            workspace_id="ws-unit-1",
                            path=".env",
                            content_utf8="A=1\n",
                            overwrite=True,
                        ),
                    ),
                    "workspace_code_secret_path",
                )
                err_existing_secret = _expect_workspace_error(
                    lambda: prepare_workspace_edit(
                        files_fd,
                        binding,
                        "workspace.create_file",
                        WorkspaceCreateFile(
                            workspace_id="ws-unit-1",
                            path="notes_existing.txt",
                            content_utf8="clean\n",
                            overwrite=True,
                        ),
                    ),
                    "workspace_edit_secret_content",
                )
                assert err_existing_secret.details.get("source") == "existing_file"

                err_new_secret = _expect_workspace_error(
                    lambda: prepare_workspace_edit(
                        files_fd,
                        binding,
                        "workspace.create_file",
                        WorkspaceCreateFile(
                            workspace_id="ws-unit-1",
                            path="README.md",
                            content_utf8="key = 'sk-proj-abcdefghijklmnopqrstuvwxyz1234567890'\n",
                            overwrite=True,
                        ),
                    ),
                    "workspace_edit_secret_content",
                )
                assert err_new_secret.details.get("source") == "new_content"

                _expect_workspace_error(
                    lambda: prepare_workspace_edit(
                        files_fd,
                        binding,
                        "workspace.create_file",
                        WorkspaceCreateFile(
                            workspace_id="ws-unit-1",
                            path="sub",
                            content_utf8="not a dir\n",
                            overwrite=True,
                        ),
                    ),
                    "workspace_path_conflict",
                )

            # 7. 目标工作区包含符号链接时严格拒绝
            outside = root / "outside.txt"
            outside.write_text("outside\n", encoding="utf-8")
            (ws / "link.txt").symlink_to(outside)
            with storage.shared() as files_fd:
                _expect_workspace_error(
                    lambda: prepare_workspace_edit(
                        files_fd,
                        binding,
                        "workspace.create_file",
                        WorkspaceCreateFile(
                            workspace_id="ws-unit-1",
                            path="link.txt",
                            content_utf8="hijack\n",
                            overwrite=True,
                        ),
                    ),
                    "storage_not_service_owned",
                )
        finally:
            storage.close()


def check_descriptor_hint_and_compose_diagnostics() -> None:
    # 1. PROJECT_DESCRIPTOR_SCHEMA_HINT 说明关键字段类型并含合法最小示例
    for token in ("ports:[int]", "project_kind", "compose_path", "services", "preview", "acceptance"):
        assert token in PROJECT_DESCRIPTOR_SCHEMA_HINT, f"missing {token}"
    example_line = PROJECT_DESCRIPTOR_SCHEMA_HINT.splitlines()[-1].strip()
    descriptor = parse_project_descriptor_bytes(example_line.encode("utf-8"))
    assert descriptor.project_kind == "static-web"
    assert descriptor.services["web"].ports == (80,)
    assert descriptor.preview.mode == "web_http" and descriptor.preview.container_port == 80
    assert descriptor.acceptance.mode == "none"

    # 端口映射字符串（"80:80"）与字符串 container_port（"80"）均应校验失败
    for mutator in (
        lambda d: d["services"]["web"].__setitem__("ports", ["80:80"]),
        lambda d: d["preview"].__setitem__("container_port", "80"),
    ):
        bad_payload = json.loads(example_line)
        mutator(bad_payload)
        try:
            parse_project_descriptor_bytes(json.dumps(bad_payload).encode("utf-8"))
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid port payload should fail validation: {bad_payload}")

    # 2. unknown_compose_field 按路径返回精准建议且保持错误码不变
    base_svc = """
name: demo
services:
  web:
    build: .
    ports:
      - "127.0.0.1:18080:80"
"""
    # 2a. x-cloudhelm 顶层错误字段（entry_service / services）
    for bad_key in ("entry_service: web", "services:\n    - web"):
        report = validate_compose_source(base_svc + f"x-cloudhelm:\n  contract: cloudhelm.compose-r3\n  {bad_key}\n")
        assert not report.valid
        diag = next(d for d in report.diagnostics if d.code == "unknown_compose_field")
        assert diag.path.startswith("$.x-cloudhelm.")
        assert "contract" in diag.suggestion and "workloads" in diag.suggestion, diag.suggestion
        assert "省略" in diag.suggestion, diag.suggestion
        assert "不再使用单数 service" not in diag.suggestion, diag.suggestion

    # 2b. x-cloudhelm 槽位内错误字段（parameters / secret_refs / config_files 使用单数 service）
    slot_cases = (
        """
name: demo
services:
  web:
    build: .
    environment:
      LOG_LEVEL: "${LOG_LEVEL}"
x-cloudhelm:
  contract: cloudhelm.compose-r3
  parameters:
    LOG_LEVEL:
      service: web
      kind: string
""",
        """
name: demo
services:
  web:
    build: .
    environment:
      API_KEY: "${API_KEY}"
x-cloudhelm:
  contract: cloudhelm.compose-r3
  secret_refs:
    API_KEY:
      service: web
      kind: env
""",
        """
name: demo
services:
  web:
    build: .
x-cloudhelm:
  contract: cloudhelm.compose-r3
  config_files:
    app_conf:
      service: web
      target: /etc/app/app.conf
""",
    )
    for yaml_text in slot_cases:
        report = validate_compose_source(yaml_text)
        assert not report.valid
        diag = next(d for d in report.diagnostics if d.code == "unknown_compose_field")
        assert "services:" in diag.suggestion and "不使用单数 service" in diag.suggestion, diag

    # 2c. 顶层未知字段 $.version
    report_root = validate_compose_source("version: '3.9'\n" + base_svc)
    assert not report_root.valid
    diag_root = next(d for d in report_root.diagnostics if d.code == "unknown_compose_field")
    assert diag_root.path == "$.version"
    assert "name, services, networks, volumes, configs, secrets, x-cloudhelm" in diag_root.suggestion

    # 2d. 服务级未知字段 $.services.web.container_name
    report_svc = validate_compose_source(
        """
name: demo
services:
  web:
    build: .
    container_name: my-web
    ports:
      - "127.0.0.1:18080:80"
"""
    )
    assert not report_svc.valid
    diag_svc = next(d for d in report_svc.diagnostics if d.code == "unknown_compose_field")
    assert diag_svc.path == "$.services.web.container_name"
    assert "container_name" in diag_svc.suggestion and "build" in diag_svc.suggestion and "image" in diag_svc.suggestion

    # 3. inspect_workspace_tool 在 compose.validate 失败时附带 compose_schema_hint，成功时不附带
    binding = _binding()
    with tempfile.TemporaryDirectory(prefix="ch-compose-tool-") as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir(mode=0o700)
        storage = PrivateRoot(ws)
        try:
            # 缺少 cloudhelm.project.json -> 返回 project_descriptor_required + PROJECT_DESCRIPTOR_SCHEMA_HINT
            with storage.shared() as files_fd:
                missing_res = inspect_workspace_tool(
                    files_fd, binding, "compose.validate", ComposeValidate(workspace_id="ws-unit-1"),
                )
            assert missing_res["status"] == "rejected" and missing_res["code"] == "project_descriptor_required"
            assert missing_res["schema_hint"] == PROJECT_DESCRIPTOR_SCHEMA_HINT

            (ws / DESCRIPTOR_FILENAME).write_text(example_line, encoding="utf-8")
            (ws / "compose.yaml").write_text(
                "name: demo\nservices:\n  web:\n    build: .\n    image: nginx:alpine\n",
                encoding="utf-8",
            )
            with storage.shared() as files_fd:
                invalid_res = inspect_workspace_tool(
                    files_fd, binding, "compose.validate", ComposeValidate(workspace_id="ws-unit-1"),
                )
            assert invalid_res["report"]["valid"] is False
            assert invalid_res.get("compose_schema_hint") == COMPOSE_SCHEMA_HINT
            for token in ("name", "build", "image", "127.0.0.1:<host>:<container>", "x-cloudhelm", "省略"):
                assert token in invalid_res["compose_schema_hint"], token

            (ws / "compose.yaml").write_text(
                "name: demo\nservices:\n  web:\n    build:\n      context: .\n      dockerfile: Dockerfile\n"
                "    ports:\n      - '127.0.0.1:18080:80'\n    restart: unless-stopped\n",
                encoding="utf-8",
            )
            with storage.shared() as files_fd:
                valid_res = inspect_workspace_tool(
                    files_fd, binding, "compose.validate", ComposeValidate(workspace_id="ws-unit-1"),
                )
            assert valid_res["report"]["valid"] is True, valid_res
            assert "compose_schema_hint" not in valid_res
        finally:
            storage.close()


def _make_context_spec(role: str) -> ContextReadSpec:
    def _ref(kind: str, object_id: str | None = None, revision: str = "1") -> EngineeringRef:
        return EngineeringRef(
            kind=kind, object_id=object_id or kind, revision=revision, authority="hub",
            digest=DIGEST, digest_algorithm="sha256",
        )

    protocol_by_role = {
        "developer": NAMED_FULL_TOOL_PROTOCOL_REVISION,
        "subagent_write": NAMED_SUBAGENT_WRITE_TOOL_PROTOCOL_REVISION,
        "subagent_readonly": NAMED_SUBAGENT_READONLY_TOOL_PROTOCOL_REVISION,
    }
    proto = protocol_by_role[role]
    tool_names = tuple(tool.action for tool in NAMED_TOOL_PROTOCOLS[proto])
    binding = _binding()
    source = RegisteredGitSource(
        project_id="proj-unit",
        source_id="src-unit",
        source_revision=1,
        kind="managed_bare",
        target_branch="refs/heads/main",
        object_format="sha1",
        access_mode="read_write",
    )
    input_set_ref = _ref("input_set")
    context_ref = _ref("context", "ctx-unit", "1")
    history_ref = _ref("history", "sess-unit", "0")
    method_ref = _ref("method")
    req_ref = _ref("requirement")
    acc_ref = _ref("acceptance_assets")
    src_ref = _ref("source", "src-unit", COMMIT)
    start_req = RuntimeStartRequest(
        runtime_input=RuntimeInput(
            task_id="task-unit",
            session_id="sess-unit",
            run_id="run-unit",
            expected_session_version=0,
            expected_task_control_revision=1,
            expected_input_validity_revision=1,
            context_package=context_ref,
            input_set=input_set_ref,
            committed_history=history_ref,
        ),
        policy=RunPolicy(
            model_config_id="cfg-unit",
            model_config_revision="1",
            model_name="offline",
            epoch_id="ep-unit",
            role=role,
            tool_protocol_revision=proto,
            max_output_tokens=4096,
        ),
        context=ContextPackage(
            context_id="ctx-unit",
            context_revision="1",
            run_id="run-unit",
            input_set_ref=input_set_ref,
            work_item_id="wi-unit",
            work_item_revision=1,
            requirement_ref=req_ref,
            acceptance_assets_ref=acc_ref,
            source_ref=src_ref,
            baseline_commit=COMMIT,
            starting_history_ref=history_ref,
            tool_names=tool_names,
            permission_revision=1,
            permission_scopes=("workspace.write",),
            budget_limit=Decimal("5"),
            budget_currency="USD",
            work_item_spec=WorkItemRunSpec(
                goal="从空白仓库搭建静态 Web 应用",
                acceptance_method_ref=method_ref,
                required_check_ids=("check-unit",),
                writable_globs=("**/*",) if role != "subagent_readonly" else (),
                workspace=binding if role != "subagent_readonly" else None,
            ),
        ),
    )

    def _reg(ref: EngineeringRef, metadata) -> RegisteredReference:
        return RegisteredReference(
            project_id="proj-unit",
            registration_id=f"reg-{ref.kind}",
            source_id="src-fact",
            source_record_id=f"rec-{ref.kind}",
            reference=ref,
            metadata=metadata,
            observed_at_utc="2026-12-29T00:00:00Z",
        )

    return ContextReadSpec(
        request=start_req,
        task_goal="从空白仓库搭建静态 Web 应用",
        work_item_goal="从空白仓库搭建静态 Web 应用",
        work_item_state="active",
        requirement=_reg(req_ref, RequirementMetadata(statement="构建可运行并可部署的网页应用")),
        acceptance=_reg(
            acc_ref,
            AcceptanceMetadata(required_check_ids=("check-unit",), method_ref=method_ref, acceptance_mode="none"),
        ),
        method=_reg(method_ref, MethodMetadata(description="静态核对与构建")),
        documents=(),
        workspace=binding if role != "subagent_readonly" else None,
        handoff=None,
        source=source,
        candidate=None,
        build_inputs=None,
        verification=None,
        review=None,
        rework=None,
    )


def check_context_instructions_and_blank_repo_skeleton() -> None:
    # 1. 系统指令规则校验
    for instr in (PRIMARY_AGENT_INSTRUCTIONS, SUBAGENT_WRITE_INSTRUCTIONS):
        for token in (
            "workspace_create_file",
            "自动建父目录",
            "workspace_apply_patch",
            "overwrite=true",
            "workspace_delete_file",
            "project-descriptor-r2",
            "services.<name>.ports",
            "cloudhelm.compose-r3",
            "127.0.0.1:<host>:<container>",
            "x-cloudhelm",
        ):
            assert token in instr, f"instruction missing {token}"
        assert "Do not" not in instr and "You are running" not in instr

    # 2. 空白仓（无 cloudhelm.project.json）-> developer 与 subagent_write 附带合规最小骨架；readonly 不附带
    blank_loader = lambda _src, _commit, _reads: {"paths": [{"path": "README.md", "digest": DIGEST}], "documents": []}

    for role in ("developer", "subagent_write"):
        payload, initial_prompt, instructions = assemble_context(
            _make_context_spec(role), blank_loader, None, None,
        )
        assert payload["project_descriptor"]["status"] == "missing"
        assert "项目配置最小骨架参考" in initial_prompt
        assert initial_prompt.startswith("# ")
        assert "task-unit" not in instructions

        # 校验骨架内嵌 JSON 与 YAML 真实通过解析器与 Compose 校验器
        json_match = re.search(r"```json\n(.*?)\n```", initial_prompt, re.DOTALL)
        yaml_match = re.search(r"```yaml\n(.*?)\n```", initial_prompt, re.DOTALL)
        assert json_match is not None and yaml_match is not None
        desc = parse_project_descriptor_bytes(json_match.group(1).encode("utf-8"))
        report = validate_compose_source(yaml_match.group(1), allow_build=True, descriptor=desc)
        assert report.valid is True, report.diagnostics

    _, readonly_prompt, _ = assemble_context(
        _make_context_spec("subagent_readonly"), blank_loader, None, None,
    )
    assert "项目配置最小骨架参考" not in readonly_prompt

    # 3. 已有 cloudhelm.project.json 的项目 -> 不附加骨架参考
    example_json = PROJECT_DESCRIPTOR_SCHEMA_HINT.splitlines()[-1].strip()
    configured_loader = lambda _src, _commit, _reads: {
        "paths": [{"path": DESCRIPTOR_FILENAME, "digest": DIGEST}],
        "documents": [{"path": DESCRIPTOR_FILENAME, "start_line": 1, "truncated": False, "content": example_json}],
    }
    payload_cfg, prompt_cfg, _ = assemble_context(
        _make_context_spec("developer"), configured_loader, None, None,
    )
    assert payload_cfg["project_descriptor"]["configured"] is True
    assert "项目配置最小骨架参考" not in prompt_cfg

    # 4. 接近 MAX_PROMPT_BYTES 预算边界时，自动省略骨架不触发 agent_context_limit_exceeded
    filler_docs = [
        {"path": f"docs/chunk_{idx:02d}.txt", "purpose": "source", "content": "x" * 2900}
        for idx in range(22)
    ]
    probe_loader = lambda _src, _commit, _reads: {
        "paths": [{"path": DESCRIPTOR_FILENAME, "digest": DIGEST}],
        "documents": [
            {
                "path": DESCRIPTOR_FILENAME,
                "purpose": "repository_rules",
                "start_line": 1,
                "truncated": False,
                "content": example_json,
            },
            *filler_docs,
        ],
    }
    _, probe_prompt, _ = assemble_context(_make_context_spec("developer"), probe_loader, None, None)
    tail_len = MAX_PROMPT_BYTES - len(probe_prompt.encode("utf-8")) - 200
    assert 100 < tail_len < 2900, tail_len
    tight_docs = [*filler_docs, {"path": "docs/tail.txt", "purpose": "source", "content": "y" * tail_len}]
    tight_loader = lambda _src, _commit, _reads: {
        "paths": [{"path": "README.md", "digest": DIGEST}],
        "documents": tight_docs,
    }
    _, tight_prompt, _ = assemble_context(_make_context_spec("developer"), tight_loader, None, None)
    assert len(tight_prompt.encode("utf-8")) <= MAX_PROMPT_BYTES
    assert "项目配置最小骨架参考" not in tight_prompt


def main() -> None:
    check_workspace_create_and_overwrite()
    check_descriptor_hint_and_compose_diagnostics()
    check_context_instructions_and_blank_repo_skeleton()
    print(json.dumps({
        "status": "passed",
        "checks": [
            "workspace_create_and_overwrite",
            "descriptor_hint_and_compose_diagnostics",
            "context_instructions_and_blank_repo_skeleton",
        ],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
