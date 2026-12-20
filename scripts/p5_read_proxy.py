"""P5-01b 只读探测入口。通过 SSH 隧道访问，工作目录中的 p5-fail-note 仅中断便签读取。"""

import argparse
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


MAX_RESPONSE_BYTES = 64 * 1024


class ReadProxy(BaseHTTPRequestHandler):
    note_path: str
    timeout = 3

    def log_message(self, format, *args):
        pass

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        if self.command != "GET":
            self._reply(405)
            return False
        return True

    def do_GET(self) -> None:
        # self.path 会把开头的多个斜杠合并，直接匹配原始请求目标。
        target = self.requestline.split()[1]
        if target not in ("/", "/health", "/ready", self.note_path):
            return self._reply(404)
        if target == self.note_path and Path("p5-fail-note").is_file():
            return self._reply(503)

        try:
            with closing(HTTPConnection("127.0.0.1", 58080, timeout=self.timeout)) as upstream:
                upstream.request("GET", target)
                with upstream.getresponse() as response:
                    body = response.read(MAX_RESPONSE_BYTES + 1)
        except TimeoutError:
            return self._reply(504)
        except (OSError, HTTPException):
            return self._reply(502)
        if len(body) > MAX_RESPONSE_BYTES:
            return self._reply(502)
        self._reply(response.status, body, response.getheader("Content-Type"))

    def _reply(self, status: int, body: bytes = b"", content_type: str | None = None) -> None:
        self.send_response(status)
        if status == 405:
            self.send_header("Allow", "GET")
        if content_type:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--note-id", type=int, required=True)
    args = parser.parse_args()
    if args.note_id <= 0:
        parser.error("--note-id 必须为正整数")
    ReadProxy.note_path = f"/api/notes/{args.note_id}"
    with ThreadingHTTPServer(("127.0.0.1", 58091), ReadProxy) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
