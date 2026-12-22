"""通过 Windows Edge 核对观星手册的首页、入口脚本和帮助页。"""

import argparse
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Browser, Page, sync_playwright

EXPECTED = {
    "v1": ("第一版", "选择远离路灯的观测点。", "点击首页查看观星提示。"),
    "v2": ("第二版", "观测前先记录月相和当地时间。", "在首页查看如何记录观测条件。"),
}


def check_content(page: Page, check_id: str, heading: str, text: str, edition: str) -> None:
    main = page.locator("main")
    for expected in (heading, text, edition):
        if not main.get_by_text(expected, exact=True).is_visible():
            raise AssertionError(f"{check_id} 未显示「{expected}」，预期为{edition}")


def check(browser: Browser, base_url: str, version: str) -> None:
    edition, tip, help_text = EXPECTED[version]
    with browser.new_context() as context:
        page = context.new_page()
        scripts = {}

        def record_script(response):
            if response.request.resource_type == "script":
                scripts[response.url] = response

        page.on("response", record_script)
        home = page.goto(urljoin(base_url, "/"))
        if home.status != 200 or page.title() != "观星手册" or not page.get_by_role(
            "heading", name="观星手册", level=1, exact=True
        ).is_visible():
            raise AssertionError(f"site.home / HTTP {home.status}，首页应展示「观星手册」")
        print("site.home / HTTP 200 观星手册")

        entry = page.locator("script[type=module][src]")
        if entry.count() != 1:
            raise AssertionError("site.entry_asset 首页应有一个模块入口脚本")
        url = urljoin(page.url, entry.get_attribute("src"))
        path = urlsplit(url).path
        if url not in scripts:
            raise AssertionError(f"site.entry_asset {path} 浏览器未收到脚本响应")
        response = scripts[url]
        mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
        result = f"site.entry_asset {path} HTTP {response.status} {mime}"
        if response.status != 200 or mime not in {"text/javascript", "application/javascript"}:
            raise AssertionError(result)
        script = response.body().strip()
        if not script or script.startswith(b"<"):
            raise AssertionError(f"{result} 响应为空或包含 HTML")
        check_content(page, "site.entry_asset", "观星提示", tip, edition)
        print(result, edition)

        help_page = page.goto(urljoin(base_url, "/help"))
        if help_page.status != 200 or urlsplit(page.url).path != "/help":
            raise AssertionError(f"site.help_route /help HTTP {help_page.status}，无法直接打开帮助页")
        check_content(page, "site.help_route", "使用帮助", help_text, edition)
        print("site.help_route /help HTTP 200", edition)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url", help="已启动的站点地址")
    parser.add_argument("version", choices=EXPECTED, help="预期的页面版本")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge")
        check(browser, args.base_url, args.version)
        browser.close()
