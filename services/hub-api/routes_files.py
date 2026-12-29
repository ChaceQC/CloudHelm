"""项目托管裸仓与任务工作区的文件浏览、预览、原始流下载、打包导出、在线编辑与批量上传路由。"""

from __future__ import annotations

import json
import re
from typing import Annotated
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from modules.identity.actors import AuthenticatedActor
from modules.repositories.file_browser import RawFileStream
from modules.workspaces.file_browser import (
    list_workspace_tree,
    open_workspace_raw,
    read_workspace_file,
    stream_workspace_archive,
)
from modules.workspaces.quick_edit import (
    apply_workspace_quick_edit,
    upload_workspace_files,
)
from packages.contracts.common.primitives import Identifier
from packages.contracts.projects.files import (
    FileContentView,
    FileTreeView,
    FileUploadResult,
    RepoFileChangeRequest,
    RepoFileChangeResult,
)
from packages.contracts.workspaces.files import (
    WorkspaceQuickEditRequest,
    WorkspaceQuickEditResult,
)
from .auth import control_actor, get_runtime, normal_actor
from .errors import ApiRequestError
from .requests import MAX_FILE_EDIT_BODY_BYTES, MAX_FILE_UPLOAD_BODY_BYTES, strict_body

router = APIRouter(prefix="/api", tags=["files"])
NormalActor = Annotated[AuthenticatedActor, Depends(normal_actor)]
ControlActor = Annotated[AuthenticatedActor, Depends(control_actor)]
OptionalIdempotencyKey = Annotated[
    str | None,
    Header(alias="Idempotency-Key", min_length=1, max_length=160),
]

_BOUNDARY_RE = re.compile(r'boundary=(?:"([^"]+)"|([^\s;]+))', re.IGNORECASE)
_PARAM_RE = re.compile(r';\s*([a-zA-Z0-9_-]+\*?)\s*=\s*(?:"((?:\\.|[^"])*)"|([^\s;]+))')
_MAX_MULTIPART_PARTS = 5200


def _content_disposition(disposition: str, filename: str) -> str:
    leaf = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    ascii_fallback = "".join(
        ch if 32 <= ord(ch) < 127 and ch not in {'"', "\\", ";"} else "_"
        for ch in leaf
    ).strip() or "download"
    encoded = quote(leaf, safe="")
    return f'{disposition}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


