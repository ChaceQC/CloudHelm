"""离线检查 GitHub / GHE Actions 关联、自定义配置与丢响应恢复，不读取本机凭据。"""

from datetime import UTC, datetime, timedelta
import json
from unittest.mock import patch

import httpx
from pydantic import SecretStr, ValidationError

from modules.integration import github_actions as actions
from packages.contracts.integration.actions import API_VERSION, ActionsTarget, MAX_LOOKUPS, MAX_RUNS


def _check_contract_validation() -> None:
    base = ActionsTarget(repository="example/notes", workflow_id=9, commit="a" * 40)
    for bad in (
        {"repository": "chaceqc/CLOUDHELM"},
        {"api_base_url": "http://ghe.example.test/api/v3"},
        {"api_base_url": "https://ghe.example.test/api/v3?x=1"},
        {"ref": "release/../main"},
        {"ref": "bad ref"},
    ):
        try:
            ActionsTarget(**(base.model_dump() | bad))
        except ValidationError:
            pass
        else:
            raise AssertionError(f"ActionsTarget 应拒绝非法配置: {bad}")

    ghe = ActionsTarget(
        repository="enterprise/app", workflow_id=12, commit="b" * 40,
        api_base_url="https://ghe.example.test/api/v3/",
    )
    assert ghe.api_base_url == "https://ghe.example.test/api/v3"
    local = ActionsTarget(
        repository="enterprise/app", workflow_id=12, commit="b" * 40,
        api_base_url="http://127.0.0.1:8080/api/v3/",
    )
    assert local.api_base_url == "http://127.0.0.1:8080/api/v3"


def _check_default_github_actions() -> None:
    target = ActionsTarget(repository="example/notes", workflow_id=9, commit="a" * 40)
    repo = {"full_name": target.repository}
    run = dict(id=42, workflow_id=9, head_sha=target.commit, repository=repo, head_repository=repo,
               event="workflow_dispatch", display_title="CloudHelm op-1", status="completed", conclusion="failure")
    ref = f"refs/tags/cloudhelm-{target.commit}"
    tag = {"ref": ref, "object": {"type": "commit", "sha": target.commit}}
    page = {"total_count": 1, "workflow_runs": [run]}
    correlation_id = "op-1"
    calls = []
    detail = run

    def respond(request):
        assert request.url.host == "api.github.com" and request.url.scheme == "https"
        assert request.headers["X-GitHub-Api-Version"] == API_VERSION
        role = "DISPATCH" if request.method == "POST" else "READ"
        assert request.headers["Authorization"] == f"Bearer CLOUDHELM_ACTIONS_{role}_TOKEN_FILE"
        path = request.url.path.removeprefix("/repos/example/notes/")
        calls.append(request.method)
        if request.method == "POST":
            assert path == "actions/workflows/9/dispatches"
            assert json.loads(request.content) == {"ref": ref, "inputs": {"cloudhelm_id": correlation_id}}
            raise httpx.ReadTimeout("模拟 GitHub 已接收请求，但响应丢失")
        if path == f"git/ref/tags/cloudhelm-{target.commit}":
            return httpx.Response(200, json=tag)
        if path == "actions/workflows/9/runs":
            assert dict(request.url.params) == dict(event="workflow_dispatch", head_sha=target.commit,
                                                    per_page=str(MAX_RUNS))
            return httpx.Response(200, json=page)
        assert path == "actions/runs/42"
        return httpx.Response(200, json=detail)

    transport = httpx.MockTransport(respond)
    with patch.object(actions, "_token", SecretStr), patch.object(actions, "LOOKUP_INTERVAL_SECONDS", 0):
        for change in (dict(id=43), dict(workflow_id=10), dict(head_sha="b" * 40),
                       dict(repository={"full_name": "example/other"}), dict(head_repository={"full_name": "fork/notes"})):
            detail = run | change
            result = actions.read_run(target, 42, transport=transport)
            assert result.state == "unverified" and result.run_id is None
        detail = run
        result = actions.read_run(target, 42, transport=transport)
        assert result.state == "matched" and result.run_id == 42 and result.conclusion == "failure"
        calls.clear()
        assert actions.dispatch(target, correlation_id, transport=transport) == result
        assert calls == ["GET", "POST", "GET", "GET"]
        assert actions.lookup_dispatch(target, "op-1", transport=transport) == result
        page = {"total_count": 2, "workflow_runs": [run, run | {"id": 43}]}
        assert actions.lookup_dispatch(target, "op-1", transport=transport).reason == "multiple_runs"
        page = {"total_count": MAX_RUNS + 1, "workflow_runs": [run]}
        assert actions.lookup_dispatch(target, "op-1", transport=transport).reason == "lookup_limit"
        tag["object"]["sha"] = "b" * 40
        assert actions.dispatch(target, "wrong-tag", transport=transport).reason == "tag_mismatch"
        assert calls.count("POST") == 1
        calls.clear()
        tag["object"]["sha"] = target.commit
        page = {"total_count": 0, "workflow_runs": []}
        correlation_id = "op-2"
        result = actions.dispatch(target, correlation_id, transport=transport)
        assert result.state == "manual_review" and result.reason == "missing_run"
        assert calls == ["GET", "POST"] + ["GET"] * MAX_LOOKUPS


