"""离线检查 Actions 关联和丢响应恢复，不读取本机凭据。"""

import json
from unittest.mock import patch

import httpx
from pydantic import SecretStr, ValidationError

from modules.integration import github_actions as actions
from packages.contracts.p1.github_actions import API_VERSION, MAX_LOOKUPS, MAX_RUNS, ActionsTarget


def main():
    target = ActionsTarget(repository="example/notes", workflow_id=9, commit="a" * 40)
    try:
        ActionsTarget(**(target.model_dump() | {"repository": "chaceqc/CLOUDHELM"}))
    except ValidationError:
        pass
    else:
        raise AssertionError("不能将 CloudHelm 自身 CI 作为外部项目")

    repo = {"full_name": target.repository}
    run = dict(id=42, workflow_id=9, head_sha=target.commit, repository=repo, head_repository=repo,
               event="workflow_dispatch", display_title="CloudHelm op-1", status="completed", conclusion="failure")
    ref = f"refs/tags/cloudhelm-{target.commit}"
    tag = {"ref": ref, "object": {"type": "commit", "sha": target.commit}}
    page = {"total_count": 1, "workflow_runs": [run]}
    correlation_id = "op-1"
    calls = []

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
    print("Actions 离线检查通过，覆盖只读关联、丢响应反查、重复和缺失结果。")


if __name__ == "__main__":
    main()
