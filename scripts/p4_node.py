"""P4 跨机演练和 P5 机内检查。在本次安装的私有目录中启动、检查、备份、恢复或清理。"""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
import traceback
from contextlib import closing, redirect_stdout
from datetime import UTC, datetime
from importlib import import_module
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

from modules.delivery.permit_clock import ExecutorClock
from modules.delivery.release_recipe import delivery_digest
from modules.platform_paths import observed_host_id
from packages.contracts.p1.delivery_records import EnvironmentBinding, TargetRegistration
from packages.contracts.p1.migration_chain import NOTES_TITLE_HEAD, REFERENCE_HEAD
from packages.contracts.p1.remote_delivery import RemotePlan
from scripts.p4_delivery_check import LocalResources, database_facts, local, request
from scripts.p4_integrated import TargetBackend, channel, check_frontend, ledger, runtime
from scripts.stack_runtime_io import write_private_file

containers = import_module("services.remote-agent.containers")


class TrialDocker(local._RunnerDocker):
    def api(self, method, path, payload=None, **options):
        if method == "POST" and path == "/networks/create" and os.environ.get("P4_NODE_SUBNET"):
            # 只为本次安装创建项目内部网桥，不更改宿主 Docker 的地址池和其他网络。
            assert payload["Internal"] and payload["Labels"]["cloudhelm.installation"] == self.group.binding
            payload["IPAM"] = {"Driver": "default", "Config": [{"Subnet": os.environ["P4_NODE_SUBNET"]}]}
        if method == "POST" and path.endswith("/restart?t=20"):
            # 仅本轮停机演练记录调用次数。Docker 已成功，第一次响应在交给 Agent 前丢失。
            trace = self.directory / "p5-restart"
            if trace.exists():
                backend, *calls = trace.read_text(encoding="utf-8").splitlines()
                assert path == f"/containers/{backend}/restart?t=20"
                result = super().api(method, path, payload, **options)
                with trace.open("a", encoding="utf-8") as out:
                    print(datetime.now(UTC).isoformat(), file=out)
                if not calls:
                    raise ledger.RemoteError("remote_docker_connection_unresolved")
                return result
        return super().api(method, path, payload, **options)


def report(status, **fields):
    print(json.dumps({"at": datetime.now(UTC).isoformat(), "status": status, **fields}), flush=True)


class TrialChannel(channel.Channel):
    def observe(self, observation, *, probe=None, evidence=()):
        # 两机 UTC 相差约 2 秒。延后发送原观测，保留采样时间和 Hub 的时效检查。
        time.sleep(4)
        return super().observe(observation, probe=probe, evidence=evidence)


def serve(root, binding, docker):
    target = TargetRegistration.model_validate_json((root / "target.json").read_bytes())
    if (target.installation_id, target.target_id) != (binding.installation_id, binding.target_id):
        raise ledger.RemoteError("remote_installation_lineage_mismatch")
    if target.physical_host_id != observed_host_id():
        raise ledger.RemoteError("target_physical_host_mismatch")
    target = target.model_copy(update={"executor_instance": "remote-" + uuid4().hex})
    directory = root / "state"
    initialize = not directory.exists()
    port = int(os.environ.get("P4_NODE_PORT", "58089"))
    with (closing(ledger.Ledger(directory, target.installation_id, initialize=initialize)) as book,
          closing(TrialChannel(f"https://127.0.0.1:{port}", root / "credential", verify=str(root / "ca.crt"))) as remote):
        remote.client.headers["Connection"] = "close"
        resources = LocalResources(root, docker, binding)
        scenario = os.environ.get("DELIVERY_SCENARIO")
        if os.environ.get("SITE_DESKTOP") == "1" or scenario in ("pair", "shared"):
            from .p4_delivery_check import local

            class SiteBackend(local.Backend):
                _artifacts = TargetBackend._artifacts

                def _wait_dependencies(self, deployment, role, *, replaced):
                    if (scenario == "shared" and not deployment.plan.recovery_of and role == "web" and replaced):
                        # 仅在共享镜像首装演练中，先停掉刚启动的 API，核对入口不会继续启动。
                        name = deployment.plan.binding.namespace + "-api"
                        assert docker.inspect(name)["Config"]["Labels"]["cloudhelm.operation"] == deployment.operation_id
                        docker.api("POST", "/containers/" + name + "/stop?t=2", expected=(204,))
                    return super()._wait_dependencies(deployment, role, replaced=replaced)

            backend = SiteBackend(book, docker, resources, remote)
        else:
            if scenario == "renamed":
                from scripts.multi_service.faults import UpgradeBackend
                backend = UpgradeBackend(book, docker, resources, remote, "store")
            else:
                backend = TargetBackend(book, docker, resources, remote)
            secrets = directory / "application.json"
            if initialize:
                write_private_file(secrets, json.dumps(backend._values))
            else:
                backend._values = json.loads(channel.read_private(secrets))
        agent = runtime.Agent(book, remote, ExecutorClock(), backend, target)
        report("waiting_enrollment", kind="remote_executor_started", target_id=target.target_id,
            installation_id=target.installation_id, executor_instance=target.executor_instance,
            physical_host_id=target.physical_host_id, generation=target.generation)
        with closing(backend.loopback):
            while True:
                try:
                    # 同一进程保留未发出的结果，断线后由 Agent 查询原操作。
                    report(agent.run_once())
                except channel.RemoteChannelError as error:
                    report("waiting_authorization_or_reconciliation", code=error.code, action=error.action)
                time.sleep(0.5)