def _check_ghe_custom_ref_and_inputs() -> None:
    commit = "c" * 40
    target = ActionsTarget(
        repository="enterprise/service",
        workflow_id=77,
        commit=commit,
        api_base_url="https://ghe.example.test/api/v3",
        ref="release/v2",
        correlation_input="trace_id",
        title_prefix="ReleaseCheck ",
        inputs={"env": "staging", "suite": "e2e"},
    )
    repo = {"full_name": target.repository}
    run = dict(
        id=901, workflow_id=77, head_sha=commit, repository=repo, head_repository=repo,
        event="workflow_dispatch", display_title="ReleaseCheck ghe-op-1",
        status="completed", conclusion="success",
    )
    ref_status = 200
    ref_payload = {"ref": "refs/heads/release/v2", "object": {"type": "commit", "sha": commit}}
    dispatched_bodies: list[dict] = []

    def respond(request):
        assert request.url.scheme == "https" and request.url.host == "ghe.example.test"
        prefix = "/api/v3/repos/enterprise/service/"
        assert request.url.path.startswith(prefix), request.url.path
        path = request.url.path.removeprefix(prefix)
        if request.method == "POST":
            assert path == "actions/workflows/77/dispatches"
            dispatched_bodies.append(json.loads(request.content))
            return httpx.Response(204)
        if path == "git/ref/heads/release/v2":
            if ref_status != 200:
                return httpx.Response(ref_status, json={"message": "Not Found"})
            return httpx.Response(200, json=ref_payload)
        if path == "actions/workflows/77/runs":
            return httpx.Response(200, json={"total_count": 1, "workflow_runs": [run]})
        assert path == "actions/runs/901"
        return httpx.Response(200, json=run)

    transport = httpx.MockTransport(respond)
    with patch.object(actions, "_token", SecretStr), patch.object(actions, "LOOKUP_INTERVAL_SECONDS", 0):
        # 1. ref_unavailable（404）
        ref_status = 404
        res = actions.dispatch(target, "ghe-op-unavail", transport=transport)
        assert res.state == "rejected" and res.reason == "ref_unavailable" and not dispatched_bodies

        # 2. ref_mismatch（commit 不匹配与 ref 名不匹配）
        ref_status = 200
        ref_payload = {"ref": "refs/heads/release/v2", "object": {"type": "commit", "sha": "d" * 40}}
        res = actions.dispatch(target, "ghe-op-badsha", transport=transport)
        assert res.state == "rejected" and res.reason == "ref_mismatch" and not dispatched_bodies

        ref_payload = {"ref": "refs/heads/other", "object": {"type": "commit", "sha": commit}}
        res = actions.dispatch(target, "ghe-op-badref", transport=transport)
        assert res.state == "rejected" and res.reason == "ref_mismatch" and not dispatched_bodies

        # 3. 正常派发自定义 ref + 自定义 inputs + correlation_input
        ref_payload = {"ref": "refs/heads/release/v2", "object": {"type": "commit", "sha": commit}}
        res = actions.dispatch(target, "ghe-op-1", transport=transport)
        assert res.state == "matched" and res.run_id == 901 and res.conclusion == "success"
        assert dispatched_bodies[-1] == {
            "ref": "refs/heads/release/v2",
            "inputs": {"env": "staging", "suite": "e2e", "trace_id": "ghe-op-1"},
        }

        # 4. correlation_input=None 时仅透传自定义 inputs
        target_no_corr = target.model_copy(update={"correlation_input": None, "title_prefix": ""})
        res2 = actions.dispatch(target_no_corr, "ghe-op-nocorr", transport=transport)
        assert res2.state == "matched" and res2.run_id == 901
        assert dispatched_bodies[-1] == {
            "ref": "refs/heads/release/v2",
            "inputs": {"env": "staging", "suite": "e2e"},
        }


