"""AUTO-01 双环境实测。在 WSL 本机用 Remote Agent 部署 PRE-02 静态站点。"""

from contextlib import ExitStack, closing
from functools import partial
from http.client import HTTPConnection
from importlib import import_module
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from pydantic import SecretStr

from modules.delivery.permit_clock import ExecutorClock
from modules.delivery.preauthorization import environment_authorization
from modules.projects.delivery_progress import delivery_progress
from packages.contracts.deployments.preauthorization import SetEnvironmentAuthorization
from packages.contracts.nodes.remote_channel import RemoteObservationRequest, RemotePoll
from tests.integration.delivery.deployment_authorization import SITE_QUOTA, _plans, _project, _worker
from tests.fixtures.task_project import PROJECT
from tests.e2e import universal_compose_release as compose_release
from tests.fixtures.hub import isolated_hub, services


def _build(site, tags):
    recipe = (site / "Dockerfile").read_text(encoding="utf-8")
    recipe = recipe.replace("FROM nodebase ", "FROM node:22.23.2-bookworm-slim ")
    recipe = recipe.replace("FROM nginxbase ", "FROM nginx:1.29-alpine ")
    tag = "cloudhelm-auto01-" + uuid4().hex + ":site"
    subprocess.run([
        "docker", "buildx", "build", "--network=none", "--pull=false", "--load", "--provenance=false",
        "--quiet", "-t", tag, "-f", "-", str(site),
    ], input=recipe, encoding="utf-8", check=True, timeout=120)
    tags.append(tag)
    image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", tag], encoding="utf-8")
    return {"site": (tag, image.strip())}


def _run_node(root, remote, staging, images, tags):
    _, target, token = staging
    credential = SecretStr(token)
    poll = RemotePoll(executor_instance=target.executor_instance, generation=target.generation)
    # 使用同进程的 Hub 入口，保留身份校验、现场上报、校时和每一步的许可。
    channel = SimpleNamespace(
        sample=partial(remote.sample, credential), report=partial(remote.report, credential),
        permit=partial(remote.permit, credential),
        observe=lambda obs: remote.observe(credential, RemoteObservationRequest(observation=obs)),
    )
    received = remote.poll(credential, poll)
    assert received.code == "original_operation", received.code
    deployment = received.deployment
    resources = SimpleNamespace(mount=root, parent="", verify=lambda req: {"available_bytes": req.disk_bytes},
                                authorize_network=lambda network, namespace: None)
    docker = compose_release.remote_docker.Docker(root / "docker")
    with ExitStack() as stack:
        ledger = stack.enter_context(closing(compose_release.remote_ledger.Ledger(
            root / "state", target.installation_id, initialize=True,
        )))
        backend = compose_release.remote_backend.Backend(ledger, docker, resources, channel)
        agent = import_module("services.remote-agent.runtime").Agent(ledger, channel, ExecutorClock(), backend, target)
        stack.callback(backend.loopback.close)
        backend.sync_hub_time(remote.bindings(credential, poll).hub_time)

        def load_site(*args, **kwargs):
            # 镜像已在本机构建，省去归档传输。后续步骤仍会核对加载的镜像 ID。
            compose_release._tag_local_images_for_plan(deployment, images, tags)
            return {"status": "succeeded", "image": images["site"][1]}

        with patch.object(backend, "_artifacts", load_site):
            result = agent.advance(deployment, received.issued_grant_ids)
        results = ledger.results(deployment.operation_id)
        assert result == "succeeded", [(r["step_id"], r["status"], r["reason_code"]) for r in results]
        health = results[-1]
        assert health["step_id"] == "health_verify" and health["health_samples"] >= 2
        assert deployment.plan.configuration.resources == SITE_QUOTA
        limits = docker.inspect(deployment.plan.binding.namespace + "-site")["HostConfig"]
        assert 0 < limits["Memory"] <= SITE_QUOTA.memory_mib * 1024**2
        assert 0 < limits["NanoCpus"] <= SITE_QUOTA.cpu_millicores * 1_000_000
        assert 0 < limits["PidsLimit"] <= SITE_QUOTA.pids
        port, = backend.loopback.active_ports(staging[0])
        with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as client:
            client.request("GET", "/")
            response = client.getresponse()
            assert response.status == 200 and "观星手册" in response.read().decode("utf-8")
        assert remote.poll(credential, poll).status == "idle"
        print(f"预授权环境完成 {len(results)} 步，健康检查采样 {health['health_samples']} 次，首页返回 200。")


def main():
    tags, namespaces = [], set()
    with TemporaryDirectory(prefix="ch-site-") as path, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=path):
        try:
            with isolated_hub() as source, services(*source) as hub:
                app, remote, _, delivery_id, scope, staging, production = _project(hub)
                images = _build(hub.directory / "static-site" / "site", tags)
                grant = environment_authorization(hub.api.normal, hub.actor, PROJECT, staging[0],
                    SetEnvironmentAuthorization(expected_revision=0, scope=scope), "auto-site")
                with _worker(source[0], hub):
                    approved = _plans(hub, app, delivery_id, "site", grant, production[0], images=images)
                    namespaces.add(approved.plan.value.binding.namespace)
                    _run_node(Path(path), remote, staging, images, tags)
                    view = delivery_progress(hub.api.control, hub.actor, PROJECT, delivery_id)
                    deployed, pending = view.deployments
                    target = next(item for item in app.list_targets(hub.actor, PROJECT).items
                                  if item.installation_id == staging[1].installation_id)
                    assert target.allocated_capacity == SITE_QUOTA and target.available_capacity == SITE_QUOTA
                    print("站点占用 500 毫核、256 MiB、1 GiB 磁盘配额和 64 个进程名额，安装还剩一半额度。")
                    assert deployed.state == "succeeded" and deployed.operation_id == approved.operation_id
                    assert pending.state == "approval_pending" and pending.operation_id is None
                    _, target, token = production
                    poll = RemotePoll(executor_instance=target.executor_instance, generation=target.generation)
                    assert remote.poll(SecretStr(token), poll).status == "idle"
                    print("同一版本在另一环境仍待审批，节点没有领到操作。")
        finally:
            print("本次清理", compose_release._cleanup_docker_resources(namespaces, tags))


if __name__ == "__main__":
    main()
