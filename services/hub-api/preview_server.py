"""受控 Linux 预览入口服务：默认强制 HTTPS 与证书，支持自定义端口与显式本机开发 HTTP 模式。"""

from __future__ import annotations

import json
import os
import sys
from importlib import import_module
from ipaddress import IPv4Address
from pathlib import Path

import uvicorn

from modules.workspaces.preview_environments import installation_descriptor
from modules.workspaces.preview_timing import PreviewClock
from .preview_transport import PreviewServer
from .server import ServerArgumentParser, _safe_error_code


def main(argv=None):
    parser = ServerArgumentParser(description="在 Linux 环境中启动 Hub 和受控预览代理。")
    parser.add_argument("--bind", type=IPv4Address, required=True, help="监听指定的 IPv4 地址")
    parser.add_argument("--port", type=int, default=443, help="监听端口（1..65535，默认 443）")
    parser.add_argument("--ssl-certfile", default=None, help="覆盖管理域名和预览子域名的证书链文件")
    parser.add_argument("--ssl-keyfile", default=None, help="由服务账户读取的 TLS 私钥文件路径")
    parser.add_argument(
        "--allow-dev-http",
        action="store_true",
        default=False,
        help="显式启用本机开发/局域网回环无 TLS 模式（生产模式默认强制 HTTPS）",
    )
    args = parser.parse_args(argv)
    try:
        if sys.platform != "linux":
            raise ValueError("api_linux_required")
        if not 1 <= args.port <= 65535:
            raise ValueError("api_port_invalid")
        if not os.environ.get("CLOUDHELM_PREVIEW_DESCRIPTOR"):
            raise ValueError("preview_route_unconfigured")
        descriptor = installation_descriptor()
        if descriptor is None:
            raise ValueError("preview_route_unconfigured")

        has_cert = bool(args.ssl_certfile)
        has_key = bool(args.ssl_keyfile)
        if has_cert != has_key:
            raise ValueError("preview_tls_required")

        if args.allow_dev_http:
            if not has_cert and descriptor.scheme != "http":
                raise ValueError("preview_tls_required")
        else:
            if not (has_cert and has_key) or descriptor.scheme != "https":
                raise ValueError("preview_tls_required")
            cgroup = Path("/proc/self/cgroup").read_text(encoding="utf-8").strip().removeprefix("0::/")
            import_module("services.dev-runner.preview_network")._proxy_cgroup(cgroup)

        # 使用 Linux CLOCK_BOOTTIME 单调时钟，确保撤销超时与控制面新鲜度界限可核验。
        if PreviewClock().sample() is None:
            raise ValueError("preview_clock_unavailable")

        from .app import create_app

        app = create_app()
        config_kwargs = dict(
            host=str(args.bind),
            port=args.port,
            access_log=False,
            proxy_headers=False,
            server_header=False,
            log_level="warning",
            lifespan="on",
            timeout_graceful_shutdown=10,
        )
        if has_cert and has_key:
            config_kwargs["ssl_certfile"] = args.ssl_certfile
            config_kwargs["ssl_keyfile"] = args.ssl_keyfile

        server = PreviewServer(uvicorn.Config(app, **config_kwargs))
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