def _check_empty_title_prefix_window_matching() -> None:
    commit = "e" * 40
    target = ActionsTarget(
        repository="enterprise/window-app",
        workflow_id=88,
        commit=commit,
        api_base_url="https://ghe.example.test/api/v3",
        ref="refs/tags/v2.0.0",
        correlation_input=None,
        title_prefix="",
    )
    repo = {"full_name": target.repository}
    anchor = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    run_in_window = dict(
        id=301, workflow_id=88, head_sha=commit, repository=repo, head_repository=repo,
        event="workflow_dispatch", display_title="Custom CI Pipeline",
        status="completed", conclusion="success",
        created_at=(anchor + timedelta(seconds=20)).isoformat().replace("+00:00", "Z"),
    )
    run_second_in_window = dict(
        run_in_window, id=302,
        created_at=(anchor + timedelta(minutes=2)).isoformat().replace("+00:00", "Z"),
    )
    run_too_old = dict(
        run_in_window, id=303,
        created_at=(anchor - timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
    )
    run_too_new = dict(
        run_in_window, id=304,
        created_at=(anchor + timedelta(minutes=30)).isoformat().replace("+00:00", "Z"),
    )
    tag_oid = "f" * 40
    current_runs = [run_in_window, run_too_old, run_too_new]
    runs_by_id = {item["id"]: item for item in (run_in_window, run_second_in_window, run_too_old, run_too_new)}

    def respond(request):
        prefix = "/api/v3/repos/enterprise/window-app/"
        path = request.url.path.removeprefix(prefix)
        if request.method == "POST":
            assert path == "actions/workflows/88/dispatches"
            assert json.loads(request.content) == {"ref": "refs/tags/v2.0.0"}
            return httpx.Response(204)
        if path == "git/ref/tags/v2.0.0":
            return httpx.Response(200, json={"ref": "refs/tags/v2.0.0", "object": {"type": "tag", "sha": tag_oid}})
        if path == f"git/tags/{tag_oid}":
            return httpx.Response(200, json={"sha": tag_oid, "object": {"type": "commit", "sha": commit}})
        if path == "actions/workflows/88/runs":
            return httpx.Response(200, json={"total_count": len(current_runs), "workflow_runs": current_runs})
        run_id = int(path.removeprefix("actions/runs/"))
        return httpx.Response(200, json=runs_by_id[run_id])

    transport = httpx.MockTransport(respond)
    with patch.object(actions, "_token", SecretStr), patch.object(actions, "LOOKUP_INTERVAL_SECONDS", 0):
        # 1. 空 title_prefix 按时间窗口精准过滤，仅命中窗口内的 301（忽略窗口外 303/304），且支持附注标签解析
        res = actions.dispatch(target, "win-1", dispatched_at=anchor, transport=transport)
        assert res.state == "matched" and res.run_id == 301 and res.conclusion == "success"

        # 2. 窗口内无候选 -> missing_run
        current_runs = [run_too_old, run_too_new]
        res_miss = actions.lookup_dispatch(target, "win-2", dispatched_at=anchor, transport=transport)
        assert res_miss.state == "manual_review" and res_miss.reason == "missing_run"

        # 3. 窗口内多条候选 -> multiple_runs
        current_runs = [run_in_window, run_second_in_window]
        res_multi = actions.lookup_dispatch(target, "win-3", dispatched_at=anchor, transport=transport)
        assert res_multi.state == "manual_review" and res_multi.reason == "multiple_runs"


def main():
    _check_contract_validation()
    _check_default_github_actions()
    _check_ghe_custom_ref_and_inputs()
    _check_empty_title_prefix_window_matching()
    print("Actions 离线检查通过，覆盖默认 GitHub、GHE 自定义 API/ref/inputs、空 title_prefix 时间窗口与异常恢复。")


if __name__ == "__main__":
    main()