def _streaming_raw_response(
    raw_stream: RawFileStream,
    *,
    disposition: str = "inline",
    sandbox_csp: bool = True,
) -> StreamingResponse:
    headers = {
        "Content-Length": str(raw_stream.size_bytes),
        "Content-Disposition": _content_disposition(disposition, raw_stream.filename),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    if sandbox_csp:
        headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return StreamingResponse(
        raw_stream.iter_chunks(),
        media_type=raw_stream.mime_type,
        headers=headers,
    )


def _parse_bool(value: str | bool | None, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    lowered = value.strip().casefold()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off", ""}:
        return False
    raise ApiRequestError("request_schema_invalid", 422)


def _parse_optional_int(value: str | int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    text = str(value).strip()
    if not text:
        return None
    if not text.isdigit():
        raise ApiRequestError("request_schema_invalid", 422)
    return int(text)


def _parse_disposition_params(header_value: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for match in _PARAM_RE.finditer(header_value):
        key = match.group(1).casefold()
        if match.group(2) is not None:
            val = match.group(2).replace('\\"', '"').replace("\\\\", "\\")
        else:
            val = match.group(3) or ""
        params[key] = val
    if "filename*" in params:
        raw_ext = params["filename*"]
        if "''" in raw_ext:
            charset, _, encoded = raw_ext.partition("''")
            if charset.casefold() in {"utf-8", "utf8", ""}:
                params["filename"] = unquote(encoded)
    return params


def parse_multipart_body(
    content_type: str, body: bytes,
) -> tuple[dict[str, list[str]], list[tuple[str, bytes]]]:
    """零第三方依赖的 RFC 7578 multipart/form-data 解析器，严格保真任意二进制载荷。"""
    match = _BOUNDARY_RE.search(content_type)
    if match is None:
        raise ApiRequestError("request_headers_invalid", 400)
    boundary = (match.group(1) or match.group(2) or "").strip()
    if not boundary or len(boundary) > 200:
        raise ApiRequestError("request_headers_invalid", 400)
    delimiter = b"--" + boundary.encode("latin-1")

    pos = body.find(delimiter)
    if pos == -1:
        raise ApiRequestError("request_schema_invalid", 422)
    pos += len(delimiter)

    fields: dict[str, list[str]] = {}
    files: list[tuple[str, bytes]] = []
    part_count = 0

    while pos < len(body):
        if body[pos:pos + 2] == b"--":
            break
        if body[pos:pos + 2] == b"\r\n":
            pos += 2
        elif body[pos:pos + 1] == b"\n":
            pos += 1
        else:
            raise ApiRequestError("request_schema_invalid", 422)

        next_crlf = body.find(b"\r\n" + delimiter, pos)
        next_lf = body.find(b"\n" + delimiter, pos)
        if next_crlf != -1 and (next_lf == -1 or next_crlf <= next_lf):
            part_end = next_crlf
            next_pos = next_crlf + 2 + len(delimiter)
        elif next_lf != -1:
            part_end = next_lf
            next_pos = next_lf + 1 + len(delimiter)
        else:
            raise ApiRequestError("request_schema_invalid", 422)

        part_count += 1
        if part_count > _MAX_MULTIPART_PARTS:
            raise ApiRequestError("upload_file_count_exceeded", 422)

        part = body[pos:part_end]
        pos = next_pos

        sep_idx = part.find(b"\r\n\r\n")
        sep_len = 4
        if sep_idx == -1:
            sep_idx = part.find(b"\n\n")
            sep_len = 2
        if sep_idx == -1:
            raise ApiRequestError("request_schema_invalid", 422)

        raw_headers = part[:sep_idx].decode("utf-8", errors="replace")
        payload = part[sep_idx + sep_len:]
        disposition_header = ""
        for line in raw_headers.splitlines():
            name, sep, value = line.partition(":")
            if sep and name.strip().casefold() == "content-disposition":
                disposition_header = value.strip()
                break
        if not disposition_header:
            continue
        params = _parse_disposition_params(disposition_header)
        field_name = params.get("name", "")
        if "filename" in params:
            files.append((params["filename"], payload))
        elif field_name:
            if len(payload) > 1024 * 1024:
                raise ApiRequestError("request_schema_invalid", 422)
            try:
                fields.setdefault(field_name, []).append(payload.decode("utf-8"))
            except UnicodeDecodeError:
                raise ApiRequestError("utf8_required", 415) from None

    # 支持前端通过 paths 表单字段传递与 files 一一对应的完整相对路径（保留目录层级）。
    if "paths" in fields and files:
        raw_paths = fields["paths"]
        if len(raw_paths) == 1 and raw_paths[0].strip().startswith("["):
            try:
                parsed = json.loads(raw_paths[0])
            except ValueError:
                raise ApiRequestError("request_schema_invalid", 422) from None
            if not isinstance(parsed, list) or len(parsed) != len(files) or not all(isinstance(p, str) for p in parsed):
                raise ApiRequestError("request_schema_invalid", 422)
            files = [(path, data) for path, (_, data) in zip(parsed, files)]
        elif len(raw_paths) == len(files):
            files = [(path, data) for path, (_, data) in zip(raw_paths, files)]

    return fields, files


async def _read_upload_request(
    request: Request,
) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
    content_type = request.headers.get("content-type", "")
    media_type = content_type.split(";", 1)[0].strip().casefold()

    body = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        body.extend(chunk)
        if len(body) > MAX_FILE_UPLOAD_BODY_BYTES:
            raise ApiRequestError("request_body_too_large", 413)
    raw = bytes(body)

    if media_type == "multipart/form-data":
        field_lists, files = parse_multipart_body(content_type, raw)
        meta = {key: vals[-1] for key, vals in field_lists.items() if vals}
        for key, value in request.query_params.items():
            meta.setdefault(key, value)
        return meta, files

    if media_type == "application/octet-stream":
        meta = dict(request.query_params)
        filename = (
            meta.get("filename")
            or meta.get("path")
            or request.headers.get("x-upload-filename")
            or ""
        ).strip()
        extract = _parse_bool(meta.get("extract_archive"), False)
        if not filename:
            if extract:
                filename = "archive.zip"
            else:
                raise ApiRequestError("request_schema_invalid", 422)
        return meta, [(filename, raw)]

    raise ApiRequestError("upload_content_type_required", 415)


# --- 项目托管裸仓文件路由 ---


@router.post(
    "/projects/{project_id}/repositories/import-upload",
    response_model=FileUploadResult,
    status_code=201,
    name="repositories.files.import_upload",
)
async def import_repository_from_upload(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    idempotency_key: OptionalIdempotencyKey = None,
):
    meta, files = await _read_upload_request(request)
    extract_archive = _parse_bool(meta.get("extract_archive"), False)
    target_dir = meta.get("target_dir", "")
    display_name = meta.get("display_name")
    default_branch = meta.get("default_branch") or meta.get("target_branch") or "refs/heads/main"
    source_prefix = meta.get("source_prefix", "")
    commit_message = meta.get("commit_message")
    runtime = get_runtime(request)
    return await run_in_threadpool(
        runtime.repositories.import_repo_from_upload,
        actor,
        project_id,
        files,
        target_dir=target_dir,
        extract_archive=extract_archive,
        display_name=display_name,
        default_branch=default_branch,
        source_prefix=source_prefix,
        commit_message=commit_message,
        idempotency_key=idempotency_key,
    )


@router.get(
    "/projects/{project_id}/repositories/{source_id}/tree",
    response_model=FileTreeView,
    name="repositories.files.tree",
)
def get_repository_tree(
    request: Request,
    project_id: Identifier,
    source_id: Identifier,
    actor: ControlActor,
    ref: Annotated[str | None, Query(max_length=256)] = None,
    path: Annotated[str, Query(max_length=1024)] = "",
):
    return get_runtime(request).repositories.list_repo_tree(
        actor, project_id, source_id, ref=ref, path=path,
    )


@router.get(
    "/projects/{project_id}/repositories/{source_id}/file",
    response_model=FileContentView,
    name="repositories.files.file",
)
def get_repository_file(
    request: Request,
    project_id: Identifier,
    source_id: Identifier,
    actor: ControlActor,
    path: Annotated[str, Query(min_length=1, max_length=1024)],
    ref: Annotated[str | None, Query(max_length=256)] = None,
    max_bytes: Annotated[int | None, Query(ge=1, le=1_048_576)] = None,
):
    return get_runtime(request).repositories.read_repo_file(
        actor, project_id, source_id, path=path, ref=ref, max_bytes=max_bytes,
    )


@router.get(
    "/projects/{project_id}/repositories/{source_id}/raw",
    response_class=StreamingResponse,
    name="repositories.files.raw",
)
def get_repository_raw(
    request: Request,
    project_id: Identifier,
    source_id: Identifier,
    actor: ControlActor,
    path: Annotated[str, Query(min_length=1, max_length=1024)],
    ref: Annotated[str | None, Query(max_length=256)] = None,
    download: Annotated[bool, Query()] = False,
):
    raw_stream = get_runtime(request).repositories.open_repo_raw(
        actor, project_id, source_id, path=path, ref=ref,
    )
    return _streaming_raw_response(
        raw_stream,
        disposition="attachment" if download else "inline",
        sandbox_csp=True,
    )


@router.get(
    "/projects/{project_id}/repositories/{source_id}/archive",
    response_class=StreamingResponse,
    name="repositories.files.archive",
)
def get_repository_archive(
    request: Request,
    project_id: Identifier,
    source_id: Identifier,
    actor: ControlActor,
    ref: Annotated[str | None, Query(max_length=256)] = None,
    path: Annotated[str, Query(max_length=1024)] = "",
):
    archive_stream = get_runtime(request).repositories.stream_repo_archive(
        actor, project_id, source_id, ref=ref, path=path,
    )
    return _streaming_raw_response(archive_stream, disposition="attachment", sandbox_csp=False)


@router.post(
    "/projects/{project_id}/repositories/{source_id}/changes",
    response_model=RepoFileChangeResult,
    name="repositories.files.changes",
)
def post_repository_change(
    request: Request,
    project_id: Identifier,
    source_id: Identifier,
    actor: NormalActor,
    body: RepoFileChangeRequest = Depends(strict_body(RepoFileChangeRequest, max_bytes=MAX_FILE_EDIT_BODY_BYTES)),
    idempotency_key: OptionalIdempotencyKey = None,
):
    return get_runtime(request).repositories.apply_repo_change(
        actor, project_id, source_id, body, idempotency_key=idempotency_key,
    )


@router.post(
    "/projects/{project_id}/repositories/{source_id}/files/upload",
    response_model=FileUploadResult,
    name="repositories.files.upload",
)
async def post_repository_upload(
    request: Request,
    project_id: Identifier,
    source_id: Identifier,
    actor: NormalActor,
    idempotency_key: OptionalIdempotencyKey = None,
):
    meta, files = await _read_upload_request(request)
    extract_archive = _parse_bool(meta.get("extract_archive"), False)
    target_dir = meta.get("target_dir", "")
    commit_message = meta.get("commit_message")
    expected_commit = meta.get("expected_commit") or None
    branch = meta.get("branch") or None
    runtime = get_runtime(request)
    return await run_in_threadpool(
        runtime.repositories.upload_repo_files,
        actor,
        project_id,
        source_id,
        files,
        target_dir=target_dir,
        extract_archive=extract_archive,
        branch=branch,
        expected_commit=expected_commit,
        commit_message=commit_message,
        idempotency_key=idempotency_key,
    )


# --- 任务工作区文件路由 ---


@router.get(
    "/workspaces/{workspace_id}/tree",
    response_model=FileTreeView,
    name="workspaces.files.tree",
)
def get_workspace_tree(
    request: Request,
    workspace_id: Identifier,
    actor: ControlActor,
    path: Annotated[str, Query(max_length=1024)] = "",
):
    runtime = get_runtime(request)
    return list_workspace_tree(
        runtime.pools.control,
        actor,
        workspace_id,
        path=path,
        engineering_registration=runtime.repositories.engineering_registration,
    )


@router.get(
    "/workspaces/{workspace_id}/file",
    response_model=FileContentView,
    name="workspaces.files.file",
)
def get_workspace_file(
    request: Request,
    workspace_id: Identifier,
    actor: ControlActor,
    path: Annotated[str, Query(min_length=1, max_length=1024)],
    max_bytes: Annotated[int | None, Query(ge=1, le=1_048_576)] = None,
):
    runtime = get_runtime(request)
    return read_workspace_file(
        runtime.pools.control,
        actor,
        workspace_id,
        path=path,
        max_bytes=max_bytes,
        engineering_registration=runtime.repositories.engineering_registration,
    )


@router.get(
    "/workspaces/{workspace_id}/raw",
    response_class=StreamingResponse,
    name="workspaces.files.raw",
)
def get_workspace_raw(
    request: Request,
    workspace_id: Identifier,
    actor: ControlActor,
    path: Annotated[str, Query(min_length=1, max_length=1024)],
    download: Annotated[bool, Query()] = False,
):
    runtime = get_runtime(request)
    raw_stream = open_workspace_raw(
        runtime.pools.control,
        actor,
        workspace_id,
        path=path,
        engineering_registration=runtime.repositories.engineering_registration,
    )
    return _streaming_raw_response(
        raw_stream,
        disposition="attachment" if download else "inline",
        sandbox_csp=True,
    )


@router.get(
    "/workspaces/{workspace_id}/archive",
    response_class=StreamingResponse,
    name="workspaces.files.archive",
)
def get_workspace_archive(
    request: Request,
    workspace_id: Identifier,
    actor: ControlActor,
    path: Annotated[str, Query(max_length=1024)] = "",
):
    runtime = get_runtime(request)
    archive_stream = stream_workspace_archive(
        runtime.pools.control,
        actor,
        workspace_id,
        path=path,
        engineering_registration=runtime.repositories.engineering_registration,
    )
    return _streaming_raw_response(archive_stream, disposition="attachment", sandbox_csp=False)


@router.post(
    "/workspaces/{workspace_id}/quick-edit",
    response_model=WorkspaceQuickEditResult,
    name="workspaces.files.quick_edit",
)
def post_workspace_quick_edit(
    request: Request,
    workspace_id: Identifier,
    actor: NormalActor,
    body: WorkspaceQuickEditRequest = Depends(
        strict_body(WorkspaceQuickEditRequest, max_bytes=MAX_FILE_EDIT_BODY_BYTES)
    ),
    idempotency_key: OptionalIdempotencyKey = None,
):
    runtime = get_runtime(request)
    return apply_workspace_quick_edit(
        runtime.pools.normal,
        actor,
        workspace_id,
        body,
        idempotency_key=idempotency_key,
        engineering_registration=runtime.repositories.engineering_registration,
    )


@router.post(
    "/workspaces/{workspace_id}/files/upload",
    response_model=FileUploadResult,
    name="workspaces.files.upload",
)
async def post_workspace_upload(
    request: Request,
    workspace_id: Identifier,
    actor: NormalActor,
    idempotency_key: OptionalIdempotencyKey = None,
):
    meta, files = await _read_upload_request(request)
    extract_archive = _parse_bool(meta.get("extract_archive"), False)
    target_dir = meta.get("target_dir", "")
    expected_revision = _parse_optional_int(meta.get("expected_workspace_revision"))
    runtime = get_runtime(request)
    return await run_in_threadpool(
        upload_workspace_files,
        runtime.pools.normal,
        actor,
        workspace_id,
        files,
        target_dir=target_dir,
        extract_archive=extract_archive,
        expected_workspace_revision=expected_revision,
        idempotency_key=idempotency_key,
        engineering_registration=runtime.repositories.engineering_registration,
    )
