"""用 Windows Edge 检查 P09.A 的一版文案和便签操作。只在专用空库上运行。"""

import argparse
import re
import sys
from pathlib import Path

from playwright.sync_api import Error, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p3.verify_search import compare, fields


def check_page(page, step, heading, titles):
    region = page.get_by_role("region", name="便签列表", exact=True)
    expect(region.get_by_text(f"{len(titles)} 条", exact=True)).to_be_visible()
    actual = page.title(), page.locator("h1:visible").all_inner_texts()
    compare(f"{step}标签页和可见一级标题", ("我的便签", [heading]), actual)
    listed = region.get_by_role("heading", level=3)
    if titles:
        expect(listed, f"{step}便签列表应为 {titles}").to_have_text(titles)
    else:
        expect(listed, f"{step}便签列表应为空").to_have_count(0)
    print(f"{step}，标签页“{actual[0]}”，一级标题“{heading}”，列表 {listed.all_inner_texts()}")


def click(page, button, method, url, status):
    with page.expect_response(lambda r: r.request.method == method and r.url == url) as result:
        page.get_by_role("button", name=button, exact=True).click()
    compare(f"{button} HTTP 状态码", status, result.value.status)
    print(f"{button} {method} {status}")
    return result.value


def exercise(page, origin, heading):
    notes = origin + "/api/notes"
    target = None

    def local_request(route):
        request = route.request
        if (request.method == "GET" and request.url.startswith(origin + "/")
                or request.method == "POST" and request.url == notes
                or request.method in {"PATCH", "DELETE"} and request.url == target):
            response = route.fetch(max_redirects=0)
            if not 300 <= response.status < 400:
                return route.fulfill(response=response)
        route.abort()

    initial = page.request.get(notes, max_redirects=0)
    compare("初始列表 HTTP 状态码", 200, initial.status)
    if initial.json() != []:
        raise SystemExit("需要专用空库。初始列表非空，已停止，未写入或删除便签。")
    page.context.route("**/*", local_request)
    page.goto(origin + "/")
    check_page(page, "首页", heading, [])

    title = page.get_by_label("标题", exact=True)
    title.fill("周报")
    created = fields(click(page, "新增便签", "POST", notes, 201).json())
    note_id = created["id"]
    if type(note_id) is not int or note_id <= 0:
        raise SystemExit("新增便签未返回正整数 ID。")
    target = f"{notes}/{note_id}"
    try:
        compare("新增结果", {"id": note_id, "title": "周报", "body": ""}, created)
        check_page(page, "新增后", heading, ["周报"])
        page.get_by_role("button", name="编辑", exact=True).click()
        title.fill("总结")
        updated = click(page, "保存修改", "PATCH", target, 200)
        expected = {**created, "title": "总结"}
        compare("改名结果", expected, fields(updated.json()))
        check_page(page, "改名后", heading, ["总结"])
        with page.expect_response(lambda r: r.request.method == "GET" and r.url == notes) as listing:
            page.reload()
        compare("刷新列表 HTTP 状态码", 200, listing.value.status)
        compare("刷新列表", [expected], [fields(row) for row in listing.value.json()])
        check_page(page, "刷新后", heading, ["总结"])
        click(page, "删除便签：总结", "DELETE", target, 204)
        target = None
        check_page(page, "删除后", heading, [])
        final = page.request.get(notes, max_redirects=0)
        compare("删除后列表 HTTP 状态码", 200, final.status)
        compare("删除后列表", [], final.json())
    finally:
        if target:
            page.request.delete(target, max_redirects=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="本机地址，如 http://127.0.0.1:8000")
    parser.add_argument("--round", required=True, choices=("initial", "revised"))
    args = parser.parse_args()
    match = re.fullmatch(r"http://(127\.0\.0\.1|localhost|\[::1\]):([0-9]{1,5})/?", args.base_url)
    if not match or not 1 <= int(match[2]) <= 65535:
        parser.error("请提供带端口的本机 HTTP 回环地址。")
    port = int(match[2])
    origin = f"http://{match[1]}" + (f":{port}" if port != 80 else "")
    heading = "我的便签" if args.round == "initial" else "随手记"
    with sync_playwright() as pw, pw.chromium.launch(channel="msedge") as browser:
        print(f"P09.A {args.round}，Edge {browser.version}")
        page = browser.new_page(service_workers="block")
        page.set_default_timeout(10000)
        exercise(page, origin, heading)
    print(f"P09.A {args.round} 通过")


if __name__ == "__main__":
    try:
        main()
    except (AssertionError, Error) as error:
        raise SystemExit(str(error).splitlines()[0]) from None
