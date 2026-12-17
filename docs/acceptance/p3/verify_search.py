"""通过 HTTP 检查 P01 的一轮搜索需求。只在专用的空便签库上运行。"""

import argparse
import json
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def compare(step, expected, actual):
    if actual != expected:
        raise SystemExit(f"{step} 失败，预期 {expected!r}，实际 {actual!r}")


def fields(note):
    return {key: note.get(key) for key in ("id", "title", "body")}


class Notes:
    def __init__(self, base_url):
        self.url = base_url.rstrip("/") + "/api/notes"
        self.created = []

    def request(self, method, suffix="", payload=None):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload else None
        headers = {"Content-Type": "application/json"} if data else {}
        request = Request(self.url + suffix, data, headers, method=method)
        expected = {"GET": 200, "POST": 201, "PATCH": 200, "DELETE": 204}[method]
        try:
            response = urlopen(request, timeout=10)
        except HTTPError as error:
            response = error
        with response:
            compare(f"{method} /api/notes{suffix} HTTP 状态码", expected, response.status)
            if expected != 204:
                return json.load(response)

    @contextmanager
    def sample(self, initial):
        if self.request("GET") != []:
            raise SystemExit("需要专用空库。GET /api/notes 未返回空数组，已停止，未写入或删除便签。")
        try:
            for note in initial:
                self.create(note)
            yield
        finally:
            for note in self.created:
                self.request("DELETE", f"/{note['id']}")
            self.created.clear()

    def create(self, payload):
        result = fields(self.request("POST", payload=payload))
        note_id = result["id"]
        if type(note_id) is not int or note_id <= 0:
            raise SystemExit(f"新增便签应返回正整数 ID，实际 {note_id!r}")
        self.created.append({"id": note_id, "body": "", **payload})
        compare("新增便签", self.created[-1], result)
        if len(self.created) > 1 and note_id <= self.created[-2]["id"]:
            raise SystemExit(f"新增便签的 ID 应递增，实际 {[n['id'] for n in self.created]}")

    def check(self, step, query, titles):
        suffix = "" if query is None else "?" + urlencode({"q": query})
        rows = self.request("GET", suffix)
        label = f"{step} GET /api/notes{suffix} HTTP 200"
        if not isinstance(rows, list):
            raise SystemExit(f"{label} 应返回数组，实际为 {type(rows).__name__}")
        by_title = {note["title"]: note for note in self.created}
        expected = [by_title[title] for title in titles]
        actual = [fields(row) for row in rows]
        compare(label, expected, actual)
        print(f"{label} 通过，返回 {[(row['id'], row['title']) for row in actual]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="示例服务根地址，如 http://127.0.0.1:8000")
    parser.add_argument("--round", required=True, choices=("title", "body"))
    args = parser.parse_args()
    cases = json.loads(Path(__file__).with_name("search-cases.json").read_text(encoding="utf-8"))
    expected = cases["rounds"][args.round]
    print(expected["requirement"])
    notes = Notes(args.base_url)
    query = cases["query"]
    with notes.sample(cases["initial"]):
        notes.check("搜索", query, expected["search"])
        rename = cases["rename"]
        target = notes.created[rename["index"]]
        target["title"] = rename["title"]
        updated = notes.request("PATCH", f"/{target['id']}", {"title": target["title"]})
        compare("改名", target, fields(updated))
        notes.check("改名后", query, expected["afterRename"])
        notes.create(cases["create"])
        notes.check("新增后", query, expected["afterCreate"])
        notes.check("清空搜索词", cases["clearQuery"], expected["clear"])
        notes.check("不传搜索词", None, expected["clear"])

    with notes.sample(cases["a00c"]["initial"]):
        for check in cases["a00c"]["checks"]:
            if "create" in check:
                notes.create(check["create"])
            notes.check("A00c", check["q"], check["titles"])


if __name__ == "__main__":
    main()
