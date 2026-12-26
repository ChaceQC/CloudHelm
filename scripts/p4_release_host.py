"""在 WSL 临时项目中依次构建、验收和发布便签应用的三个版本。"""

import argparse
from contextlib import ExitStack
from datetime import UTC, datetime
import logging
import multiprocessing
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from importlib import import_module
from pathlib import Path


def runner(name):
    return import_module("services.dev-runner." + name)


def failure(error):
    code = getattr(error, "code", None) or getattr(error, "category", None)
    if not code and (isinstance(error, (ValueError, AssertionError))
                     or type(error).__name__ == "DevelopmentStorageError"):
        code = str(error)
    print("失败", type(error).__name__, code if re.fullmatch(r"[a-z0-9_]{1,100}", str(code)) else "")
    for frame in traceback.extract_tb(error.__traceback__)[-12:]:
        print(Path(frame.filename).name, frame.lineno, frame.name)


def registration(install, ref, backing, *, prefix="p4", capacity_before=None, archive_store_id=None,
                 target_capacity=None):
    from packages.contracts.p0.resource_contracts import HostResourcePool, ResourceVector, vector_sum
    from packages.contracts.p1.resource_protocol import (
        DEVELOPMENT_BACKEND, STORAGE_BACKEND, PoolRegistration, RunnerRegistration,
    )
    dev = runner("resource_development")
    budget = vector_sum((ResourceVector(disk_bytes=backing), dev.ENVELOPE))
    mem = next(line for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
               if line.startswith("MemAvailable:"))
    remaining = (min(shutil.disk_usage("/mnt/c").free, shutil.disk_usage(Path.cwd()).free)
                 if capacity_before is None else capacity_before)
    threads = int(Path("/proc/sys/kernel/threads-max").read_text(encoding="utf-8"))
    threads -= int(Path("/proc/loadavg").read_text(encoding="utf-8").split()[3].split("/")[1])
    measured = ResourceVector(memory_mib=int(mem.split()[1]) // 1024 - 128,
        cpu_millicores=len(os.sched_getaffinity(0)) * 1000, pids=threads,
        disk_bytes=remaining - 1024**3, heavy_slots=1)
    assert all(getattr(measured, key) >= getattr(budget, key) for key in ResourceVector.model_fields)
    if target_capacity is not None:
        # 目标安装与构建共享宿主。配置额度包含两者，实际申请仍受实测容量和各自上限约束。
        budget = vector_sum((budget, target_capacity.model_copy(update={"heavy_slots": 0, "preview_slots": 0})))
    identity = dict(host_resource_pool_id=prefix + "-pool", physical_host_id=runner("resource_ledger").observed_host_id())
    binding = dict(hub_incarnation=install, resource_generation=1)
    evidence = prefix + "-measurement"
    store_id, runner_id, owner = prefix + "-storage", prefix + "-builder", prefix + "-volume"
    pool = PoolRegistration(**binding, pool=HostResourcePool(**identity, capacity_revision=1,
        executor_instance_ids=[store_id, runner_id], configured_budget=budget,
        measured_allocatable_capacity=measured, unknown_occupancy_upper_bound=ResourceVector(),
        host_identity_evidence_ref=evidence, capacity_evidence_ref=evidence, group_limits_evidence_ref=evidence))
    common = dict(**identity, **binding, protocol_revision="p1-resources-r2", cpu_period_us=100000,
                  capability_evidence_ref=evidence, storage=ref)
    storage = RunnerRegistration(**common, executor_instance_id=store_id, backend=STORAGE_BACKEND,
        maximum=ResourceVector(disk_bytes=backing), recipe_digest=runner("resource_storage").storage_recipe(ref))
    builder = RunnerRegistration(**common, executor_instance_id=runner_id, backend=DEVELOPMENT_BACKEND,
        maximum=dev.ENVELOPE, recipe_digest=dev.development_recipe(ref, owner),
        storage_owner_reservation_id=owner, archive_store_id=archive_store_id)
    host = runner("resource_host").HostConfiguration(registrations=[
        dict(pool=pool, runner=storage), dict(pool=pool, runner=builder)])
    engineering = runner("engineering_registry").EngineeringRegistration(
        schema_revision="p1-engineering-registration-r2", storage=ref, resource_runner_id=runner_id,
        storage_runner_id=store_id, storage_owner_reservation_id=owner)
    return host, engineering


def serve(host, settings):
    os.setpgrp()
    from database.connection import create_engine_from_settings
    from modules.execution.application import ResourceApplication
    control = create_engine_from_settings(settings, purpose="control")
    try:
        runner("resource_host").serve(host, ResourceApplication(control, control))
    except KeyboardInterrupt:
        pass
    except BaseException as error:
        failure(error)
        sys.exit(1)
    finally:
        control.dispose()


