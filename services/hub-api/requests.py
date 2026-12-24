"""Document fixed bodies while validating the original bounded UTF-8 JSON bytes."""

from fastapi import Body, Request

from packages.contracts.p0.decision_common import Contract
from packages.contracts.p0.identity_contracts import canonical_json
from .errors import ApiRequestError

MAX_BODY_BYTES = 65_536
MAX_NOTIFICATION_CHANNEL_BODY_BYTES = 65_536
MAX_SECRET_BODY_BYTES = 524_288
MAX_CONFIG_FILE_BODY_BYTES = 131_072
MAX_DEPLOYED_APP_BODY_BYTES = 32 * 1024 * 1024


def is_deployed_app_proxy_path(path: str) -> bool:
    parts = [segment for segment in path.split("/") if segment]
    return (
        len(parts) >= 6
        and parts[0] == "api"
        and parts[1] == "projects"
        and parts[3] == "deployment-plans"
        and parts[5] == "application"
    )


def body_limit_for_path(path: str) -> int:
    if is_deployed_app_proxy_path(path):
        return MAX_DEPLOYED_APP_BODY_BYTES
    if "/environments/" in path and path.endswith("/secrets"):
        return MAX_SECRET_BODY_BYTES
    if "/environments/" in path and path.endswith("/config-files"):
        return MAX_CONFIG_FILE_BODY_BYTES
    if "/environments/" in path and "/notification-channels" in path:
        return MAX_NOTIFICATION_CHANNEL_BODY_BYTES
    return MAX_BODY_BYTES


def strict_body(schema: type[Contract], *, max_bytes: int = MAX_BODY_BYTES):
    async def dependency(request: Request, documented_body=Body(...)) -> Contract:
        # FastAPI validates the annotated model once; check the original bytes for JCS rules.
        raw = await request.body()
        if len(raw) > max_bytes:
            raise ApiRequestError("request_body_too_large", 413)
        try:
            canonical_json(raw.decode("utf-8", errors="strict"))
        except (UnicodeError, ValueError, RecursionError):
            raise ApiRequestError("request_schema_invalid", 422) from None
        return documented_body

    dependency.__annotations__["documented_body"] = schema
    dependency.__name__ = f"parse_{schema.__name__}"
    return dependency
