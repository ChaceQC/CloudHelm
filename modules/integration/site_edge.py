"""在独立 Python 进程中运行观星手册的原始检查，只允许访问本轮站点。"""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
import runpy
import sys


class SiteBrowser:
    def __init__(self, browser, origin):
        self.browser = browser
        self.origin = origin

    def new_context(self):
        context = self.browser.new_context(service_workers="block")

        def request(route):
            if route.request.method != "GET" or not route.request.url.startswith(self.origin + "/"):
                return route.abort()
            # 让浏览器处理跳转，每个新地址都必须再次经过上面的判断。
            route.fulfill(response=route.fetch(max_redirects=0))

        context.route("**/*", request)
        context.route_web_socket("**/*", lambda socket: socket.close())
        return context


def main(origin, version):
    if os.name == "nt":
        # WSL 启动 Windows Python 时会重新带入登录用户的环境变量。
        keep = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PROGRAMFILES", "PROGRAMFILES(X86)",
                "PROGRAMDATA", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "COMSPEC"}
        for name in set(os.environ) - keep:
            del os.environ[name]
    from playwright.sync_api import sync_playwright

    check = runpy.run_path("check.py")["check"]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge")
        failure = None
        with redirect_stdout(StringIO()) as output:
            try:
                check(SiteBrowser(browser, origin), origin, version)
            except AssertionError as error:
                failure = str(error)
        browser.close()
    print(json.dumps({"output": output.getvalue(), "failure": failure}))
    return int(failure is not None)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
