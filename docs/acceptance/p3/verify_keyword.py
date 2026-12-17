"""用 Windows Edge 检查 P05.4 改用 keyword 后的标题搜索。只在专用空库上运行。"""

import argparse
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from verify_search import Notes, compare, fields


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="示例服务根地址，如 http://127.0.0.1:8000")
    args = parser.parse_args()
    cases = json.loads(Path(__file__).with_name("search-cases.json").read_text(encoding="utf-8"))
    checks = [(cases["query"], cases["rounds"]["title"]["search"]), ("无匹配", [])]
    notes = Notes(args.base_url)

    with sync_playwright() as pw, pw.chromium.launch(channel="msedge") as browser:
        page = browser.new_page(base_url=args.base_url.rstrip("/") + "/")
        page.set_default_timeout(10000)
        with notes.sample(cases["initial"]):
            by_title = {note["title"]: note for note in notes.created}
            page.goto("./")
            region = page.get_by_role("region", name="便签列表", exact=True)
            headings = region.get_by_role("heading", level=3)
            expect(headings).to_have_text(list(by_title))
            search = page.get_by_label("搜索便签", exact=True)
            submit = page.get_by_role("button", name="搜索", exact=True)

            for query, titles in checks:
                step = f"搜索“{query}” GET /api/notes"
                search.fill(query)
                with page.expect_response(
                    lambda r: r.request.method == "GET" and r.url.partition("?")[0] == notes.url
                ) as listing:
                    submit.click()

                response = listing.value
                params = parse_qs(urlsplit(response.url).query, keep_blank_values=True)
                compare(f"{step} 查询参数", {"keyword": [query]}, params)
                compare(f"{step} HTTP 状态码", 200, response.status)
                rows = response.json()
                if not isinstance(rows, list):
                    raise SystemExit(f"{step} 应返回便签数组，实际为 {type(rows).__name__}")
                compare(f"{step} 返回值", [by_title[t] for t in titles], [fields(row) for row in rows])
                print(f"{step} 参数 {params}，返回 {[(row['id'], row['title']) for row in rows]}")

                expect(search).to_have_value(query)
                expect(region.get_by_text(f"{len(titles)} 条", exact=True)).to_be_visible()
                if titles:
                    expect(headings).to_have_text(titles)
                else:
                    expect(headings).to_have_count(0)
                print(f"搜索“{query}”页面标题 {headings.all_inner_texts()}")


if __name__ == "__main__":
    main()
