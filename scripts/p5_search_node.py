"""在独立节点复现 A 的搜索遗漏，并核对 C 保留了原便签和首页标题。"""

import json
from pathlib import Path
import re
from urllib.parse import quote

import httpx

from scripts.p4_delivery_check import request

_LOOPBACK = ("127.0.0.1", 58080)


def _run(node, mode, ids):
    # 节点只打包 Python 源码，三条合成便签从本轮 P3 样例读取，经 SSH 标准输入传递。
    source = Path(__file__).resolve().parents[1] / "docs/acceptance/p3/search-cases.json"
    cases = json.loads(source.read_text(encoding="utf-8"))
    data = dict(initial=cases["initial"], query=cases["query"], expected_ids=ids)
    return node.run(mode, data=json.dumps(data).encode("utf-8"))


def seed(node) -> list[int]:
    return _run(node, "p5-search-seed", None)["expected_ids"]


def check(node, ids):
    return _run(node, "p5-search-check", ids)


def check_search(cases, *, seed):
    # P4 的 check_frontend 还要求首版改写过的空列表和网络提示，A 和 C 均沿用导入版提示。
    page = request("/").decode("utf-8")
    assert "<title>便签参照</title>" in page and "我的便签" not in page
    script = re.search(r'src="(/assets/[A-Za-z0-9_-]+\.js)"', page)
    assert script
    host, port = _LOOPBACK
    # 节点回环转发一次只服务一个连接。下载脚本或 PATCH 后要先释放连接，供 request 读回便签。
    with httpx.Client(base_url=f"http://{host}:{port}", trust_env=False,
                      limits=httpx.Limits(max_keepalive_connections=0)) as client:
        bundle = client.get(script[1])
        assert bundle.status_code == 200
        assert '"h1",{children:"便签"}' in bundle.text and "我的便签" not in bundle.text
        assert ("按标题搜索" if seed else "搜索标题或正文") in bundle.text

        initial = cases["initial"]
        if seed:
            assert request("/api/notes") == []
            created = [request("/api/notes", payload, 201) for payload in initial]
        notes = request("/api/notes")
        for row, payload in zip(notes, initial, strict=True):
            assert payload.items() <= row.items() and type(row["id"]) is int
        first, second, third = notes
        ids = [first["id"], second["id"]]
        if seed:
            assert notes == created and 0 < ids[0] < ids[1]
        else:
            assert ids == cases["expected_ids"]
            # 只改不参与搜索的第三条，再恢复原文，持续探测始终使用同一对 ID。
            path = f'/api/notes/{third["id"]}'
            for body in ("读写检查", third["body"]):
                saved = client.patch(path, json={"body": body})
                assert saved.status_code == 200 and saved.json()["body"] == body
                assert request(path) == saved.json()

    found = request("/api/notes?q=" + quote(cases["query"]))
    assert found == ([first] if seed else [first, second])
    return dict(home=200, search_status=200, expected_ids=ids, found_ids=[note["id"] for note in found])
