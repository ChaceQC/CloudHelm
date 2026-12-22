"""独立检查 Node 首页、API 和前端代理。Runner 将 /status 直接转给隔离的 API。"""

from contextlib import closing
from http.client import HTTPConnection, HTTPException
import json
import sys
from urllib.parse import urlsplit


def check(origin, version):
    target = urlsplit(origin)
    if version not in ("v1", "v2") or target.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("node_check_inputs_invalid")
    for path in ("/", "/status", "/api/status"):
        check_id = "web.home" if path == "/" else "api.status"
        try:
            with closing(HTTPConnection(target.hostname, target.port, timeout=5)) as connection:
                connection.request("GET", path)
                with connection.getresponse() as response:
                    body = response.read(4097)
                    media = response.headers.get_content_type()
        except (OSError, HTTPException):
            return f"{check_id} {path} 未收到完整响应"
        if response.status != 200 or len(body) > 4096:
            return f"{check_id} {path} HTTP {response.status}，预期为 200 且响应不超过 4096 字节"
        if path == "/":
            if media != "text/plain" or body != version.encode("ascii"):
                return f"web.home / HTTP 200，首页应返回纯文本版本号 {version}"
            print("web.home")
        else:
            try:
                valid = media == "application/json" and json.loads(body) == {"status": "ok"}
            except (ValueError, RecursionError):
                valid = False
            if not valid:
                return f"api.status {path} HTTP 200，预期 JSON 只包含 status 字段且值为 ok"
    print("api.status")


if __name__ == "__main__":
    if failure := check(*sys.argv[1:]):
        print(failure)
        sys.exit(1)
