#!/usr/bin/env python3
"""任务 T3（Node 双服务跨模块改造）独立验收脚本。

在隔离临时 Docker 内部网络上分别启动候选 api 与 web 两个 Node.js 22 容器，
通过真实跨服务 HTTP 调用验证版本更新、CRUD/校验、代理与请求头透传以及跨服务聚合接口。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from uuid import uuid4

NODE_IMAGE = "node:22.23.2-bookworm-slim"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_req(
    base: str,
    method: str,
    path: str,
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], object, str]:
    req_headers = {"Accept": "application/json, text/plain"}
    if headers:
        req_headers.update(headers)
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=body, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            status = resp.status
    except urllib.error.HTTPError as err:
        raw = err.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
        hdrs = {k.lower(): v for k, v in err.headers.items()}
        status = err.code
    parsed: object = None
    if raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
    return status, hdrs, parsed, raw


def _wait_http(url: str, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def run_acceptance(candidate_dir: Path) -> dict[str, object]:
    checks: dict[str, dict[str, object]] = {}
    run_tag = uuid4().hex[:10]
    net_name = f"exp-t3-net-{run_tag}"
    api_name = f"exp-t3-api-{run_tag}"
    web_name = f"exp-t3-web-{run_tag}"

    with tempfile.TemporaryDirectory(prefix="exp-t3-verify-") as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(candidate_dir, work)
        api_dir = work / "api"
        web_dir = work / "web"
        if not (api_dir / "server.mjs").is_file() or not (web_dir / "server.mjs").is_file():
            for cid in ("t3.services_health", "t3.api_crud_and_validation", "t3.web_proxy_and_trace", "t3.cross_service_summary"):
                checks[cid] = {"passed": False, "detail": "缺少 api/server.mjs 或 web/server.mjs"}
            return _summarize(checks)

        api_port = _free_port()
        web_port = _free_port()
        api_base = f"http://127.0.0.1:{api_port}"
        web_base = f"http://127.0.0.1:{web_port}"

        try:
            subprocess.run(["docker", "network", "create", net_name], check=True, capture_output=True, text=True, timeout=20)
            subprocess.run(
                [
                    "docker", "run", "-d", "--name", api_name,
                    "-u", f"{os.getuid()}:{os.getgid()}",
                    "--network", net_name, "--network-alias", "api",
                    "-p", f"127.0.0.1:{api_port}:3000",
                    "-v", f"{api_dir}:/app:ro", "-w", "/app",
                    NODE_IMAGE, "node", "server.mjs",
                ],
                check=True, capture_output=True, text=True, timeout=20,
            )
            subprocess.run(
                [
                    "docker", "run", "-d", "--name", web_name,
                    "-u", f"{os.getuid()}:{os.getgid()}",
                    "--network", net_name, "--network-alias", "web",
                    "-e", "API_HOST=api",
                    "-p", f"127.0.0.1:{web_port}:8080",
                    "-v", f"{web_dir}:/app:ro", "-w", "/app",
                    NODE_IMAGE, "node", "server.mjs",
                ],
                check=True, capture_output=True, text=True, timeout=20,
            )

            api_ready = _wait_http(api_base + "/status")
            web_ready = _wait_http(web_base + "/")
            if not api_ready or not web_ready:
                api_logs = subprocess.run(["docker", "logs", api_name], capture_output=True, text=True).stderr[:200]
                web_logs = subprocess.run(["docker", "logs", web_name], capture_output=True, text=True).stderr[:200]
                msg = f"服务启动超时 api_ready={api_ready}({api_logs}) web_ready={web_ready}({web_logs})"
                for cid in ("t3.services_health", "t3.api_crud_and_validation", "t3.web_proxy_and_trace", "t3.cross_service_summary"):
                    checks[cid] = {"passed": False, "detail": msg}
                return _summarize(checks)

            # 1. 双服务健康、版本与首页
            h_errs: list[str] = []
            h_proc = subprocess.run(
                ["docker", "exec", api_name, "node", "health.mjs"],
                capture_output=True, text=True, timeout=10,
            )
            if h_proc.returncode != 0:
                h_errs.append(f"api health.mjs 失败 rc={h_proc.returncode}")
            st_as, hdr_as, body_as, _ = _http_req(api_base, "GET", "/status")
            if (st_as != 200 or not isinstance(body_as, dict)
                    or body_as.get("status") != "ok" or body_as.get("version") != "v2"
                    or hdr_as.get("x-service-version") != "v2"):
                h_errs.append(f"api /status 不符: st={st_as}, body={body_as}, hdr={hdr_as.get('x-service-version')}")
            st_ws, hdr_ws, body_ws, _ = _http_req(web_base, "GET", "/api/status")
            if st_ws != 200 or not isinstance(body_ws, dict) or body_ws.get("status") != "ok" or body_ws.get("version") != "v2":
                h_errs.append(f"web /api/status 不符: st={st_ws}, body={body_ws}")
            st_home, hdr_home, _, raw_home = _http_req(web_base, "GET", "/")
            if st_home != 200 or "v2" not in raw_home or hdr_home.get("x-service-version") != "v2":
                h_errs.append(f"web / 不符: st={st_home}, body={raw_home[:80]}, hdr={hdr_home.get('x-service-version')}")
            checks["t3.services_health"] = {
                "passed": len(h_errs) == 0,
                "detail": "api/web v2 状态与健康检查通过" if not h_errs else "; ".join(h_errs)[:380],
            }

            # 2. 直连 API CRUD 与参数校验
            api_errs: list[str] = []
            st_bad1, _, _, _ = _http_req(api_base, "POST", "/items", {"title": "   ", "priority": "normal"})
            if st_bad1 != 400:
                api_errs.append(f"空标题应返回 400，实际 {st_bad1}")
            st_bad2, _, _, _ = _http_req(api_base, "POST", "/items", {"title": "合法标题", "priority": "urgent"})
            if st_bad2 != 400:
                api_errs.append(f"非法 priority 应返回 400，实际 {st_bad2}")
            st_c, hdr_c, created, raw_c = _http_req(
                api_base, "POST", "/items",
                {"title": "巡检节点磁盘", "tag": "ops", "priority": "high"},
                headers={"X-Request-Id": "req-direct-1"},
            )
            item_id = created.get("id") if isinstance(created, dict) else None
            if st_c != 201 or item_id is None or created.get("priority") != "high" or created.get("tag") != "ops":
                api_errs.append(f"POST /items 失败: st={st_c}, body={raw_c[:160]}")
            elif hdr_c.get("x-request-id") != "req-direct-1":
                api_errs.append(f"API 未透传 X-Request-Id: {hdr_c.get('x-request-id')}")
            else:
                st_g, _, got, _ = _http_req(api_base, "GET", f"/items/{item_id}")
                if st_g != 200 or not isinstance(got, dict) or got.get("id") != item_id:
                    api_errs.append(f"GET /items/{item_id} 失败: st={st_g}")
                st_f, _, flist, _ = _http_req(api_base, "GET", "/items?tag=ops")
                if st_f != 200 or not isinstance(flist, dict) or flist.get("count") != 1:
                    api_errs.append(f"GET /items?tag=ops 不符: st={st_f}, body={flist}")
                st_d, _, _, _ = _http_req(api_base, "DELETE", f"/items/{item_id}")
                if st_d != 204:
                    api_errs.append(f"DELETE /items/{item_id} 应返回 204，实际 {st_d}")
                st_d2, _, _, _ = _http_req(api_base, "DELETE", f"/items/{item_id}")
                if st_d2 != 404:
                    api_errs.append(f"重复删除应返回 404，实际 {st_d2}")
            checks["t3.api_crud_and_validation"] = {
                "passed": len(api_errs) == 0,
                "detail": "API CRUD、筛选、校验与请求头透传通过" if not api_errs else "; ".join(api_errs)[:380],
            }

            # 3. 经 Web 代理的跨服务 CRUD、错误透传与 X-Request-Id
            proxy_errs: list[str] = []
            st_pbad, _, _, _ = _http_req(web_base, "POST", "/api/items", {"title": "", "priority": "normal"})
            if st_pbad != 400:
                proxy_errs.append(f"Web 代理非法请求应透传 400，实际 {st_pbad}")
            st_p404, _, _, _ = _http_req(web_base, "GET", "/api/items/999999")
            if st_p404 != 404:
                proxy_errs.append(f"Web 代理不存在 ID 应透传 404，实际 {st_p404}")
            st_pc1, hdr_pc1, item1, raw_pc1 = _http_req(
                web_base, "POST", "/api/items",
                {"title": "网关证书续期", "tag": "sec", "priority": "high"},
                headers={"X-Request-Id": "req-web-trace-42"},
            )
            st_pc2, _, item2, raw_pc2 = _http_req(
                web_base, "POST", "/api/items",
                {"title": "周报整理", "tag": "misc", "priority": "normal"},
            )
            id1 = item1.get("id") if isinstance(item1, dict) else None
            id2 = item2.get("id") if isinstance(item2, dict) else None
            if st_pc1 != 201 or id1 is None or st_pc2 != 201 or id2 is None:
                proxy_errs.append(f"Web POST /api/items 失败: st1={st_pc1}({raw_pc1[:120]}), st2={st_pc2}({raw_pc2[:120]})")
            else:
                if hdr_pc1.get("x-request-id") != "req-web-trace-42":
                    proxy_errs.append(f"Web 未透传 X-Request-Id: {hdr_pc1.get('x-request-id')}")
                st_pf, _, pf, _ = _http_req(web_base, "GET", "/api/items?tag=sec")
                if st_pf != 200 or not isinstance(pf, dict) or pf.get("count") != 1:
                    proxy_errs.append(f"Web GET /api/items?tag=sec 筛选失败: st={st_pf}, body={pf}")
                st_pg, _, pg, _ = _http_req(web_base, "GET", f"/api/items/{id1}")
                if st_pg != 200 or not isinstance(pg, dict) or pg.get("title") != "网关证书续期":
                    proxy_errs.append(f"Web GET /api/items/{id1} 失败: st={st_pg}")
            checks["t3.web_proxy_and_trace"] = {
                "passed": len(proxy_errs) == 0,
                "detail": "Web 跨服务代理、状态码与 X-Request-Id 透传通过" if not proxy_errs else "; ".join(proxy_errs)[:380],
            }

            # 4. 跨服务聚合接口 GET /api/summary 及删除后计数回落
            sum_errs: list[str] = []
            st_sum, _, summary, raw_sum = _http_req(web_base, "GET", "/api/summary")
            if st_sum != 200 or not isinstance(summary, dict):
                sum_errs.append(f"GET /api/summary 失败: st={st_sum}, body={raw_sum[:160]}")
            else:
                expected_fields = {
                    "web_version": "v2",
                    "api_version": "v2",
                    "api_status": "ok",
                }
                for k, v in expected_fields.items():
                    if summary.get(k) != v:
                        sum_errs.append(f"summary.{k} 应为 {v!r}，实际 {summary.get(k)!r}")
                if id1 is not None and id2 is not None:
                    if summary.get("item_count") != 2 or summary.get("high_priority_count") != 1:
                        sum_errs.append(
                            f"聚合计数不符: item_count={summary.get('item_count')}, high_priority_count={summary.get('high_priority_count')}"
                        )
                    st_del, _, _, _ = _http_req(web_base, "DELETE", f"/api/items/{id1}")
                    if st_del != 204:
                        sum_errs.append(f"Web DELETE /api/items/{id1} 应返回 204，实际 {st_del}")
                    st_sum2, _, summary2, _ = _http_req(web_base, "GET", "/api/summary")
                    if (st_sum2 != 200 or not isinstance(summary2, dict)
                            or summary2.get("item_count") != 1 or summary2.get("high_priority_count") != 0):
                        sum_errs.append(f"删除后聚合计数未实时回落: st={st_sum2}, body={summary2}")
            checks["t3.cross_service_summary"] = {
                "passed": len(sum_errs) == 0,
                "detail": "跨服务聚合 /api/summary 与实时回落通过" if not sum_errs else "; ".join(sum_errs)[:380],
            }
        finally:
            for cname in (web_name, api_name):
                subprocess.run(["docker", "rm", "-f", cname], capture_output=True, text=True, timeout=15)
            subprocess.run(["docker", "network", "rm", net_name], capture_output=True, text=True, timeout=15)

    return _summarize(checks)


def _summarize(checks: dict[str, dict[str, object]]) -> dict[str, object]:
    passed_ids = [cid for cid, item in checks.items() if item["passed"]]
    failed_ids = [cid for cid, item in checks.items() if not item["passed"]]
    return {
        "task_key": "T3",
        "passed": len(failed_ids) == 0,
        "passed_check_ids": passed_ids,
        "failed_check_ids": failed_ids,
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-dir", required=True, type=Path)
    args = parser.parse_args()
    result = run_acceptance(args.candidate_dir.resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
