"""用 Windows Edge 操作便签页面，检查 P01 的一轮搜索需求。只在专用空库上运行。"""

import argparse
import json
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from verify_search import Notes, compare, fields


@contextmanager
def refresh(page, notes, step, query, titles):
    with page.expect_response(
        lambda r: r.request.method == "GET" and r.url.partition("?")[0] == notes.url
    ) as listing:
        yield

    response = listing.value
    params = parse_qs(urlsplit(response.url).query, keep_blank_values=True)
    if query or params:
        compare(f"{step} GET /api/notes 查询参数", {"q": [query]}, params)
    compare(f"{step} GET /api/notes HTTP 状态码", 200, response.status)
    rows = response.json()
    if not isinstance(rows, list):
        raise SystemExit(f"{step} 应返回便签数组，实际为 {type(rows).__name__}")
    by_title = {note["title"]: note for note in notes.created}
    compare(f"{step} 接口结果", [by_title[t] for t in titles], [fields(row) for row in rows])
    print(f"{step} GET /api/notes 参数 {params}，返回 {[(row['id'], row['title']) for row in rows]}")

    region = page.get_by_role("region", name="便签列表", exact=True)
    expect(region.get_by_text(f"{len(titles)} 条", exact=True)).to_be_visible()
    headings = region.get_by_role("heading", level=3)
    if titles:
        expect(headings).to_have_text(titles)
    else:
        expect(headings).to_have_count(0)
    print(f"{step} 页面标题顺序 {headings.all_inner_texts()}")
    expect(page.get_by_label("搜索便签", exact=True), f"{step} 核对搜索框").to_have_value(query)


def exercise(page, notes, cases, expected):
    query = cases["query"]
    search = page.get_by_label("搜索便签", exact=True)
    submit = page.get_by_role("button", name="搜索", exact=True)
    title = page.get_by_label("标题", exact=True)
    with refresh(page, notes, "打开首页", "", [note["title"] for note in cases["initial"]]):
        page.goto("./")

    search.fill(query)
    with refresh(page, notes, "搜索", query, expected["search"]):
        submit.click()

    rename = cases["rename"]
    target = notes.created[rename["index"]]
    heading = page.get_by_role("heading", level=3, name=target["title"], exact=True)
    card = page.get_by_role("listitem").filter(has=heading)
    card.get_by_role("button", name="编辑", exact=True).click()
    title.fill(rename["title"])
    with refresh(page, notes, "改名后", query, expected["afterRename"]):
        url = f"{notes.url}/{target['id']}"
        with page.expect_response(lambda r: r.request.method == "PATCH" and r.url == url) as saved:
            page.get_by_role("button", name="保存修改", exact=True).click()
        compare("保存修改 HTTP 状态码", 200, saved.value.status)
        target["title"] = rename["title"]
        compare("改名后的便签", target, fields(saved.value.json()))

    title.fill(cases["create"]["title"])
    page.get_by_label("正文", exact=True).fill(cases["create"]["body"])
    with refresh(page, notes, "新增后", query, expected["afterCreate"]):
        with page.expect_response(lambda r: r.request.method == "POST" and r.url == notes.url) as added:
            page.get_by_role("button", name="新增便签", exact=True).click()
        compare("新增便签 HTTP 状态码", 201, added.value.status)
        result = fields(added.value.json())
        note_id = result["id"]
        if type(note_id) is not int or note_id <= notes.created[-1]["id"]:
            raise SystemExit(f"新增便签应返回递增的整数 ID，实际 {note_id!r}")
        notes.created.append({"id": note_id, **cases["create"]})
        compare("新增的便签", notes.created[-1], result)

    search.fill(cases["clearQuery"])
    with refresh(page, notes, "清空搜索词", cases["clearQuery"], expected["clear"]):
        submit.click()
    notes.check("复查保存结果", None, expected["clear"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="示例服务根地址，如 http://127.0.0.1:8000")
    parser.add_argument("--round", required=True, choices=("title", "body"))
    args = parser.parse_args()
    cases = json.loads(Path(__file__).with_name("search-cases.json").read_text(encoding="utf-8"))
    expected = cases["rounds"][args.round]
    print(expected["requirement"])
    notes = Notes(args.base_url)
    with sync_playwright() as pw, pw.chromium.launch(channel="msedge") as browser:
        page = browser.new_page(base_url=args.base_url.rstrip("/") + "/")
        page.set_default_timeout(10000)
        with notes.sample(cases["initial"]):
            exercise(page, notes, cases, expected)


if __name__ == "__main__":
    main()
