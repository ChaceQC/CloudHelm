"""Bounded input and a final exception barrier that never logs request contents."""

import asyncio
import logging
from uuid import uuid4

from database.request_trace import (
    reset_request_trace,
    restore_request_trace,
    snapshot_request_trace,
)
from .contracts import API_SCHEMA_REVISION
from .errors import ApiRequestError, error_response
from .requests import body_limit_for_path, is_deployed_app_proxy_path, is_file_upload_path

_LOGGER = logging.getLogger("cloudhelm.hub_api")


def _headers(scope) -> int:
    grouped = {}
    for key, value in scope.get("headers", ()):
        grouped.setdefault(key.lower(), []).append(value)
    authorization = grouped.get(b"authorization", [])
    if len(authorization) > 1 or any(len(value) > 128 for value in authorization):
        raise ApiRequestError("authentication_failed", 401)
    max_body = body_limit_for_path(scope.get("path", ""))
    lengths = grouped.get(b"content-length", [])
    if len(lengths) > 1 or any(not value.isdigit() or len(value) > 10 for value in lengths):
        raise ApiRequestError("request_headers_invalid", 400)
    if lengths and int(lengths[0]) > max_body:
        raise ApiRequestError("request_body_too_large", 413)
    revisions = grouped.get(b"x-cloudhelm-api-schema", [])
    if revisions and revisions != [API_SCHEMA_REVISION.encode("ascii")]:
        raise ApiRequestError("api_schema_not_supported", 409)
    path = scope.get("path", "")
    if is_deployed_app_proxy_path(path):
        return max_body
    if scope.get("method") not in {"POST", "PUT", "PATCH", "DELETE"}:
        return max_body
    media = grouped.get(b"content-type", [])
    if is_file_upload_path(path):
        if len(media) != 1:
            raise ApiRequestError("upload_content_type_required", 415)
        media_type = media[0].split(b";", 1)[0].strip().lower()
        if media_type not in {b"multipart/form-data", b"application/octet-stream"}:
            raise ApiRequestError("upload_content_type_required", 415)
        if grouped.get(b"content-encoding", [b"identity"]) != [b"identity"]:
            raise ApiRequestError("content_encoding_not_supported", 415)
        return max_body
    if scope.get("method") == "DELETE" and not media and (not lengths or int(lengths[0]) == 0):
        return max_body
    if len(media) != 1 or media[0].split(b";", 1)[0].strip().lower() != b"application/json":
        raise ApiRequestError("json_content_type_required", 415)
    parameters = media[0].split(b";")[1:]
    if any(value.strip().lower() not in {b"charset=utf-8", b'charset="utf-8"'} for value in parameters):
        raise ApiRequestError("utf8_required", 415)
    if grouped.get(b"content-encoding", [b"identity"]) != [b"identity"]:
        raise ApiRequestError("content_encoding_not_supported", 415)
    return max_body


class SafeHttpBoundary:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        path = scope.get("path", "")
        is_proxy = is_deployed_app_proxy_path(path)
        is_upload = is_file_upload_path(path)
        started, received, body_complete = False, 0, False
        timeout_seconds = 120 if is_upload else (60 if is_proxy else 10)
        deadline = asyncio.get_running_loop().time() + timeout_seconds

        max_body = body_limit_for_path(path)

        async def limited_receive():
            nonlocal received, body_complete
            if body_complete:
                return await receive()
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise ApiRequestError("request_body_timeout", 408)
            try:
                message = await asyncio.wait_for(receive(), remaining)
            except TimeoutError:
                raise ApiRequestError("request_body_timeout", 408) from None
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > max_body:
                    raise ApiRequestError("request_body_too_large", 413)
                body_complete = not message.get("more_body", False)
            return message

        async def safe_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                status = int(message.get("status", 500))
                headers = list(message.get("headers", ()))
                existing = {key.lower() for key, _ in headers}
                if not is_proxy or b"cache-control" not in existing:
                    headers.append((b"cache-control", b"no-store"))
                if b"x-content-type-options" not in existing:
                    headers.append((b"x-content-type-options", b"nosniff"))
                headers.append((b"x-cloudhelm-api-schema", API_SCHEMA_REVISION.encode("ascii")))
                headers.append((b"x-request-id", request_id.encode("ascii")))
                if not is_proxy and 200 <= status < 500:
                    trace = snapshot_request_trace()
                    if trace.command_id and b"x-cloudhelm-command-id" not in existing:
                        headers.append((b"x-cloudhelm-command-id", trace.command_id.encode("ascii")))
                    if trace.affected_domains and b"x-cloudhelm-affected-domains" not in existing:
                        headers.append(
                            (b"x-cloudhelm-affected-domains", ",".join(trace.affected_domains).encode("ascii"))
                        )
                    if trace.affected_binding_ids and b"x-cloudhelm-affected-bindings" not in existing:
                        headers.append(
                            (b"x-cloudhelm-affected-bindings", ",".join(trace.affected_binding_ids).encode("ascii"))
                        )
                message = {**message, "headers": headers}
            await send(message)

        trace_token = reset_request_trace()
        try:
            _headers(scope)
            await self.app(scope, limited_receive, safe_send)
        except ApiRequestError as error:
            if not started:
                await error_response(error.code, error.status_code)(scope, receive, safe_send)
        except Exception:
            _LOGGER.error("request_failed code=internal_error request_id=%s", request_id)
            if not started:
                await error_response("internal_error", 500)(scope, receive, safe_send)
            else:
                await send({"type": "http.response.body", "body": b"", "more_body": False})
        finally:
            restore_request_trace(trace_token)