def check(docker, deployment):
    namespace = deployment.plan.binding.namespace
    postgres = docker.inspect(namespace + "-postgres")
    expected = deployment.plan.step_inputs["health_verify"]["database_revision"]
    actual = containers.database_revision(docker, namespace + "-postgres")
    assert actual == expected
    evidence = {}
    if expected == NOTES_TITLE_HEAD:
        _, xmin, oid = database_facts(docker, namespace)
        evidence.update(xmin=xmin, index_oid=oid)
    before = request("/api/notes")
    payload = {"title": "跨机部署检查", "body": uuid4().hex}
    note = request("/api/notes", payload, 201)
    assert payload.items() <= note.items()
    assert request("/api/notes") == [*before, note]
    report("checked", namespace=namespace, database_revision=actual, postgres=postgres["Id"],
        notes=len(before) + 1, notes_digest=delivery_digest([*before, note]), **evidence)


def trial_services(docker, deployment, containers_by_role, *, postgres):
    plan = deployment.plan
    expected = plan.step_inputs["service_update"]["expected_loaded_image_ids"]
    services = {}
    for role, container_id in containers_by_role.items():
        actual = docker.inspect(container_id)
        origin = postgres if role == "postgres" else deployment
        assert actual["Config"]["Labels"]["cloudhelm.operation"] == origin.operation_id
        assert actual["HostConfig"]["CgroupParent"] == docker.group.unit
        assert actual["State"]["Status"] == "running" and actual["Image"] == expected[role]
        services[role] = dict(id=container_id, image=actual["Image"], started_at=actual["State"]["StartedAt"])
    revision = containers.database_revision(docker, plan.binding.namespace + "-postgres")
    assert revision == plan.step_inputs["health_verify"]["database_revision"] == REFERENCE_HEAD
    return dict(services=services, database_revision=revision, deployment_id=deployment.operation_id,
                release_id=plan.release_id, source_commit=deployment.manifest.source_commit)


def restart_trial(docker, deployment, containers_by_role, restarts, *, stop):
    plan = deployment.plan
    fields = trial_services(docker, deployment, containers_by_role, postgres=deployment)
    trace = docker.directory / "p5-restart"
    backend = fields["services"]["backend"]["id"]
    if stop:
        # 只允许在本轮任务的原部署上注入一次故障，按已核对的容器 ID 停机。
        assert not restarts and json.load(sys.stdin) == dict(binding=plan.binding.model_dump(mode="json"),
            task_id=deployment.manifest.task_id, deployment_id=deployment.operation_id)
        if not write_private_file(trace, backend + "\n"):
            raise ledger.RemoteError("p5_restart_already_attempted")
        docker.api("POST", f"/containers/{backend}/stop?t=10", expected=(204,))
        assert docker.inspect(backend)["State"]["Status"] == "exited"
        return report("backend_stopped", **fields)
    original, *calls = trace.read_text(encoding="utf-8").splitlines()
    operation, = restarts
    assert restarts[operation] == "succeeded" and original == backend and len(calls) == 1
    report("restart_verified", **fields, operation_id=operation, docker_restart_calls=calls)


def snapshot(root, docker, deployment):
    from scripts.p4_node_seal import seal_file
    from scripts.p4_notes_data import dump_notes

    namespace = deployment.plan.binding.namespace
    # 已核对本次安装和容器归属。停掉业务入口和唯一写入端，只留数据库供导出。
    for role in ("frontend", "backend"):
        docker.api("POST", f"/containers/{namespace}-{role}/stop?t=10", expected=(204,))
    revision, _, _ = database_facts(docker, namespace)
    with TemporaryDirectory(dir=root) as temp:
        dump_notes(docker, namespace, Path(temp))
        source = Path(temp) / "notes.json"
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        seal_file(source, root / "notes.age", sys.stdin.buffer.read())
    report("saved", project_id=deployment.manifest.project_id, release_id=deployment.manifest.release_id,
           operation_id=deployment.operation_id, installation_id=deployment.plan.binding.installation_id,
           database_revision=revision, sha256=digest)