def seed_images(endpoint, *, buildkit_only=False):
    """仅复制已锁定的公开构建依赖，专用 Docker 内再次核对身份。"""
    from packages.contracts.p1.development_environment import POSTGRES_REFERENCE
    tool = runner("toolchain")
    refs = (POSTGRES_REFERENCE, tool.TOOLCHAIN_TAG + "@" + tool.TOOLCHAIN_DIGEST)
    source = ("docker.io/library/postgres:16.13", "docker.io/moby/buildkit@" + tool.TOOLCHAIN_DIGEST)
    if buildkit_only:
        refs, source = refs[-1:], source[-1:]
    dest = ["ctr", "-a", str(endpoint.parent / "containerd.sock"), "-n", "cloudhelm-development"]
    with subprocess.Popen(["ctr", "-n", "moby", "images", "export", "-", *source],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as output:
        result = subprocess.run([*dest, "images", "import", "--no-unpack", "--digests", "-"],
            stdin=output.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        output.stdout.close()
        assert output.wait() == result.returncode == 0, "seed_import_failed"
    for ref in refs:
        observed = subprocess.run(["docker", "--host", "unix://" + str(endpoint),
            "image", "inspect", "--format", "{{.Id}}", ref], capture_output=True, encoding="utf-8")
        print("专用构建环境", ref.split("@")[0], observed.stdout.strip()[:19])
        assert observed.stdout.strip() == ref.partition("@")[2], "seed_image_missing"


def hub_size_bytes(db):
    import psycopg

    with psycopg.connect(dbname=db.database, user="cloudhelm_migrator") as connection:
        return connection.execute("SELECT pg_database_size(current_database())").fetchone()[0]


def check(connection, directory, account, integrate):
    os.setpgrp()
    os.initgroups(account.pw_name, account.pw_gid)
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)
    os.umask(0o077)
    os.environ.update(HOME=account.pw_dir, USER=account.pw_name, LOGNAME=account.pw_name)
    from scripts.p4_backup_drill import _postgres
    from scripts.p4_release_backup import ReleaseDatabase, capture, upload
    try:
        if not os.environ.get("P4_NODE_TOOLS"):
            for name in ("engineering-seeds", "python-dependency-seeds"):
                seed_dir = Path.home() / ".local/state/cloudhelm" / name
                if seed_dir.is_dir():
                    shutil.copytree(seed_dir, directory / name)
        with _postgres(directory / "hub"):
            db = ReleaseDatabase(directory, "hub")
            db.initialize()
            measure = os.environ.get("P5_OPERATIONS") == "1" or os.environ.get("P5_REPAIRS") == "1"
            if measure:
                initial_bytes = hub_size_bytes(db)
                print("Hub 数据库初始化后（字节）", initial_bytes, flush=True)
            connection.send(db)
            engineering = connection.recv()
            if engineering == "host_stopped":
                return
            try:
                from scripts.p4_release import execute
                result = execute(db, engineering, connection, integrate=integrate)
            finally:
                connection.send("finished")
                assert connection.recv() == "host_stopped"
            if measure:
                final_bytes = hub_size_bytes(db)
                print("Hub 数据库演练结束（字节）", final_bytes, "增长", final_bytes - initial_bytes, flush=True)
            if integrate:
                saved = capture(db, *result)
                offsite = ExitStack()
                retrieve = upload(directory, offsite, saved[0]) if os.environ.get("P4_SFTP_TARGET") else None
                failure_at = datetime.now(UTC)
                age = failure_at - datetime.fromisoformat(saved[0]["captured_at"])
                print("恢复点距故障（秒）", age.total_seconds(), flush=True)
                print("已保存独立核对材料，准备销毁源库", flush=True)
        if integrate:
            print("原库已销毁，开始隔离还原", flush=True)
            from scripts.p4_release_recovery import recover
            if retrieve:
                retrieve()
                offsite.close()
                print("异机取回并验完备份（秒）", (datetime.now(UTC) - failure_at).total_seconds(), flush=True)
            with _postgres(directory / "restored"):
                recover(directory, connection, *saved, failure_at)
    except BaseException as error:
        failure(error)
        sys.exit(1)


def stop_resources(db, host):
    from sqlalchemy import select
    from database.connection import create_engine_from_settings
    from database.uow import UnitOfWork
    from modules.execution.application import ResourceApplication
    from modules.execution.dispatch import ResourceDispatcher
    from modules.execution.tables import resource_reservations
    worker = create_engine_from_settings(db.settings("worker"), purpose="control")
    try:
        app = ResourceApplication(worker, worker)
        retained = False
        for entry in reversed(host.registrations):
            dispatcher = ResourceDispatcher(app, runner("resource_channel").ResourceChannel(entry.runner))
            with UnitOfWork(worker) as uow:
                ids = list(uow.connection.scalars(select(resource_reservations.c.reservation_id).where(
                    resource_reservations.c.executor_instance_id == entry.runner.executor_instance_id)))
            for identity in ids:
                allocation = dispatcher.stop(identity)
                print("执行资源", identity, allocation.state)
                assert allocation.state == ("releasing" if identity == "p4-volume" else "released")
                retained |= identity == "p4-volume"
        return retained
    finally:
        worker.dispose()


def wait_for_release(process, parent, engineering):
    # 让普通用户进程先退出演练，保留资源服务和数据库来核对原操作。
    def interrupt(signum, frame):
        os.kill(process.pid, signal.SIGINT)

    parent.send(engineering)
    original = signal.signal(signal.SIGINT, interrupt)
    terminate = signal.signal(signal.SIGTERM, interrupt)
    try:
        event = parent.recv()
        if event[0] in {"warm", "warm-buildkit"}:
            try:
                seed_images(Path(event[1]), buildkit_only=event[0] == "warm-buildkit")
            except Exception as error:
                failure(error)
                parent.send("failed")
            else:
                parent.send("loaded")
            event = parent.recv()
        assert event == "finished"
    finally:
        signal.signal(signal.SIGINT, original)
        signal.signal(signal.SIGTERM, terminate)


def release_disk(db, host):
    from database.connection import create_engine_from_settings
    from modules.execution.application import ResourceApplication
    from modules.execution.dispatch import ResourceDispatcher

    storage = runner("resource_host").local_runners(host)["p4-storage"]
    receipt = runner("resource_storage").remove_stopped_storage(storage, "p4-volume")
    worker = create_engine_from_settings(db.settings("worker"), purpose="control")
    try:
        app = ResourceApplication(worker, worker)
        allocation = ResourceDispatcher(app, storage).reconcile("p4-volume")
        assert receipt.disk_reclaimed and allocation.state == "released"
        print("工作盘已回收，Hub 已释放预留", receipt.sequence, "回收字节数", receipt.evidence["reclaimed_backing_file_bytes"])
    finally:
        worker.dispose()


def rebind(host, incarnation):
    changes = {"hub_incarnation": incarnation, "resource_generation": 2}
    updated = host.model_copy(update={"registrations": tuple(entry.model_copy(update={
        "pool": entry.pool.model_copy(update=changes), "runner": entry.runner.model_copy(update=changes),
    }) for entry in host.registrations)})
    local = runner("resource_host").local_runners
    recovery = runner("resource_recovery")
    recovery.rebind_host(local(host), host, updated)
    recovery.reconcile_host(local(updated))
    return updated


def run(directory, account, integrate, *, worker=check):
    from database.connection import create_engine_from_settings
    from database.uow import UnitOfWork
    from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
    from packages.contracts.p1.development_storage import DevelopmentStorageRef
    maintenance = runner("development_storage_maintenance")
    backing = 9 * 1024**3
    context = multiprocessing.get_context("fork")
    parent, child = context.Pipe()
    process = context.Process(target=worker, args=(child, directory, account, integrate))
    process.start()
    child.close()
    service = disk = None
    in_use = False
    try:
        db = parent.recv()
        disk = maintenance.create_instance(backing, managed_docker=True)
        ref = DevelopmentStorageRef.model_validate(disk["references"]["workspace"])
        print("专用构建盘", ref.storage_id)
        host, engineering = registration(db.baseline.installation_id, ref, backing)
        runner("resource_host").initialize(host)
        admin = create_engine_from_settings(db.settings("migrator"), purpose="maintenance")
        with UnitOfWork(admin) as uow:
            for entry in host.registrations:
                register_pool_in_uow(uow, entry.pool)
                register_runner_in_uow(uow, entry.runner)
        admin.dispose()
        service = context.Process(target=serve, args=(host, db.settings("worker")))
        service.start()
        for _ in range(200):
            if (directory / "host.sock").is_socket():
                break
            assert service.is_alive(), "host_start_failed"
            time.sleep(.1)
        else:
            raise AssertionError("host_timeout")
        in_use = True
        wait_for_release(process, parent, engineering)
        retained = stop_resources(db, host)
        os.kill(service.pid, signal.SIGINT)
        service.join(30)
        assert not service.is_alive()
        if retained:
            release_disk(db, host)
            disk = None
        in_use = False
        parent.send("host_stopped")
        if integrate:
            try:
                parent.send(rebind(host, parent.recv()))
            except EOFError:
                # 子进程在还原前已报告失败，保留它的退出码。
                pass
        process.join()
    finally:
        if service and service.is_alive():
            os.kill(service.pid, signal.SIGINT)
            service.join(30)
            assert not service.is_alive()
        if process.is_alive():
            parent.send("host_stopped")
        process.join(60)
        print("测试进程退出", process.exitcode)
        assert process.exitcode is not None
        # 未核对完资源时保留账本和构建盘，便于按原操作检查。
        if not in_use:
            if disk:
                cleanup = maintenance.change_fixture(disk["storage_id"], "remove")
                print("构建盘已卸载并移除", cleanup["loop_detached"], cleanup["backing_file_deleted"],
                      "回收字节数", cleanup["reclaimed_backing_file_bytes"])
            assert not any((directory / "development-storage").glob("dev-storage-*"))
            assert not any((directory / "p1-fixtures").glob("instance-*"))
            if process.exitcode and ((directory / "backup" / "manifest.json").is_file()
                                     or (directory / "identity").is_file()
                                     or (directory / "offsite").is_dir()):
                print("还原演练失败，保留私有演练副本以便按原输入排查", directory)
            else:
                shutil.rmtree(directory)
    return process.exitcode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--integrate", action="store_true", help="删除原库，从备份找回三版发布资料再演练升级")
    parser.add_argument("--desktop", action="store_true", help="联调后等待原生窗口审批恢复")
    args = parser.parse_args()
    repairs = os.environ.get("P5_REPAIRS") == "1"
    if os.environ.get("P5_DESKTOP") == "1" and not (repairs or all(
            os.environ.get(key) == "1" for key in ("P5_OPERATIONS", "P5_EXTERNAL", "P5_INCIDENTS"))):
        parser.error("P5_DESKTOP 需同时启用 P5_OPERATIONS、P5_EXTERNAL 和 P5_INCIDENTS，或单独启用 P5_REPAIRS。")
    if repairs and any(os.environ.get(key) == "1" for key in ("P5_OPERATIONS", "P5_EXTERNAL", "P5_INCIDENTS")):
        parser.error("P5_REPAIRS 需单独运行，请关闭首场演练的 P5_OPERATIONS、P5_EXTERNAL 和 P5_INCIDENTS。")
    if (repairs or os.environ.get("P5_OPERATIONS") == "1") and (
            not os.environ.get("P4_NODE_TOOLS") or os.environ.get("P4_NODE_RECOVERY") == "1"):
        parser.error("P5 需指定 P4_NODE_TOOLS，并单独运行，不与 P4 同机恢复演练混用。")
    if os.environ.get("P4_NODE_RECOVERY") == "1" and not os.environ.get("P4_NODE_TOOLS"):
        parser.error("目标机新安装恢复演练需先指定 P4_NODE_TOOLS。")
    if os.environ.get("P4_NODE_TOOLS") and (args.integrate or args.desktop):
        parser.error("独立节点发布直接使用本轮 Hub，请单独运行旧库还原演练。")
    if not __debug__:
        parser.error("本机演练必须启用断言")
    assert os.geteuid() == 0 and os.readlink("/proc/self/ns/mnt") == os.readlink("/proc/1/ns/mnt")
    for name in list(os.environ):
        if name.startswith(("PG", "CLOUDHELM_", "DBOS_")):
            del os.environ[name]
    account = pwd.getpwnam("cloudhelm")
    assert not any(Path("/run").glob("cloudhelm-*.sock"))
    directory = Path(tempfile.mkdtemp(prefix="p4-release-", dir=account.pw_dir))
    os.chown(directory, account.pw_uid, account.pw_gid)
    if args.desktop:
        (directory / "desktop").mkdir(mode=0o700)
        os.chown(directory / "desktop", account.pw_uid, account.pw_gid)
    os.environ.update(CLOUDHELM_STATE_ROOT=str(directory), CLOUDHELM_RESOURCE_CONTROL_SOCKET=str(directory / "host.sock"),
                      CLOUDHELM_RUNTIME_UID=str(account.pw_uid), CLOUDHELM_RUNTIME_GID=str(account.pw_gid))
    print("临时目录", directory)
    return run(directory, account, args.integrate or args.desktop)


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        sys.exit(main())
    except Exception as error:
        failure(error)
        sys.exit(1)
