"""逐次构建三份提交，在本机模拟缺失资源也返回首页的静态服务器。"""

import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from playwright.sync_api import sync_playwright

from scripts.static_site.check import check
from scripts.static_site.prepare import prepare


class SpaHandler(SimpleHTTPRequestHandler):
    extensions_map = {".js": "text/javascript"}

    def do_GET(self):
        if not Path(self.translate_path(self.path)).is_file():
            self.path = "/index.html"
        super().do_GET()

    def log_message(self, *args):
        pass


def replay(repo: Path) -> None:
    prepare(repo)
    site = repo / "site"
    handler = partial(SpaHandler, directory=site / "dist")
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge")
        print("Edge", browser.version)
        Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            for tag in ("v1", "broken", "v2"):
                subprocess.run(["git", "switch", "--quiet", "--detach", tag], cwd=repo, check=True)
                subprocess.run(["npm.cmd", "ci", "--offline", "--no-audit"], cwd=site, check=True)
                subprocess.run(["npm.cmd", "run", "build"], cwd=site, check=True)
                print("检查", tag)
                if tag != "broken":
                    check(browser, url, tag)
                    continue
                try:
                    check(browser, url, "v1")
                except AssertionError as error:
                    if str(error) != "site.entry_asset /missing.js HTTP 200 text/html":
                        raise
                    print("已识别失效脚本", error)
                else:
                    raise AssertionError("错误版意外通过了页面检查")
        finally:
            server.shutdown()
            browser.close()


if __name__ == "__main__":
    with TemporaryDirectory() as temporary:
        replay(Path(temporary) / "handbook")