def restore(root, docker, deployment):
    from scripts.p4_notes_data import restore_notes

    # SSH 标准输入首行描述新安装的部署，后续字节是源端导出的 notes.json。
    metadata = json.loads(sys.stdin.buffer.readline().decode("utf-8"))
    data = sys.stdin.buffer.read()
    binding = deployment.plan.binding
    assert metadata["project_id"] == deployment.manifest.project_id
    assert metadata["release_id"] == deployment.manifest.release_id
    assert metadata["operation_id"] == deployment.operation_id
    assert metadata["installation_id"] == binding.installation_id
    assert hashlib.sha256(data).hexdigest() == metadata["sha256"]
    expected = metadata["notes_digest"]
    facts = database_facts(docker, binding.namespace)
    revision, xmin, oid = facts
    assert revision == metadata["database_revision"] == deployment.plan.step_inputs["health_verify"]["database_revision"]
    assert request("/api/notes") == []
    with TemporaryDirectory(dir=root) as temp:
        directory = Path(temp)
        write_private_file(directory / "notes.json", data.decode("utf-8"))
        restore_notes(docker, binding.namespace, directory)

    before = request("/api/notes")
    assert len(before) == 3 and delivery_digest(before) == expected
    with redirect_stdout(StringIO()):
        check_frontend("我的便签", "我的便签")
    payload = {"title": "新安装恢复", "body": uuid4().hex}
    added = request("/api/notes", payload, 201)
    assert added["id"] == 4 and payload.items() <= added.items()
    assert request("/api/notes") == [*before, added]
    assert database_facts(docker, binding.namespace) == facts
    report("restored", notes=4, database_revision=revision, xmin=xmin, index_oid=oid)


def clean(docker, binding, records, labels):
    namespace = binding.namespace
    if records:
        tags = {}
        for deployment in records:
            expected = {item.role: f"cloudhelm/{namespace}/{item.role}:{item.config_digest[7:]}"
                        for item in deployment.manifest.artifacts}
            assert deployment.plan.step_inputs["service_update"]["local_tags"] == expected
            tags.update({expected[item.role]: item.config_digest for item in deployment.manifest.artifacts})
        first = records[0]
        initial = first.plan.step_inputs["artifact_prepare"]["local_tags"]
        assert initial == first.plan.step_inputs["service_update"]["local_tags"]
        for image in docker.api("GET", "/images/json"):
            if any(tag in tags and image["Id"] != tags[tag] for tag in image.get("RepoTags") or []):
                raise ledger.RemoteError("remote_loaded_image_identity_mismatch")
        for path, suffix in (("/volumes", "-database"), ("/networks", "-application")):
            items = docker.api("GET", path)
            if path == "/volumes":
                items = items["Volumes"] or []
            for item in items:
                if (item["Name"] == namespace + suffix
                        and not labels[first.operation_id].items() <= (item.get("Labels") or {}).items()):
                    raise ledger.RemoteError("remote_original_operation_binding_invalid")
        local._cleanup(docker, first)
        for tag in tags.keys() - set(initial.values()):
            docker.api("DELETE", "/images/" + quote(tag, safe=""), expected=(200, 404))
    report("cleaned", namespace=namespace)


