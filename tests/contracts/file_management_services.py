"""托管裸仓与任务工作区文件浏览、预览、在线读写、批量上传、打包下载与中间件边界单元测试。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import zipfile

import httpx
from pydantic import ValidationError

from modules.common.errors import TaskBoundaryError
from modules.common.git_objects import GitObjectStore, managed_repository_slot, read_commit_files
from modules.common.safe_paths import PrivateRoot
from modules.repositories.file_browser import (
    list_bare_tree,
    open_bare_raw,
    read_bare_file,
    stream_bare_archive,
)
from modules.repositories.file_writer import (
    apply_bare_change,
    init_bare_from_upload,
    unpack_uploaded_entries,
    upload_bare_files,
)
from modules.workspaces.file_browser import (
    list_workspace_dir,
    open_workspace_entry_raw,
    read_workspace_entry,
    stream_workspace_dir_archive,
)
from modules.workspaces.quick_edit import (
    _preflight_quick_edit_in_uow,
    apply_workspace_disk_edit,
    apply_workspace_disk_upload,
)
from modules.workspaces.workfiles import WorkfileStore
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import Principal
from packages.contracts.projects.files import RepoFileChangeRequest
from packages.contracts.projects.sources import make_source_revision_id
from packages.contracts.workspaces.candidates import CandidateFreezeSpec, workspace_runtime_scope_id
from packages.contracts.workspaces.files import WorkspaceQuickEditRequest
from packages.contracts.workspaces.git import (
    RegisteredGitSource,
    WorkspaceBinding,
    WorkspaceFile,
    WorkspaceReadSpec,
    content_digest,
)
from packages.contracts.workspaces.handoffs import WorkspaceHandoffRecord
from packages.contracts.workspaces.requests import (
    MAX_UPLOAD_BYTES,
    MutateWorkspaceFileRequest,
    WorkspaceMutationUpload,
)

_FIXTURE_ENV = {
    "PATH": "/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "HOME": "/nonexistent",
    "XDG_CONFIG_HOME": "/nonexistent",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_AUTHOR_NAME": "CloudHelm fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "CloudHelm fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_AUTHOR_DATE": "2026-10-15T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-10-15T00:00:00Z",
}

_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\x0bIDATx\x9cc``\x00\x00"
    b"\x00\x02\x00\x01\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _git(repo: Path, *args: str, data: bytes | None = None) -> str:
    res = subprocess.run(
        ["/usr/bin/git", f"--git-dir={repo}", *args],
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=_FIXTURE_ENV,
        cwd="/",
        timeout=10,
        check=True,
    )
    return res.stdout.decode("utf-8").strip()


def _build_tree(repo: Path, files: dict) -> str:
    entries = []
    ordered = sorted(
        files.items(),
        key=lambda item: (item[0] + ("/" if isinstance(item[1], dict) else "")).encode("utf-8"),
    )
    for name, value in ordered:
        if isinstance(value, dict):
            mode, oid = "40000", _build_tree(repo, value)
        else:
            mode, data = value
            oid = data if mode == "160000" else _git(repo, "hash-object", "-w", "--stdin", data=data)
        entries.append(mode.encode() + b" " + name.encode("utf-8") + b"\0" + bytes.fromhex(oid))
    return _git(repo, "hash-object", "--literally", "-t", "tree", "-w", "--stdin", data=b"".join(entries))


def _commit(repo: Path, tree: str, parent: str | None = None) -> str:
    args = ("commit-tree", tree, *(["-p", parent] if parent else []))
    return _git(repo, *args, data=b"initial fixture\n")


def _expect_error(call, expected_code: str, *, expected_status: int | None = None) -> TaskBoundaryError:
    try:
        call()
    except TaskBoundaryError as err:
        assert err.code == expected_code, f"expected {expected_code}, got {err.code} (status={err.status_code})"
        if expected_status is not None:
            assert err.status_code == expected_status, f"expected status {expected_status}, got {err.status_code}"
        return err
    raise AssertionError(f"expected TaskBoundaryError({expected_code}), but succeeded")


def _make_zip(items: list[tuple[str, bytes, int | None]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data, mode in items:
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if mode is not None:
                info.external_attr = mode << 16
            zf.writestr(info, data)
    return buf.getvalue()


def _make_targz(items: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in items:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def check_middleware_and_contracts() -> None:
    hub_requests = importlib.import_module("services.hub-api.requests")
    hub_app_mod = importlib.import_module("services.hub-api.app")
    routes_files = importlib.import_module("services.hub-api.routes_files")

    # 1. 白名单路径判定与大小上限
    upload_paths = (
        "/api/projects/proj-1/repositories/repo-1/files/upload",
        "/api/projects/proj-1/repositories/import-upload",
        "/api/workspaces/ws-1/files/upload",
    )
    edit_paths = (
        "/api/projects/proj-1/repositories/repo-1/changes",
        "/api/workspaces/ws-1/quick-edit",
        "/api/workspaces/ws-1/files",
    )
    normal_paths = (
        "/api/projects",
        "/api/projects/proj-1/repositories",
        "/api/tasks/task-1/workspaces",
        "/api/workspaces/ws-1/handoffs",
    )
    for p in upload_paths:
        assert hub_requests.is_file_upload_path(p), p
        assert not hub_requests.is_file_edit_path(p), p
        assert hub_requests.body_limit_for_path(p) == 128 * 1024 * 1024, p
    for p in edit_paths:
        assert hub_requests.is_file_edit_path(p), p
        assert not hub_requests.is_file_upload_path(p), p
        assert hub_requests.body_limit_for_path(p) == 2 * 1024 * 1024, p
    for p in normal_paths:
        assert not hub_requests.is_file_upload_path(p), p
        assert not hub_requests.is_file_edit_path(p), p
        assert hub_requests.body_limit_for_path(p) == 65_536, p

    # 2. MAX_UPLOAD_BYTES 放宽到 1 MiB
    assert MAX_UPLOAD_BYTES == 1_048_576
    big_text = "x" * (200 * 1024)
    big_bytes = big_text.encode("utf-8")
    digest = content_digest(big_bytes)
    ref = EngineeringRef(
        kind="input_set", object_id="in-1", revision="1", authority="hub",
        digest="sha256:" + "a" * 64, digest_algorithm="sha256",
    )
    mut = MutateWorkspaceFileRequest(
        expected_version=1, expected_control_revision=1, expected_input_validity_revision=1,
        input_set_ref=ref, expected_workspace_revision=1, expected_write_generation=1,
        action="write", path="src/big.txt", expected_manifest_digest="sha256:" + "b" * 64,
        expected_file=None,
        replacement=WorkspaceFile(path="src/big.txt", mode="100644", size_bytes=len(big_bytes), content_digest=digest),
    )
    uploaded = WorkspaceMutationUpload(request=mut, content_utf8=big_text)
    assert len(uploaded.content_utf8) == 200 * 1024

    # 3. 无 python-multipart 依赖的 multipart 解析器保真测试
    boundary = "----CloudHelmBoundary7MA4YWxk"
    mp_body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="target_dir"\r\n\r\n'
        "assets\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="files"; filename="logo.png"\r\n'
        "Content-Type: image/png\r\n\r\n"
    ).encode("utf-8") + _PNG_BYTES + (
        f"\r\n--{boundary}\r\n"
        "Content-Disposition: form-data; name=\"files\"; filename=\"note.txt\"; filename*=UTF-8''%E8%AF%B4%E6%98%8E.md\r\n\r\n"
        "# 中文文档\n"
        f"\r\n--{boundary}--\r\n"
    ).encode("utf-8")
    fields, parsed_files = routes_files.parse_multipart_body(f"multipart/form-data; boundary={boundary}", mp_body)
    assert fields["target_dir"] == ["assets"]
    assert parsed_files[0] == ("logo.png", _PNG_BYTES)
    assert parsed_files[1] == ("说明.md", "# 中文文档\n".encode("utf-8"))

    # 4. FastAPI 应用路由注册、OpenAPI 生成与 SafeHttpBoundary 中间件边界测试
    app = hub_app_mod.create_app()
    registered_paths = set(app.openapi()["paths"].keys())
    expected_routes = {
        "/api/projects/{project_id}/repositories/{source_id}/tree",
        "/api/projects/{project_id}/repositories/{source_id}/file",
        "/api/projects/{project_id}/repositories/{source_id}/raw",
        "/api/projects/{project_id}/repositories/{source_id}/archive",
        "/api/projects/{project_id}/repositories/{source_id}/changes",
        "/api/projects/{project_id}/repositories/{source_id}/files/upload",
        "/api/projects/{project_id}/repositories/import-upload",
        "/api/workspaces/{workspace_id}/tree",
        "/api/workspaces/{workspace_id}/file",
        "/api/workspaces/{workspace_id}/raw",
        "/api/workspaces/{workspace_id}/archive",
        "/api/workspaces/{workspace_id}/quick-edit",
        "/api/workspaces/{workspace_id}/files/upload",
    }
    assert expected_routes.issubset(registered_paths), expected_routes - registered_paths

    from fastapi import FastAPI
    hub_middleware = importlib.import_module("services.hub-api.middleware")
    hub_errors = importlib.import_module("services.hub-api.errors")
    probe_app = FastAPI()
    probe_app.add_middleware(hub_middleware.SafeHttpBoundary)
    hub_errors.install_error_handlers(probe_app)
    probe_app.include_router(routes_files.router)

    @probe_app.post("/api/projects")
    def _dummy_create_project():
        return {"ok": True}

    async def _probe_middleware() -> None:
        transport = httpx.ASGITransport(app=probe_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            # 普通接口拒绝 multipart/form-data -> 415 json_content_type_required
            r_norm_mp = await client.post(
                "/api/projects",
                content=mp_body,
                headers={"content-type": f"multipart/form-data; boundary={boundary}"},
            )
            assert r_norm_mp.status_code == 415 and r_norm_mp.json().get("code") == "json_content_type_required", (
                r_norm_mp.status_code, r_norm_mp.text,
            )

            # 普通接口超过 64 KiB JSON -> 413 request_body_too_large
            r_norm_big = await client.post(
                "/api/projects",
                content=b'{"x":"' + b"a" * 70_000 + b'"}',
                headers={"content-type": "application/json"},
            )
            assert r_norm_big.status_code == 413 and r_norm_big.json()["code"] == "request_body_too_large"

            # 上传接口拒绝 application/json -> 415 upload_content_type_required
            r_up_json = await client.post(
                "/api/workspaces/ws-1/files/upload",
                content=b"{}",
                headers={"content-type": "application/json"},
            )
            assert r_up_json.status_code == 415 and r_up_json.json()["code"] == "upload_content_type_required"

            # 上传接口放行 multipart/form-data 与 application/octet-stream（进入路由后在鉴权阶段返回 401）
            r_up_mp = await client.post(
                "/api/workspaces/ws-1/files/upload",
                content=mp_body,
                headers={"content-type": f"multipart/form-data; boundary={boundary}"},
            )
            assert r_up_mp.status_code == 401, r_up_mp.text

            r_up_bin = await client.post(
                "/api/projects/proj-1/repositories/import-upload?filename=archive.zip&extract_archive=true",
                content=b"PK\x05\x06" + b"\x00" * 18,
                headers={"content-type": "application/octet-stream"},
            )
            assert r_up_bin.status_code == 401, r_up_bin.text

            # 编辑接口放行 > 64 KiB 且 <= 2 MiB 的 JSON（进入路由后在鉴权阶段返回 401，不被 413 截断）
            r_edit_big = await client.post(
                "/api/workspaces/ws-1/quick-edit",
                content=b'{"action":"write","path":"a.txt","content_utf8":"' + b"a" * 100_000 + b'"}',
                headers={"content-type": "application/json"},
            )
            assert r_edit_big.status_code == 401, r_edit_big.text

            # 编辑接口超过 2 MiB -> 413
            r_edit_huge = await client.post(
                "/api/workspaces/ws-1/quick-edit",
                content=b'{"x":"' + b"a" * (2 * 1024 * 1024 + 100) + b'"}',
                headers={"content-type": "application/json"},
            )
            assert r_edit_huge.status_code == 413, r_edit_huge.text

    asyncio.run(_probe_middleware())


def check_bare_repository_services() -> None:
    with tempfile.TemporaryDirectory(prefix="ch-bare-files-") as tmp:
        root = Path(tmp)
        git_root = root / "git"
        git_root.mkdir(mode=0o700)

        source = RegisteredGitSource(
            project_id="proj-files",
            source_id="repo-mono",
            source_revision=1,
            kind="managed_bare",
            target_branch="refs/heads/main",
            source_prefix="apps/web",
            object_format="sha1",
            access_mode="read_write",
        )
        repo_dir = git_root / managed_repository_slot(source)
        subprocess.run(
            ["/usr/bin/git", "init", "--bare", "--initial-branch=main", "--template=", str(repo_dir)],
            env=_FIXTURE_ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=True,
        )
        repo_dir.chmod(0o700)

        sub_commit = _commit(repo_dir, _build_tree(repo_dir, {"lib.txt": ("100644", b"sub\n")}))
        big_text = ("line of text\n" * 95_000).encode("utf-8")  # > 1 MiB
        assert len(big_text) > 1_048_576
        files = {
            "README.md": ("100644", b"# Monorepo Root\n"),
            "apps": {
                "api": {"server.py": ("100644", b"print('api untouched')\n")},
                "web": {
                    "README.md": ("100644", b"# Web App\nline2\n"),
                    "src": {
                        "app.py": ("100644", b"def main():\n    return 42\n"),
                        "run.sh": ("100755", b"#!/bin/sh\necho ok\n"),
                        "link": ("120000", b"../README.md"),
                    },
                    "assets": {
                        "logo.png": ("100644", _PNG_BYTES),
                        "raw.bin": ("100644", b"\x00\x01\x02\xff\xfe"),
                    },
                    ".env": ("100644", b"DB_PASS=super_secret_prod_value\n"),
                    ".env.example": ("100644", b"DB_PASS=changeme\n"),
                    "leaked.txt": ("100644", b"api_key = 'sk-proj-abcdefghijklmnopqrstuvwxyz1234567890'\n"),
                    "large.log": ("100644", big_text),
                    "vendor": {"mod": ("160000", sub_commit)},
                },
            },
        }
        base_commit = _commit(repo_dir, _build_tree(repo_dir, files))
        _git(repo_dir, "update-ref", "refs/heads/main", base_commit)

        # 1. list_bare_tree（懒加载单目录 + source_prefix + is_sensitive）
        tree = list_bare_tree(git_root, source)
        assert tree.commit == base_commit and tree.ref == "refs/heads/main" and tree.root_path == ""
        by_name = {e.name: e for e in tree.entries}
        assert "README.md" in by_name and "src" in by_name and "assets" in by_name
        assert "apps" not in by_name and "api" not in by_name
        assert by_name[".env"].is_sensitive is True
        assert by_name[".env.example"].is_sensitive is False
        assert by_name["README.md"].size_bytes == len(b"# Web App\nline2\n")
        assert by_name["src"].kind == "directory" and by_name["src"].size_bytes is None

        sub_tree = list_bare_tree(git_root, source, path="src")
        sub_names = {e.name: e for e in sub_tree.entries}
        assert sub_names["app.py"].path == "src/app.py"
        assert sub_names["link"].kind == "symlink"

        # 2. read_bare_file 六类预览全覆盖
        md_view = read_bare_file(git_root, source, path="README.md")
        assert md_view.preview_kind == "markdown" and md_view.line_count == 2 and md_view.is_editable is True
        assert md_view.content_utf8 == "# Web App\nline2\n"

        txt_trunc = read_bare_file(git_root, source, path="src/app.py", max_bytes=10)
        assert txt_trunc.preview_kind == "text" and txt_trunc.truncated is True and txt_trunc.is_editable is False

        img_view = read_bare_file(git_root, source, path="assets/logo.png")
        assert img_view.preview_kind == "image" and img_view.content_utf8 is None and img_view.mime_type == "image/png"

        bin_view = read_bare_file(git_root, source, path="assets/raw.bin")
        assert bin_view.preview_kind == "binary" and bin_view.content_utf8 is None

        sens_view = read_bare_file(git_root, source, path=".env")
        assert sens_view.preview_kind == "sensitive" and sens_view.content_utf8 is None and sens_view.sha256 is None

        leak_view = read_bare_file(git_root, source, path="leaked.txt")
        assert leak_view.preview_kind == "sensitive" and leak_view.content_utf8 is None and leak_view.sha256 is None

        large_view = read_bare_file(git_root, source, path="large.log")
        assert large_view.preview_kind == "too_large" and large_view.truncated is True and large_view.content_utf8 is None

        # 3. open_bare_raw（图片正常返回 + 敏感路径 403 拦截）
        raw_img = open_bare_raw(git_root, source, path="assets/logo.png")
        assert raw_img.mime_type == "image/png" and raw_img.size_bytes == len(_PNG_BYTES)
        assert b"".join(raw_img.iter_chunks()) == _PNG_BYTES
        _expect_error(lambda: open_bare_raw(git_root, source, path=".env"), "workspace_code_secret_path", expected_status=403)

        # 4. stream_bare_archive（排除 .env / 软链 / 子模块）
        arc = stream_bare_archive(git_root, source)
        arc_bytes = b"".join(arc.iter_chunks())
        with zipfile.ZipFile(io.BytesIO(arc_bytes), "r") as zf:
            names = set(zf.namelist())
            assert "README.md" in names and "src/app.py" in names and "assets/logo.png" in names
            assert ".env" not in names and "src/link" not in names and "vendor/mod" not in names
            assert zf.read("assets/logo.png") == _PNG_BYTES

        # 5. apply_bare_change：write / mkdir / rename / delete / expected_commit 冲突 / source_prefix 兄弟保留
        out1 = apply_bare_change(
            git_root,
            source,
            RepoFileChangeRequest(
                action="write",
                path="src/new_mod.py",
                content_utf8="VALUE = 100\n",
                expected_commit=base_commit,
                commit_message="Add new_mod.py",
            ),
        )
        assert out1.previous_commit == base_commit and out1.commit != base_commit
        assert out1.changed_paths == ("src/new_mod.py",)

        # 校验保活引用与 source_prefix 外兄弟目录完整保留
        git_store = GitObjectStore(git_root)
        try:
            git_store.register_source(source)
            assert git_store.has_revision_ref(source, out1.source_revision_id, out1.commit)
            with git_store.integration_repository(source) as repo_fd:
                _, full_files = read_commit_files(repo_fd, out1.commit, "", time.monotonic() + 60)
                full_paths = {f.path for f in full_files}
                assert "README.md" in full_paths and "apps/api/server.py" in full_paths
                assert "apps/web/src/new_mod.py" in full_paths
        finally:
            git_store.close()

        # 旧 expected_commit -> 409 repository_commit_conflict
        _expect_error(
            lambda: apply_bare_change(
                git_root,
                source,
                RepoFileChangeRequest(
                    action="write", path="src/new_mod.py", content_utf8="VALUE = 2\n", expected_commit=base_commit,
                ),
            ),
            "repository_commit_conflict",
            expected_status=409,
        )

        # 敏感路径与高熵密钥内容拦截
        _expect_error(
            lambda: apply_bare_change(
                git_root, source, RepoFileChangeRequest(action="write", path=".env", content_utf8="A=1\n"),
            ),
            "workspace_code_secret_path",
            expected_status=403,
        )
        _expect_error(
            lambda: apply_bare_change(
                git_root,
                source,
                RepoFileChangeRequest(
                    action="write", path="src/cfg.py",
                    content_utf8="TOKEN = 'sk-proj-abcdefghijklmnopqrstuvwxyz1234567890'\n",
                ),
            ),
            "workspace_edit_secret_content",
            expected_status=403,
        )

        # mkdir -> rename 目录 -> delete 文件
        out_dir = apply_bare_change(git_root, source, RepoFileChangeRequest(action="mkdir", path="docs/guides"))
        assert out_dir.changed_paths == ("docs/guides/.gitkeep",)
        out_ren = apply_bare_change(
            git_root, source, RepoFileChangeRequest(action="rename", path="docs/guides", new_path="docs/manual"),
        )
        assert "docs/manual/.gitkeep" in out_ren.changed_paths
        out_del = apply_bare_change(git_root, source, RepoFileChangeRequest(action="delete", path="docs/manual"))
        assert out_del.changed_paths == ("docs/manual/.gitkeep",)

        # 6. upload_bare_files：批量多文件（含图片与文本）单次原子提交 + ZIP 解压跳过 .git/.env/软链
        up1 = upload_bare_files(
            git_root,
            source,
            [("img/icon.png", _PNG_BYTES), ("src/helper.py", b"def helper():\n    return True\n")],
            target_dir="uploads",
            expected_commit=out_del.commit,
        )
        assert up1.uploaded_paths == ("uploads/img/icon.png", "uploads/src/helper.py")
        assert up1.previous_commit == out_del.commit

        zip_payload = _make_zip([
            ("pkg/index.js", b"export const ok = true;\n", 0o100644),
            ("pkg/logo.png", _PNG_BYTES, 0o100644),
            (".git/config", b"[core]\n", 0o100644),
            (".env", b"SECRET=123\n", 0o100644),
            ("evil_link", b"/etc/passwd", 0o120777),
        ])
        up_zip = upload_bare_files(
            git_root, source, [("bundle.zip", zip_payload)], target_dir="bundle", extract_archive=True,
        )
        assert set(up_zip.uploaded_paths) == {"bundle/pkg/index.js", "bundle/pkg/logo.png"}
        assert ".git/config" in up_zip.skipped_paths
        assert "bundle/.env" in up_zip.skipped_paths
        assert "evil_link" in up_zip.skipped_paths

        # TAR.GZ 解压测试
        tgz_payload = _make_targz([("./sub/hello.txt", b"hello tgz\n")])
        up_tgz = upload_bare_files(
            git_root, source, [("pack.tar.gz", tgz_payload)], target_dir="tgz", extract_archive=True,
        )
        assert up_tgz.uploaded_paths == ("tgz/sub/hello.txt",)

        # Zip Slip 攻击拦截
        slip_zip = _make_zip([("../../etc/passwd", b"root:x:0:0\n", 0o100644)])
        _expect_error(
            lambda: upload_bare_files(git_root, source, [("slip.zip", slip_zip)], extract_archive=True),
            "upload_path_traversal_denied",
            expected_status=422,
        )
        _expect_error(
            lambda: unpack_uploaded_entries([("../escape.txt", b"boom")], extract_archive=False),
            "upload_path_traversal_denied",
            expected_status=422,
        )

        # Zip Bomb 拦截（以小上限验证单文件膨胀与总解压量膨胀）
        bomb_zip = _make_zip([("bomb.txt", b"A" * 200_000, 0o100644)])
        assert len(bomb_zip) < 5_000
        _expect_error(
            lambda: unpack_uploaded_entries(
                [("bomb.zip", bomb_zip)], extract_archive=True, max_single_bytes=10_000, max_total_bytes=20_000,
            ),
            "upload_file_too_large",
            expected_status=422,
        )
        total_bomb_zip = _make_zip([
            ("a.txt", b"A" * 8_000, 0o100644),
            ("b.txt", b"B" * 8_000, 0o100644),
            ("c.txt", b"C" * 8_000, 0o100644),
        ])
        assert len(total_bomb_zip) < 5_000
        _expect_error(
            lambda: unpack_uploaded_entries(
                [("total_bomb.zip", total_bomb_zip)], extract_archive=True, max_single_bytes=10_000, max_total_bytes=20_000,
            ),
            "upload_archive_limit_exceeded",
            expected_status=422,
        )

        # 显式非压缩包上传敏感文件 -> 403
        _expect_error(
            lambda: unpack_uploaded_entries([(".env", b"SECRET=1\n")], extract_archive=False),
            "workspace_code_secret_path",
            expected_status=403,
        )

        # 7. init_bare_from_upload 初始化全新裸仓
        fresh_source = RegisteredGitSource(
            project_id="proj-files",
            source_id="repo-fresh-upload",
            source_revision=1,
            kind="managed_bare",
            target_branch="refs/heads/develop",
            source_prefix="",
            object_format="sha1",
            access_mode="read_write",
        )
        init_zip = _make_zip([
            ("README.md", b"# Uploaded Project\n", 0o100644),
            ("src/main.py", b"print('uploaded')\n", 0o100644),
            ("logo.png", _PNG_BYTES, 0o100644),
        ])
        init_out = init_bare_from_upload(
            git_root,
            fresh_source,
            [("project.zip", init_zip)],
            extract_archive=True,
            display_name="Demo Upload",
        )
        assert init_out.branch == "refs/heads/develop"
        assert set(init_out.uploaded_paths) == {"README.md", "src/main.py", "logo.png"}
        fresh_tree = list_bare_tree(git_root, fresh_source)
        assert fresh_tree.commit == init_out.commit
        assert {e.name for e in fresh_tree.entries} == {"README.md", "src", "logo.png"}
        git_store2 = GitObjectStore(git_root)
        try:
            git_store2.register_source(fresh_source)
            rev_tree = git_store2.inspect_revision(fresh_source, init_out.source_revision_id, init_out.commit)
            assert {f.path for f in rev_tree.files} == {"README.md", "src/main.py", "logo.png"}
        finally:
            git_store2.close()


def check_workspace_file_services() -> None:
    with tempfile.TemporaryDirectory(prefix="ch-ws-files-") as tmp:
        root = Path(tmp)
        git_root, ws_root = root / "git", root / "workspaces"
        git_root.mkdir(mode=0o700)
        ws_root.mkdir(mode=0o700)

        source = RegisteredGitSource(
            project_id="proj-ws",
            source_id="repo-ws",
            source_revision=1,
            kind="managed_bare",
            target_branch="refs/heads/main",
            source_prefix="",
            object_format="sha1",
            access_mode="read_write",
        )
        init_out = init_bare_from_upload(
            git_root,
            source,
            [
                ("README.md", b"# Hello\n"),
                ("src/app.py", b"x = 1\n"),
                ("src/keep.py", b"y = 2\n"),
                ("logo.png", _PNG_BYTES),
            ],
        )
        binding = WorkspaceBinding(
            workspace_id="ws-file-test",
            project_id=source.project_id,
            task_id="task-file-test",
            work_item_id="wi-file-test",
            owner_user_id="user-1",
            source_id=source.source_id,
            source_revision=1,
            source_revision_id=init_out.source_revision_id,
            base_commit=init_out.commit,
            workspace_revision=1,
            write_generation=1,
        )
        git = GitObjectStore(git_root)
        try:
            git.register_source(source)
            store = WorkfileStore(ws_root, git, lambda _: binding)
            try:
                receipt = store.materialize(binding, "mat-op-1")
            finally:
                store.close()
        finally:
            git.close()

        spec = WorkspaceReadSpec(binding=binding, materialization_operation_id=receipt.operation_id)
        files_dir = ws_root / receipt.storage_id / "files"

        # 写入一个敏感文件与一个超大文本文件直接到工作区目录（模拟运行环境产生）
        (files_dir / ".env").write_bytes(b"SECRET=topsecret\n")
        (files_dir / "huge.txt").write_bytes(b"a" * (1_048_576 + 100))

        # 1. list_workspace_dir：无需 human_owned，检测 added/unmodified/modified/deleted
        root_tree = list_workspace_dir(ws_root, spec)
        root_map = {e.name: e for e in root_tree.entries}
        assert root_map["README.md"].change_status == "unmodified"
        assert root_map[".env"].is_sensitive is True and root_map[".env"].change_status == "added"
        assert root_map["huge.txt"].change_status == "added"

        # 2. read_workspace_entry / open_workspace_entry_raw / stream_workspace_dir_archive
        assert read_workspace_entry(ws_root, spec, path="README.md").preview_kind == "markdown"
        assert read_workspace_entry(ws_root, spec, path="logo.png").preview_kind == "image"
        assert read_workspace_entry(ws_root, spec, path=".env").preview_kind == "sensitive"
        assert read_workspace_entry(ws_root, spec, path=".env").content_utf8 is None
        huge_view = read_workspace_entry(ws_root, spec, path="huge.txt")
        assert huge_view.preview_kind == "too_large" and huge_view.truncated is True

        raw_logo = open_workspace_entry_raw(ws_root, spec, path="logo.png")
        assert raw_logo.mime_type == "image/png" and b"".join(raw_logo.iter_chunks()) == _PNG_BYTES
        _expect_error(
            lambda: open_workspace_entry_raw(ws_root, spec, path=".env"),
            "workspace_code_secret_path",
            expected_status=403,
        )

        # 3. apply_workspace_disk_edit：write（同长度修改也能被识别为 modified）/ mkdir / rename / delete
        apply_workspace_disk_edit(
            ws_root, spec, WorkspaceQuickEditRequest(action="write", path="src/app.py", content_utf8="x = 9\n"),
        )
        # 确保 mtime 新于 manifest.json（即使文件系统时间戳粒度粗）
        manifest_mtime_ns = (ws_root / receipt.storage_id / "manifest.json").stat().st_mtime_ns
        os.utime(files_dir / "src/app.py", ns=(manifest_mtime_ns + 1_000_000, manifest_mtime_ns + 1_000_000))

        apply_workspace_disk_edit(
            ws_root, spec, WorkspaceQuickEditRequest(action="delete", path="src/keep.py"),
        )
        apply_workspace_disk_edit(
            ws_root, spec, WorkspaceQuickEditRequest(action="mkdir", path="src/utils"),
        )
        apply_workspace_disk_edit(
            ws_root, spec, WorkspaceQuickEditRequest(action="write", path="src/utils/a.py", content_utf8="A = 1\n"),
        )
        apply_workspace_disk_edit(
            ws_root, spec, WorkspaceQuickEditRequest(action="rename", path="src/utils", new_path="src/helpers"),
        )

        src_tree = list_workspace_dir(ws_root, spec, path="src")
        src_map = {e.name: e for e in src_tree.entries}
        assert src_map["app.py"].change_status == "modified"
        assert src_map["keep.py"].change_status == "deleted"
        assert src_map["helpers"].kind == "directory" and src_map["helpers"].change_status == "added"

        # 4. 批量上传 300 个文件（> JOURNAL_LIMIT=256），确认单次原子落盘且无临时残留
        batch_files = [(f"bulk/file_{i:03d}.txt", f"item {i}\n".encode("utf-8")) for i in range(300)]
        batch_files.append(("bulk/logo.png", _PNG_BYTES))
        unpacked = apply_workspace_disk_upload(ws_root, spec, batch_files)
        assert len(unpacked.files) == 301
        assert (files_dir / "bulk/file_299.txt").read_text(encoding="utf-8") == "item 299\n"
        assert (files_dir / "bulk/logo.png").read_bytes() == _PNG_BYTES
        stored_entries = os.listdir(ws_root / receipt.storage_id)
        assert not any(name.startswith("stage-upload-") for name in stored_entries), stored_entries
        assert "file-operations" not in stored_entries

        # 5. ZIP 打包导出工作区：排除 .env，包含 bulk/logo.png
        ws_arc = stream_workspace_dir_archive(ws_root, spec)
        with zipfile.ZipFile(io.BytesIO(b"".join(ws_arc.iter_chunks())), "r") as zf:
            arc_names = set(zf.namelist())
            assert ".env" not in arc_names
            assert "README.md" in arc_names and "bulk/logo.png" in arc_names and "src/helpers/a.py" in arc_names


def check_workspace_quick_edit_concurrency_guards() -> None:
    """校验 Agent 运行中拦截、他人接管/交接中拦截、空闲快捷编辑放行与接管本人放行。"""
    binding = WorkspaceBinding(
        workspace_id="ws-guard-1",
        project_id="proj-1",
        task_id="task-1",
        work_item_id="wi-1",
        owner_user_id="user-1",
        source_id="repo-1",
        source_revision=1,
        source_revision_id="srev-" + "1" * 32,
        base_commit="a" * 40,
        workspace_revision=3,
        write_generation=3,
    )
    fake_files = SimpleNamespace(operation_id="mat-op-1")
    fake_record = SimpleNamespace(binding=binding, files=fake_files)
    fake_task = {
        "task_id": "task-1",
        "project_id": "proj-1",
        "state": "active",
        "version": 1,
        "cancel_requested_at": None,
        "ordinary_progress_closed": False,
    }
    fake_uow = MagicMock()
    fake_uow.connection.execute.return_value.mappings.return_value.one.return_value = {
        "run_requirements_json": {},
        "state": "running",
    }
    human_actor = SimpleNamespace(
        principal=Principal(kind="human", subject_id="user-1"),
        authentication_source="device_session",
    )
    agent_actor = SimpleNamespace(
        principal=Principal(kind="agent", subject_id="agent-1", delegator_id="user-1"),
        authentication_source="recorded_command",
    )

    def _make_handoff(state: str, user_id: str) -> WorkspaceHandoffRecord:
        spec = CandidateFreezeSpec(
            binding=binding,
            materialization_operation_id="mat-op-1",
            candidate_id="cand-1",
            expected_manifest_digest="sha256:" + "c" * 64,
            runtime_scope_id=workspace_runtime_scope_id(binding),
        )
        return WorkspaceHandoffRecord(
            handoff_id="hoff-1",
            workspace_id=binding.workspace_id,
            task_id=binding.task_id,
            human_user_id=user_id,
            reason="manual edit",
            state=state,
            takeover_spec=spec,
            created_at=datetime.now(UTC),
        )

    with (
        patch("modules.workspaces.quick_edit.lock_workspace_read", return_value=(fake_task, {})),
        patch("modules.workspaces.quick_edit.authorize_current", return_value=MagicMock()),
        patch("modules.workspaces.quick_edit.workspace_record", return_value=fake_record),
        patch("modules.workspaces.quick_edit.read_declaration", return_value=MagicMock()),
        patch("modules.workspaces.quick_edit.read_writable_policy", return_value=(("src/**",), ("acceptance/**",))),
        patch("modules.workspaces.quick_edit._has_pending_workspace_ops", return_value=False),
    ):
        # 1. 非 human / 非 device_session -> 403
        _expect_error(
            lambda: _preflight_quick_edit_in_uow(fake_uow, agent_actor, "ws-guard-1", expected_workspace_revision=None),
            "workspace_handoff_human_required",
            expected_status=403,
        )

        # 2. agent_owned 且 AgentRun 运行中 -> 409 workspace_agent_running
        with patch("modules.workspaces.quick_edit.active_handoff", return_value=None):
            _expect_error(
                lambda: _preflight_quick_edit_in_uow(
                    fake_uow, human_actor, "ws-guard-1",
                    expected_workspace_revision=3,
                    has_active_run_fn=lambda _c, _t: True,
                    has_pending_dev_ops_fn=lambda _c, _t, _w: False,
                ),
                "workspace_agent_running",
                expected_status=409,
            )

            # 3. agent_owned 且空闲 -> 放行并标记 mode="quick_edit"
            ctx, _, _ = _preflight_quick_edit_in_uow(
                fake_uow, human_actor, "ws-guard-1",
                expected_workspace_revision=3,
                has_active_run_fn=lambda _c, _t: False,
                has_pending_dev_ops_fn=lambda _c, _t, _w: False,
            )
            assert ctx.mode == "quick_edit"

            # 4. expected_workspace_revision 不匹配 -> 409 workspace_revision_conflict
            _expect_error(
                lambda: _preflight_quick_edit_in_uow(
                    fake_uow, human_actor, "ws-guard-1",
                    expected_workspace_revision=2,
                    has_active_run_fn=lambda _c, _t: False,
                    has_pending_dev_ops_fn=lambda _c, _t, _w: False,
                ),
                "workspace_revision_conflict",
                expected_status=409,
            )

        # 5. human_owned 且接管人为当前用户 -> mode="human_owned"
        with patch("modules.workspaces.quick_edit.active_handoff", return_value=_make_handoff("human_owned", "user-1")):
            ctx, _, _ = _preflight_quick_edit_in_uow(
                fake_uow, human_actor, "ws-guard-1",
                expected_workspace_revision=3,
                has_active_run_fn=lambda _c, _t: True,
                has_pending_dev_ops_fn=lambda _c, _t, _w: False,
            )
            assert ctx.mode == "human_owned"

        # 6. 被他人接管或处于 handoff_pending / return_pending -> 409 workspace_locked_by_handoff
        for state, owner in (("human_owned", "user-other"), ("handoff_pending", "user-1"), ("return_pending", "user-1")):
            with patch("modules.workspaces.quick_edit.active_handoff", return_value=_make_handoff(state, owner)):
                _expect_error(
                    lambda: _preflight_quick_edit_in_uow(
                        fake_uow, human_actor, "ws-guard-1",
                        expected_workspace_revision=3,
                        has_active_run_fn=lambda _c, _t: False,
                        has_pending_dev_ops_fn=lambda _c, _t, _w: False,
                    ),
                    "workspace_locked_by_handoff",
                    expected_status=409,
                )


def main() -> None:
    check_middleware_and_contracts()
    check_bare_repository_services()
    check_workspace_file_services()
    check_workspace_quick_edit_concurrency_guards()
    print(json.dumps({
        "status": "passed",
        "checks": [
            "middleware_and_contracts",
            "bare_repository_services",
            "workspace_file_services",
            "workspace_quick_edit_concurrency_guards",
        ],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
