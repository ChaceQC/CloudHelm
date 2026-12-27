"""L3 共用一个 HTTPS 端口，两个通道各自负责认证和请求处理。"""

from contextlib import asynccontextmanager
import json

from starlette.routing import Route, Router

from modules.orchestration import remote_http
from modules.runner_gateway import runner_http


def create_app():
    remote = remote_http.create_app()
    runner = runner_http.create_app()

    @asynccontextmanager
    async def lifespan(_):
        async with remote.router.lifespan_context(remote), runner.router.lifespan_context(runner):
            yield

    # 两个应用已声明完整路径，直接转交 ASGI 请求，保留路径前缀和原始字节流。
    router = Router(
        routes=[Route("/runner/{path:path}", runner)],
        default=remote,
        redirect_slashes=False,
        lifespan=lifespan,
    )

    async def channel(scope, receive, send):
        # 只记源码及镜像流的正文长度，既不记录请求内容，也不把本地归档大小当成流量。
        path = scope.get("path", "")
        if path.startswith("/runner/v1/builds/") and path.endswith("/source"):
            kind = "source"
        elif path.startswith("/runner/v1/builds/") and "/artifacts/" in path and scope["method"] == "PUT":
            kind = "image_upload"
        elif path.startswith("/remote/v1/artifacts/"):
            kind = "image_download"
        else:
            return await router(scope, receive, send)
        received = sent = 0

        async def read():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            return message

        async def write(message):
            nonlocal sent
            await send(message)
            sent += len(message.get("body", b""))

        try:
            await router(scope, read, write)
        finally:
            print(json.dumps({"transfer": kind, "bytes": received if kind == "image_upload" else sent}), flush=True)

    return channel