def read_operations(root, binding, *, cleaning):
    # 只读账本，避免触发 Agent 启动时对未使用许可的处理。只有部署操作可以声明资源归属。
    uri = (root / "state" / "ledger.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        assert db.execute("SELECT installation FROM lineage").fetchall() == [(binding.installation_id,)]
        records, labels, restarts = [], {}, {}
        query = "SELECT id,binding,digest,payload,status FROM operations ORDER BY rowid"
        for operation, key, digest, body, status in db.execute(query):
            assert key == binding.binding_id
            if operation.startswith("restart-"):
                job = runtime.restart.RestartIntent.model_validate_json(body).job
                assert (job.plan.binding, job.operation_id, job.plan_digest) == (binding, operation, digest)
                assert job.plan.deployment_id in labels
                restarts[operation] = status
                continue
            item = RemotePlan.model_validate_json(body)
            assert (item.plan.binding, item.operation_id, item.plan_digest) == (binding, operation, digest)
            records.append(item)
            deployment_status = status
            labels[operation] = containers.labels(item, item.plan.expected_state.environment_revision + 1)
    if not cleaning:
        assert records and deployment_status == "succeeded"
    return records, labels, restarts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("serve", "check", "snapshot", "restore", "clean", "idle", "startup", "multi-check",
                                         "p5-seed", "p5-check", "p5-stop-backend", "p5-verify-restart",
                                         "p5-search-seed", "p5-search-check"))
    parser.add_argument("--note-id", type=int, help="p5-check 要读取的专用测试便签 ID")
    args = parser.parse_args()
    mode = args.mode
    if mode == "p5-check":
        if args.note_id is None or args.note_id <= 0:
            parser.error("p5-check 需要正整数 --note-id")
    elif args.note_id is not None:
        parser.error("仅 p5-check 使用 --note-id")
    root = ledger.private_directory(Path.cwd())
    binding = EnvironmentBinding.model_validate_json((root / "binding.json").read_bytes())
    group = SimpleNamespace(unit="p4" + binding.installation_id + ".slice",
        socket="/var/run/docker.sock", binding=binding.installation_id)
    docker = TrialDocker(root / "docker", group)
    if mode == "serve":
        return serve(root, binding, docker)
    if mode == "idle":
        from modules.delivery.ssh_executor_switch import require_idle_ledger
        require_idle_ledger(root / "state", binding.installation_id, ())
        return report("idle")
    if mode == "startup":
        from modules.delivery.ssh_executor_switch import observe_startup
        unit = "ch-p414-" + binding.installation_id + ".service"
        target = TargetRegistration.model_validate_json((root / "target.json").read_bytes())
        return report("observed", **observe_startup(unit, binding.target_id, binding.installation_id, target.generation))

    records, labels, restarts = read_operations(root, binding, cleaning=mode == "clean")
    prefix, containers_by_role = "/" + binding.namespace + "-", {}
    for item in docker.api("GET", "/containers/json?all=1"):
        for name in item["Names"]:
            if not name.startswith(prefix):
                continue
            owner = item.get("Labels") or {}
            expected = labels.get(owner.get("cloudhelm.operation"))
            if not expected or not expected.items() <= owner.items():
                raise ledger.RemoteError("remote_original_operation_binding_invalid")
            containers_by_role[name.removeprefix(prefix)] = item["Id"]
    if mode == "clean":
        return clean(docker, binding, records, labels)
    assert containers_by_role.keys() == records[-1].plan.normalized_spec.services.keys()
    if mode == "multi-check":
        from scripts.multi_service.observe import inspect_services
        return report("checked", **inspect_services(docker, records[-1], containers_by_role))
    if mode in ("p5-stop-backend", "p5-verify-restart"):
        return restart_trial(docker, records[-1], containers_by_role, restarts, stop=mode == "p5-stop-backend")
    if mode in ("p5-search-seed", "p5-search-check"):
        from scripts.p5_search_node import check_search

        seed = mode == "p5-search-seed"
        assert len(records) == (1 if seed else 2)
        current = records[-1]
        if not seed:
            assert current.plan.expected_state.release_id == records[0].plan.release_id
            assert current.manifest.source_commit != records[0].manifest.source_commit
        # C 只替换两个应用容器，PostgreSQL 仍归 A 的部署操作。
        fields = trial_services(docker, current, containers_by_role, postgres=records[0])
        manifest = current.manifest
        return report("checked", **fields, binding_id=binding.binding_id, build_operation_id=manifest.build_operation_id,
                      verification_ids=[ref.object_id for ref in manifest.verification_refs],
                      **check_search(json.load(sys.stdin), seed=seed))
    if mode == "snapshot":
        return snapshot(root, docker, records[-1])
    if mode == "restore":
        return restore(root, docker, records[-1])
    if mode in ("p5-seed", "p5-check"):
        from scripts.p5_node_check import check_notes
        return report("checked", **check_notes(docker, records[-1], seed=mode == "p5-seed", note_id=args.note_id))
    check(docker, records[-1])


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("请启用 Python 断言")
    try:
        main()
    except Exception as error:
        # SSH 只转述 code。另在标准错误中给出脚本行号，不输出请求正文、异常参数或局部变量。
        for frame, line in traceback.walk_tb(error.__traceback__):
            path = Path(frame.f_code.co_filename)
            if path.parent.name == "scripts":
                print(path.name, frame.f_code.co_name, line, file=sys.stderr, flush=True)
        report("failed", code=str(error) if isinstance(error, ledger.RemoteError) else type(error).__name__)
        raise SystemExit(1) from None
