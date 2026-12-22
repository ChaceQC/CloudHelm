"""从 WSL 临时 Hub 向独立 Runner 派发正式构建，随后由同机 Remote Agent 部署。"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
from io import BytesIO
import json
import os
from secrets import token_urlsafe
import subprocess
import tarfile
from unittest.mock import patch
from uuid import uuid4

from pydantic import SecretStr

from database.uow import UnitOfWork
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_http import create_app as remote_app
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.execution.runner_application import RunnerChannelApplication
from modules.execution.runner_auth import enroll_runner
from modules.execution.runner_http import create_app as runner_app
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from scripts.p4_integrated import serve_https
from scripts.p4_node_hub import exercise
from scripts.p4_node_ssh import ssh, tunnel
from scripts.p4_node_tools import check_tools, tools_directory
from scripts.p4_release_host import runner


def package(ca, token):
    files = subprocess.check_output(["git", "ls-files", "-z", "--cached",
        "--", "database", "modules", "packages/contracts", "services/dev-runner", "services/remote-agent",
        "scripts", "infra/p1/reference-build", "infra/p1/p4-buildkit.apparmor", "examples/standalone-project",
        "docs/acceptance/reference",
        "docs/acceptance/research", "docs/acceptance/p3", "docs/implementation/reference-requirements-r1.md",
        "pyproject.toml"], encoding="utf-8")
    output = BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz", compresslevel=1) as archive:
        for name in files.split("\0"):
            if (name.endswith(".py") or name == "pyproject.toml"
                    or name.startswith(("examples/", "infra/", "docs/", "packages/contracts/p0/official-model-prices-"))):
                archive.add(name, recursive=False)
        archive.add(ca, arcname="ca.crt")
        data = token.get_secret_value().encode("ascii")
        member = tarfile.TarInfo("credential")
        member.size, member.mode = len(data), 0o600
        archive.addfile(member, BytesIO(data))
    return output.getvalue()


def enroll(task, config, token):
    with UnitOfWork(task.maintenance_engine) as uow:
        for entry in config.registrations:
            register_pool_in_uow(uow, entry.pool)
            register_runner_in_uow(uow, entry.runner)
        enroll_runner(uow, credential_id="p4-node-channel", host_resource_pool_id=entry.runner.host_resource_pool_id,
                      token=token, expires_at=datetime.now(UTC) + timedelta(hours=2))
    jobs = []
    for entry in config.registrations:
        process = entry.runner
        backing = process.storage_owner_reservation_id is None
        key = "p4-node-volume" if backing else "p4-node-warm"
        request, _ = task.eng.resources._reserve(process, key, task.task_id, task.start.command_id,
            key, process.maximum, datetime.now(UTC) + timedelta(hours=2),
            () if backing else ("engineering-storage-" + process.storage.storage_id,))
        jobs.append(request.model_dump(mode="json"))
    return json.dumps(jobs).encode("utf-8")


@contextmanager
def independent(task, db, tools, ca, *, site=False):
    name = "trial-" + uuid4().hex[:12]
    trial = tools + "/" + name
    # 路径太长时 containerd 会把 PostgreSQL 的 lowerdir 改成相对路径，无法核实所属设备。
    state = "/var/lib/" + name
    uid = 58537
    python = tools + "/runtime/bin/python3.12"
    env = (f"PYTHONPATH={tools}/deps CLOUDHELM_STATE_ROOT={state} CLOUDHELM_ENGINE_BIN_DIR={tools}/bin "
           f"CLOUDHELM_RUNTIME_UID={uid} CLOUDHELM_RUNTIME_GID={uid} CLOUDHELM_RESOURCE_CONTROL_SOCKET={trial}/host.sock")
    command = f"cd {trial} && {env} {python} -X utf8 -B -u -m scripts.p4_build_node"
    systemd = (f"systemd-run --collect --working-directory={trial} -p UMask=0077 "
               + " ".join("--setenv=" + value for value in env.split()))
    token = SecretStr("chru1_" + token_urlsafe(32))
    print("独立节点目录", trial, flush=True)
    ssh(f"! getent passwd {uid} && ! getent group {uid} && cd {tools} && chgrp {uid} . && chmod 750 . && "
        f"mkdir -m 755 {trial} && tar --no-same-owner --no-same-permissions -xzf - -C {trial}", data=package(ca, token))
    raw = ssh(f"{command} init {db.baseline.installation_id}")
    host = runner("resource_host").HostConfiguration.model_validate_json(raw)
    builder = host.registrations[1].runner
    # 节点可能已有同名配置。本轮使用独立名称，连同规则中的 peer 引用一起替换。
    profile_name = "cloudhelm-p4-buildkit-" + name
    profile = f"sed 's/cloudhelm-p4-buildkit/{profile_name}/g' {trial}/infra/p1/p4-buildkit.apparmor"
    loaded = False
    try:
        jobs = enroll(task, host, token)
        print(ssh(command + (" warm-site" if site else " warm"), data=jobs, timeout=2400), flush=True)
        ssh(f"{profile} | apparmor_parser -a")
        loaded = True
        cfg = runner("runner_agent").AgentConfiguration(hub_url="https://127.0.0.1:58088", poll_seconds=1,
            ca_file=trial + "/ca.crt", token_file=state + "/credential", registration_file=state + "/host.json")
        ssh(f"cd {trial} && install -o {uid} -g {uid} -m 600 credential {state}/credential && "
            f"install -o {uid} -g {uid} -m 600 /dev/stdin {state}/agent.json && "
            f"{systemd} --unit={name}-host {python} -X utf8 -B -u -m services.dev-runner.resource_host "
            "serve-independent --registration-file host.json && "
            f"{systemd} --unit={name}-runner --setenv=CLOUDHELM_BUILDKIT_APPARMOR_PROFILE={profile_name} "
            f"/usr/bin/setpriv --reuid={uid} --regid={uid} --clear-groups "
            f"{python} -X utf8 -B -u "
            f"-m services.dev-runner.runner_agent --config {state}/agent.json", data=cfg.model_dump_json().encode("utf-8"))
        with patch.dict(os.environ, CLOUDHELM_INDEPENDENT_BUILD_RUNNER_ID=builder.executor_instance_id,
                        CLOUDHELM_BUILD_ARTIFACT_DESTINATION="node"):
            yield f"{state}/development-storage/{builder.storage.storage_id}/data/archive/artifacts"
    finally:
        for unit in (name + "-runner", name + "-host"):
            ssh(f"if systemctl is-active -q {unit}; then systemctl stop {unit}; fi")
        print(ssh(command + " clean"), flush=True)
        if loaded:
            ssh(f"{profile} | apparmor_parser -R")
        ssh(f"test -z \"$(findmnt -rn -o TARGET | grep -E '^({trial}|{state})/')\" && rm -r -- {trial} {state}")


def run(db, tasks, prepared):
    from scripts.p4_release import accept_items, complete_task, release, review, verify, COMMIT

    task = tasks[0]
    tools = tools_directory()
    check_tools(tools)
    spool = import_module("services.hub-worker.runner_spool").RunnerSpool(task.eng.registry)
    runner = runner_app(RunnerChannelApplication(task.worker.control, spool=spool))
    remote = remote_app(RemoteApplication(task.worker.control, artifact_store=None))
    transfers = {"upload": 0, "download": 0, "source": 0}

    @runner.middleware("http")
    @remote.middleware("http")
    async def count(request, call_next):
        path = request.url.path
        if request.method == "PUT" and "/artifacts/" in path:
            transfers["upload"] += 1
        if path.startswith("/remote/v1/artifacts/"):
            transfers["download"] += 1
        if path.endswith("/source"):
            transfers["source"] += 1
        return await call_next(request)

    root = db.runtime_dir
    backup = root / "offsite" if os.environ.get("P4_NODE_RECOVERY") == "1" else None
    repairs = os.environ.get("P5_REPAIRS") == "1"
    versions = []
    with (serve_https(root / "runner-tls", runner) as address, tunnel(address[0], 58088),
          independent(task, db, tools, address[1]) as archives):
        for current, inputs in zip(tasks, prepared, strict=True):
            entry, ids, status, view = verify(current, inputs, None)
            review(current, entry, ids, view, versions[-1].source_commit if versions else COMMIT)
            manifest = release(current, status, view)
            assert manifest.node_runner_id == "p4-node-builder"
            versions.append(manifest)
            accept_items(current, ids, view)
            assert complete_task(current).basis.integrated_source_ref == view.report.source_ref
            if repairs:
                # 先部署 A。B 只合入主分支，C 要等故障发生后从线上版本创建。
                break
        delivery = DeliveryApplication(task.pools.normal, task.pools.control,
            enqueue_deployment=engineering_enqueuer(task.client, "deployment"))
        with serve_https(root / "remote-tls", remote) as address:
            with patch.dict(os.environ, CLOUDHELM_REMOTE_PORT=address[0].rsplit(":", 1)[1],
                            CLOUDHELM_REMOTE_CA_FILE=address[1]):
                if repairs:
                    from scripts.p5_repair_drill import exercise_repairs
                    exercise_repairs(root / "node", address, tasks, prepared[1], delivery, versions[0], tools, archives)
                elif os.environ.get("P5_OPERATIONS") == "1":
                    from scripts.p5_operations import exercise_notes
                    exercise_notes(root / "node", address, task, delivery, versions[-1], tools, archives)
                else:
                    saved = exercise(root / "node", address, task.actor, delivery, task.maintenance_engine, versions,
                                     artifacts=archives, tools=tools, backup=backup)
        with task.eng.registry.pin() as storage:
            assert not list(storage.archive_root.rglob("archive.oci.tar"))
        assert transfers["source"] >= (3 if repairs else len(versions)) and transfers["upload"] == 0
        print("源码领取次数", transfers["source"], "项目镜像上传请求 0，上传 0 字节", flush=True)
    if backup is not None:
        # 原安装和构建盘已清理。新安装只读挂载从目标机密文还原的归档。
        from scripts.p4_node_recovery import recover
        recover(backup, saved, remote, delivery, task.actor, task.maintenance_engine, tools)
    assert transfers["download"] == 0
    print("项目镜像下载请求 0，下载 0 字节", flush=True)
