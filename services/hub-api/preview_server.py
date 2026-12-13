"""Explicit HTTPS entrance for a reviewed Linux preview installation."""

import json
import os
import sys
from importlib import import_module
from ipaddress import IPv4Address
from pathlib import Path

import uvicorn

from modules.workspaces.preview_timing import PreviewClock
from .app import create_app
from .preview_transport import PreviewServer
from .server import ServerArgumentParser, _safe_error_code


def main(argv=None):
    parser = ServerArgumentParser(description="在已登记的 Linux 服务中启动 Hub 和 HTTPS 预览代理。")
    parser.add_argument("--bind", type=IPv4Address, required=True, help="监听指定 IPv4 地址的 TCP 443 端口")
    parser.add_argument("--ssl-certfile", required=True, help="覆盖管理域名和预览子域名的证书链文件")
    parser.add_argument("--ssl-keyfile", required=True, help="由服务账户读取的 TLS 私钥文件路径")
    args = parser.parse_args(argv)
    try:
        if sys.platform != "linux":
            raise ValueError("api_linux_required")
        if not os.environ.get("CLOUDHELM_PREVIEW_DESCRIPTOR"):
            raise ValueError("preview_route_unconfigured")
        cgroup = Path("/proc/self/cgroup").read_text(encoding="utf-8").strip().removeprefix("0::/")
        import_module("services.dev-runner.preview_network")._proxy_cgroup(cgroup)
        # The installer supplies reviewed host evidence and a live continuity check.
        # Never turn a descriptor, command-line flag or local clock sample into proof.
        try:
            provider = import_module("cloudhelm_preview_clock")
        except ImportError:
            raise ValueError("preview_clock_provider_unavailable") from None
        support = provider.current_support()
        if PreviewClock(support).sample()[1] is None:
            raise ValueError("preview_clock_unavailable")
        app = create_app(preview_clock_support=support)
        server = PreviewServer(uvicorn.Config(
            app, host=str(args.bind), port=443, ssl_certfile=args.ssl_certfile, ssl_keyfile=args.ssl_keyfile,
            access_log=False, proxy_headers=False, server_header=False, log_level="warning",
            lifespan="on", timeout_graceful_shutdown=10,
        ))
        try:
            server.run()
        except SystemExit:
            raise ValueError(getattr(app.state, "startup_error_code", None) or "api_startup_failed") from None
        if not server.started:
            raise ValueError(getattr(app.state, "startup_error_code", None) or "api_startup_failed")
        return 0
    except Exception as error:
        print(json.dumps({"code": _safe_error_code(error)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
