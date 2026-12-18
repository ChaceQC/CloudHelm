"""P09.C 在候选容器的回环地址启动同版 API，检查带数据的独立库。"""

from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
import subprocess
import sys
import time


def request(method, path, status, body=None):
    with closing(HTTPConnection("127.0.0.1", 18009, timeout=3)) as client:
        client.request(method, path, json.dumps(body) if body else None, {"Content-Type": "application/json"})
        response = client.getresponse()
        if response.status != status:
            raise SystemExit(f"{method} {path} HTTP 状态码不符合要求")
        if status != 204:
            return json.load(response)


@contextmanager
def api():
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "18009"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(80):
            if process.poll() is not None:
                raise SystemExit("后端提前退出")
            try:
                request("GET", "/health", 200)
                break
            except ConnectionRefusedError:
                time.sleep(0.1)
        else:
            raise SystemExit("后端启动超时")
        yield
    finally:
        process.terminate()
        process.wait(timeout=5)


def check_restart():
    with api():
        request("GET", "/ready", 200)
        rows = request("GET", "/api/notes", 200)
        if [(row["id"], row["title"], row["body"]) for row in rows] != [
            (1, "周报", "整理需求"), (2, "周报", "核对结果"),
        ]:
            raise SystemExit("升级后未读到原便签")
        note = request("POST", "/api/notes", 201, {"title": "重启前写入"})
    with api():
        request("GET", "/ready", 200)
        if request("GET", "/api/notes", 200) != [*rows, note] or note["title"] != "重启前写入":
            raise SystemExit("重启后数据不一致")
        request("DELETE", f"/api/notes/{note['id']}", 204)
        if request("GET", "/api/notes", 200) != rows:
            raise SystemExit("重启后删除便签失败")


if sys.argv[1] == "before":
    with api():
        if request("GET", "/ready", 503) != {"detail": "not ready"}:
            raise SystemExit("旧库就绪响应不符合要求")
    print("old_database_503")
else:
    check_restart()
    print("restart_ok")
