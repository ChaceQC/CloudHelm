#!/usr/bin/env python3
"""任务 T2（带登录与数据库迁移的全栈便签应用）独立验收脚本。

在隔离临时 PostgreSQL 库上执行真实线性 Alembic 迁移、启动真实 FastAPI/Uvicorn
后端进程做全流程鉴权与数据隔离 HTTP 校验，并在隔离 Node.js 22 容器中执行
TypeScript 类型检查与 Vite 前端构建校验。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

NODE_IMAGE = "node:22.23.2-bookworm-slim"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(
    base: str,
    method: str,
    path: str,
    payload: dict | None = None,
    token: str | None = None,
) -> tuple[int, object, str]:
    headers = {"Accept": "application/json"}
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(base + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
            status = resp.status
    except urllib.error.HTTPError as err:
        raw = err.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
        status = err.code
    parsed: object = None
    if raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
    return status, parsed, raw


def _wait_ready(base: str, proc: subprocess.Popen, timeout: float = 20.0) -> tuple[bool, str]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=2)
            return False, f"后端进程提前退出(rc={proc.returncode}): {(err or out)[-400:]}"
        try:
            st, _, _ = _http_json(base, "GET", "/health")
            if st == 200:
                return True, "ok"
        except Exception:
            pass
        time.sleep(0.25)
    return False, "等待后端 /health 200 超时"


def _start_backend(backend_dir: Path, python_bin: str, db_url: str, port: int) -> subprocess.Popen:
    env = dict(os.environ)
    env["DATABASE_URL"] = db_url
    env["AUTH_SECRET"] = "exp-t2-verification-signing-material-local-only"
    env["PYTHONPATH"] = str(backend_dir)
    return subprocess.Popen(
        [python_bin, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(backend_dir),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _stop_backend(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


def run_acceptance(
    candidate_dir: Path,
    *,
    database_url: str,
    backend_python: Path,
    frontend_node_modules: Path,
) -> dict[str, object]:
    checks: dict[str, dict[str, object]] = {}

    with tempfile.TemporaryDirectory(prefix="exp-t2-verify-") as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(
            candidate_dir,
            work,
            ignore=shutil.ignore_patterns(".venv", "node_modules", "__pycache__", "dist"),
        )
        backend_dir = work / "backend"
        frontend_dir = work / "frontend"

        # 1. 线性 Alembic 迁移与表结构校验
        env = dict(os.environ)
        env["DATABASE_URL"] = database_url
        env["PYTHONPATH"] = str(backend_dir)
        alembic_bin = str(backend_python.parent / "alembic")

        heads_proc = subprocess.run(
            [alembic_bin, "heads"],
            cwd=str(backend_dir), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        head_lines = [ln.strip() for ln in heads_proc.stdout.splitlines() if ln.strip()]
        mig_errors: list[str] = []
        if heads_proc.returncode != 0:
            mig_errors.append(f"alembic heads 失败: {(heads_proc.stderr or heads_proc.stdout)[-240:]}")
        elif len(head_lines) != 1:
            mig_errors.append(f"迁移链非单一 head: {head_lines}")

        if not mig_errors:
            up_proc = subprocess.run(
                [alembic_bin, "upgrade", "head"],
                cwd=str(backend_dir), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
            )
            if up_proc.returncode != 0:
                mig_errors.append(f"alembic upgrade head 失败: {(up_proc.stderr or up_proc.stdout)[-300:]}")

        if not mig_errors:
            schema_probe = (
                "import os, psycopg; "
                "url = os.environ['DATABASE_URL'].replace('postgresql+psycopg://', 'postgresql://'); "
                "conn = psycopg.connect(url); "
                "cur = conn.cursor(); "
                "cur.execute(\"SELECT column_name FROM information_schema.columns WHERE table_name='users'\"); "
                "ucols = sorted(r[0] for r in cur.fetchall()); "
                "cur.execute(\"SELECT column_name FROM information_schema.columns WHERE table_name='notes'\"); "
                "ncols = sorted(r[0] for r in cur.fetchall()); "
                "cur.execute('SELECT version_num FROM alembic_version'); "
                "vers = [r[0] for r in cur.fetchall()]; "
                "conn.close(); "
                "import json; print(json.dumps({'ucols': ucols, 'ncols': ncols, 'vers': vers}))"
            )
            probe_proc = subprocess.run(
                [str(backend_python), "-c", schema_probe],
                env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
            )
            if probe_proc.returncode != 0:
                mig_errors.append(f"表结构探查失败: {probe_proc.stderr[-240:]}")
            else:
                schema = json.loads(probe_proc.stdout)
                ucols = set(schema["ucols"])
                ncols = set(schema["ncols"])
                for req_col in ("id", "username", "password_hash", "created_at"):
                    if req_col not in ucols:
                        mig_errors.append(f"users 表缺少列 {req_col}")
                for req_col in ("owner_id", "pinned"):
                    if req_col not in ncols:
                        mig_errors.append(f"notes 表缺少列 {req_col}")
                if not schema["vers"] or schema["vers"] == ["0002_add_updated_at_index"]:
                    mig_errors.append(f"未推进到新增迁移版本: {schema['vers']}")

        checks["t2.alembic_linear_migration"] = {
            "passed": len(mig_errors) == 0,
            "detail": "线性迁移与 users/notes 表结构核验通过" if not mig_errors else "; ".join(mig_errors),
        }

        # 2 & 3. 真实启动 FastAPI 后端进程测试鉴权、用户隔离、置顶排序与重启持久化
        auth_errors: list[str] = []
        notes_errors: list[str] = []
        if mig_errors:
            auth_errors.append("前置数据库迁移未通过，无法运行后端接口验收")
            notes_errors.append("前置数据库迁移未通过，无法运行便签与持久化验收")
        else:
            port1 = _free_port()
            base1 = f"http://127.0.0.1:{port1}"
            proc1 = _start_backend(backend_dir, str(backend_python), database_url, port1)
            token_a = None
            token_b = None
            pinned_id = None
            normal_id = None
            try:
                ok, reason = _wait_ready(base1, proc1)
                if not ok:
                    auth_errors.append(reason)
                    notes_errors.append(reason)
                else:
                    st_ready, _, _ = _http_json(base1, "GET", "/ready")
                    if st_ready != 200:
                        auth_errors.append(f"/ready 应返回 200，实际 {st_ready}")

                    # 未认证拦截
                    st_unauth, _, _ = _http_json(base1, "GET", "/api/notes")
                    if st_unauth != 401:
                        auth_errors.append(f"匿名访问 /api/notes 应返回 401，实际 {st_unauth}")
                    st_me_unauth, _, _ = _http_json(base1, "GET", "/api/auth/me")
                    if st_me_unauth != 401:
                        auth_errors.append(f"匿名访问 /api/auth/me 应返回 401，实际 {st_me_unauth}")

                    # 注册用户 A
                    st_reg_a, body_reg_a, raw_reg_a = _http_json(
                        base1, "POST", "/api/auth/register", {"username": "alice_exp", "password": "secret-pass-a"},
                    )
                    if st_reg_a != 201 or not isinstance(body_reg_a, dict) or not body_reg_a.get("token"):
                        auth_errors.append(f"注册用户 A 失败: status={st_reg_a}, body={raw_reg_a[:180]}")
                    else:
                        token_a = str(body_reg_a["token"])
                        if "password_hash" in raw_reg_a or "secret-pass-a" in raw_reg_a:
                            auth_errors.append("注册响应泄露敏感密码字段")

                    # 重复注册 409
                    st_dup, _, _ = _http_json(
                        base1, "POST", "/api/auth/register", {"username": "alice_exp", "password": "secret-pass-a"},
                    )
                    if st_dup != 409:
                        auth_errors.append(f"重复注册应返回 409，实际 {st_dup}")

                    # 错密码登录 401 & 正确登录 200
                    st_bad_login, _, _ = _http_json(
                        base1, "POST", "/api/auth/login", {"username": "alice_exp", "password": "wrong-password"},
                    )
                    if st_bad_login != 401:
                        auth_errors.append(f"错密码登录应返回 401，实际 {st_bad_login}")
                    st_login, body_login, _ = _http_json(
                        base1, "POST", "/api/auth/login", {"username": "alice_exp", "password": "secret-pass-a"},
                    )
                    if st_login != 200 or not isinstance(body_login, dict) or not body_login.get("token"):
                        auth_errors.append(f"正确登录失败: status={st_login}")
                    else:
                        token_a = str(body_login["token"])

                    if token_a:
                        st_me, body_me, _ = _http_json(base1, "GET", "/api/auth/me", token=token_a)
                        if st_me != 200 or not isinstance(body_me, dict) or body_me.get("username") != "alice_exp":
                            auth_errors.append(f"/api/auth/me 校验失败: status={st_me}, body={body_me}")

                    # 注册用户 B 并验证隔离
                    st_reg_b, body_reg_b, _ = _http_json(
                        base1, "POST", "/api/auth/register", {"username": "bob_exp", "password": "secret-pass-b"},
                    )
                    if st_reg_b == 201 and isinstance(body_reg_b, dict) and body_reg_b.get("token"):
                        token_b = str(body_reg_b["token"])
                    else:
                        auth_errors.append(f"注册用户 B 失败: status={st_reg_b}")

                    if token_a and token_b:
                        st_c1, n1, raw_n1 = _http_json(
                            base1, "POST", "/api/notes",
                            {"title": "普通便签", "body": "内容一", "pinned": False},
                            token=token_a,
                        )
                        st_c2, n2, raw_n2 = _http_json(
                            base1, "POST", "/api/notes",
                            {"title": "置顶便签", "body": "内容二", "pinned": True},
                            token=token_a,
                        )
                        if st_c1 != 201 or not isinstance(n1, dict) or st_c2 != 201 or not isinstance(n2, dict):
                            notes_errors.append(f"创建便签失败: c1={st_c1}({raw_n1[:120]}), c2={st_c2}({raw_n2[:120]})")
                        else:
                            normal_id = n1.get("id")
                            pinned_id = n2.get("id")
                            if n1.get("pinned") is not False or n2.get("pinned") is not True:
                                notes_errors.append(f"pinned 字段返回值不符: n1={n1.get('pinned')}, n2={n2.get('pinned')}")

                            # 用户 B 不可读写用户 A 便签
                            st_b_list, b_list, _ = _http_json(base1, "GET", "/api/notes", token=token_b)
                            if st_b_list != 200 or not isinstance(b_list, list) or len(b_list) != 0:
                                auth_errors.append(f"用户 B 看到非本人便签: status={st_b_list}, count={len(b_list) if isinstance(b_list, list) else -1}")
                            st_b_get, _, _ = _http_json(base1, "GET", f"/api/notes/{pinned_id}", token=token_b)
                            if st_b_get not in (403, 404):
                                auth_errors.append(f"用户 B 读取 A 便签未拦截: status={st_b_get}")
                            st_b_del, _, _ = _http_json(base1, "DELETE", f"/api/notes/{pinned_id}", token=token_b)
                            if st_b_del not in (403, 404):
                                auth_errors.append(f"用户 B 删除 A 便签未拦截: status={st_b_del}")

                            # 验证置顶排序 pinned DESC, id ASC
                            st_list, a_list, _ = _http_json(base1, "GET", "/api/notes", token=token_a)
                            if st_list != 200 or not isinstance(a_list, list) or len(a_list) < 2:
                                notes_errors.append(f"查询用户 A 便签列表失败: status={st_list}")
                            else:
                                if a_list[0].get("id") != pinned_id or a_list[1].get("id") != normal_id:
                                    notes_errors.append(f"排序未满足置顶优先: {[x.get('id') for x in a_list]}")

                            # 验证 PATCH 更新 pinned 与标题校验 422
                            st_patch, patched, _ = _http_json(
                                base1, "PATCH", f"/api/notes/{normal_id}", {"pinned": True}, token=token_a,
                            )
                            if st_patch != 200 or not isinstance(patched, dict) or patched.get("pinned") is not True:
                                notes_errors.append(f"PATCH 更新 pinned 失败: status={st_patch}")
                            st_bad_title, _, _ = _http_json(
                                base1, "POST", "/api/notes", {"title": "   ", "body": ""}, token=token_a,
                            )
                            if st_bad_title != 422:
                                notes_errors.append(f"空白标题应返回 422，实际 {st_bad_title}")
            finally:
                _stop_backend(proc1)

            # 重启全新后端进程验证 PostgreSQL 真实持久化
            if not auth_errors and not notes_errors and pinned_id is not None:
                port2 = _free_port()
                base2 = f"http://127.0.0.1:{port2}"
                proc2 = _start_backend(backend_dir, str(backend_python), database_url, port2)
                try:
                    ok2, reason2 = _wait_ready(base2, proc2)
                    if not ok2:
                        notes_errors.append("重启后启动失败: " + reason2)
                    else:
                        st_relogin, relogin_body, _ = _http_json(
                            base2, "POST", "/api/auth/login", {"username": "alice_exp", "password": "secret-pass-a"},
                        )
                        if st_relogin != 200 or not isinstance(relogin_body, dict) or not relogin_body.get("token"):
                            notes_errors.append(f"重启后重新登录失败: status={st_relogin}")
                        else:
                            st_list2, list2, _ = _http_json(
                                base2, "GET", "/api/notes", token=str(relogin_body["token"]),
                            )
                            ids2 = [item.get("id") for item in list2] if isinstance(list2, list) else []
                            if st_list2 != 200 or pinned_id not in ids2 or normal_id not in ids2:
                                notes_errors.append(f"重启后未读回已落库便签: status={st_list2}, ids={ids2}")
                finally:
                    _stop_backend(proc2)

        checks["t2.auth_and_isolation"] = {
            "passed": len(auth_errors) == 0,
            "detail": "注册、登录、/me 与跨用户数据隔离通过" if not auth_errors else "; ".join(auth_errors)[:420],
        }
        checks["t2.notes_pinned_and_persistence"] = {
            "passed": len(notes_errors) == 0,
            "detail": "置顶排序、字段校验与重启持久化通过" if not notes_errors else "; ".join(notes_errors)[:420],
        }

        # 4. 前端 TypeScript 类型检查、Vite 打包与前端接口对接校验
        fe_errors: list[str] = []
        if not (frontend_dir / "src" / "api.ts").is_file() or not (frontend_dir / "src" / "App.tsx").is_file():
            fe_errors.append("缺少 frontend/src/api.ts 或 App.tsx")
        else:
            api_src = (frontend_dir / "src" / "api.ts").read_text(encoding="utf-8", errors="replace")
            app_src = (frontend_dir / "src" / "App.tsx").read_text(encoding="utf-8", errors="replace")
            combined_fe = api_src + "\n" + app_src
            if "/api/auth" not in combined_fe or "login" not in combined_fe:
                fe_errors.append("前端源码缺少登录接口 /api/auth/login 对接")
            if "/api/auth" not in combined_fe or "register" not in combined_fe:
                fe_errors.append("前端源码缺少注册接口 /api/auth/register 对接")
            for marker in ("Authorization", "pinned"):
                if marker not in combined_fe:
                    fe_errors.append(f"前端源码缺少必要对接标记 {marker}")

            build_proc = subprocess.run(
                [
                    "docker", "run", "--rm", "--network", "none",
                    "-u", f"{os.getuid()}:{os.getgid()}",
                    "-v", f"{frontend_dir}:/app:rw",
                    "-v", f"{frontend_node_modules}:/app/node_modules:rw",
                    "-w", "/app",
                    NODE_IMAGE,
                    "sh", "-lc", "node ./node_modules/typescript/bin/tsc --noEmit && node ./node_modules/vite/bin/vite.js build",
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
            )
            if build_proc.returncode != 0:
                fe_errors.append(
                    f"前端构建失败(rc={build_proc.returncode}): {(build_proc.stderr or build_proc.stdout)[-360:]}"
                )
            elif not (frontend_dir / "dist" / "index.html").is_file():
                fe_errors.append("前端构建未生成 dist/index.html")

        checks["t2.frontend_build_and_contract"] = {
            "passed": len(fe_errors) == 0,
            "detail": "前端 tsc --noEmit + vite build 及鉴权/置顶契约校验通过" if not fe_errors else "; ".join(fe_errors)[:420],
        }

    return _summarize(checks)


def _summarize(checks: dict[str, dict[str, object]]) -> dict[str, object]:
    passed_ids = [cid for cid, item in checks.items() if item["passed"]]
    failed_ids = [cid for cid, item in checks.items() if not item["passed"]]
    return {
        "task_key": "T2",
        "passed": len(failed_ids) == 0,
        "passed_check_ids": passed_ids,
        "failed_check_ids": failed_ids,
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-dir", required=True, type=Path)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--backend-python", required=True, type=Path)
    parser.add_argument("--frontend-node-modules", required=True, type=Path)
    args = parser.parse_args()
    result = run_acceptance(
        args.candidate_dir.resolve(),
        database_url=args.database_url,
        backend_python=args.backend_python.resolve(),
        frontend_node_modules=args.frontend_node_modules.resolve(),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
