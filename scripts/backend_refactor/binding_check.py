"""RUN-04。在临时 Hub 登记两个同平台 Runner，核对安装、宿主和归档库。"""

from contextlib import ExitStack
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from database.connection import create_engine_from_settings
from database.readiness import DatabaseNotReady
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.target_build import check_target_archive, register_build_binding, resolve_build_runner
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.projects.commands import ProjectApplication
from packages.contracts.p1.delivery_records import TargetRegistration
from packages.contracts.p1.development_storage import DevelopmentStorageRef
from packages.contracts.p1.identity_requests import CreateProjectApiRequest
from packages.contracts.p1.resource_protocol import DEVELOPMENT_BACKEND, LIFECYCLE_PROTOCOL, RunnerRegistration
from scripts.p4_runner_check import configuration
from scripts.p4_sessions_fixture import isolated_hub, services

CHECK = TestCase()


def register_nodes(admin, project, incarnation):
    entry = configuration(hub=incarnation).registrations[0]
    first, second = (uuid4().hex for _ in range(2))
    pool = entry.pool.pool.model_copy(update={"executor_instance_ids": (first, second)})
    with UnitOfWork(admin) as uow:
        register_pool_in_uow(uow, entry.pool.model_copy(update={"pool": pool}))
        for runner_id in (first, second):
            storage = DevelopmentStorageRef(storage_id="dev-storage-" + uuid4().hex,
                                            instance_revision=uuid4().hex, purpose="workspace")
            runner = RunnerRegistration(**(entry.runner.model_dump() | dict(executor_instance_id=runner_id,
                protocol_revision=LIFECYCLE_PROTOCOL, backend=DEVELOPMENT_BACKEND, image_id=None, storage=storage,
                storage_owner_reservation_id="volume-" + runner_id, archive_store_id="archive-" + runner_id)))
            register_runner_in_uow(uow, runner)
        # 第一台安装与未选中的 Runner 同名，第二台安装与选中的 Runner 同名，但在其他宿主上。
        for name, host in ((first, pool.physical_host_id), (second, "other-host"), ("new", pool.physical_host_id)):
            target = TargetRegistration(target_id=name, installation_id=name, physical_host_id=host,
                executor_instance="remote-" + name, generation=1, docker_identity_kind="oci_config",
                supported_steps=("artifact_prepare",), capacity=pool.configured_budget)
            register_target(uow, project, collect_target_registration(SimpleNamespace(read_registration=lambda: target)))
    return first, second, runner.platform


def check(hub, admin, incarnation):
    project = "build-binding"
    ProjectApplication(hub.api.normal).create_project(hub.actor,
        CreateProjectApiRequest(project_id=project, name=project), idempotency_key=project)
    first, second, platform = register_nodes(admin, project, incarnation)
    binding = dict(project_id=project, target_id=first, installation_id=first, runner_id=second,
                   archive_store_id="archive-" + second)
    with UnitOfWork(hub.api.normal) as uow:
        with CHECK.assertRaisesRegex(DatabaseNotReady, "maintenance_role_required"):
            register_build_binding(uow, **binding)
        with CHECK.assertRaisesRegex(TaskBoundaryError, "target_build_binding_missing"):
            resolve_build_runner(project, connection=uow.connection, platform=platform)
    with UnitOfWork(admin) as uow:
        with CHECK.assertRaisesRegex(TaskBoundaryError, "target_build_host_mismatch"):
            register_build_binding(uow, **(binding | dict(target_id=second, installation_id=second)))
        with CHECK.assertRaisesRegex(TaskBoundaryError, "target_build_archive_store_mismatch"):
            register_build_binding(uow, **(binding | dict(archive_store_id="archive-" + first)))
        register_build_binding(uow, **binding)
        register_build_binding(uow, **binding)
        with CHECK.assertRaisesRegex(TaskBoundaryError, "target_build_binding_conflict"):
            register_build_binding(uow, **(binding | dict(runner_id=first, archive_store_id="archive-" + first)))
    for engine in (hub.api.normal, hub.worker.control):
        with engine.connect() as db:
            selected = resolve_build_runner(project, connection=db, platform=platform)
            assert selected.installation_id == first and selected.runner_id == second
            assert selected.archive_store_id == binding["archive_store_id"] and selected.artifact_destination == "node"
            manifest = SimpleNamespace(project_id=project, definition=selected, node_runner_id=second,
                                       archive_store_id=selected.archive_store_id)
            check_target_archive(manifest, connection=db, installation_id=first)
            with CHECK.assertRaisesRegex(TaskBoundaryError, "target_build_binding_missing"):
                check_target_archive(manifest, connection=db, installation_id=second)
            manifest.archive_store_id = "archive-" + first
            with CHECK.assertRaisesRegex(TaskBoundaryError, "target_build_archive_store_mismatch"):
                check_target_archive(manifest, connection=db, installation_id=first)
    with UnitOfWork(admin) as uow:
        register_build_binding(uow, project, target_id="new", installation_id="new", runner_id=first)
        with CHECK.assertRaisesRegex(TaskBoundaryError, "target_build_binding_ambiguous"):
            resolve_build_runner(project, connection=uow.connection, platform=platform)
        with CHECK.assertRaisesRegex(TaskBoundaryError, "target_build_archive_store_missing"):
            resolve_build_runner(project, connection=uow.connection, installation_id="new")
        assert resolve_build_runner(project, connection=uow.connection, installation_id=first) == selected
        with patch.dict(os.environ, CLOUDHELM_TARGET_BUILD_REQUIRED="0", CLOUDHELM_BUILD_ARTIFACT_DESTINATION="hub"):
            assert resolve_build_runner(project, connection=uow.connection, installation_id="new").artifact_destination == "hub"
            with CHECK.assertRaisesRegex(TaskBoundaryError, "target_build_destination_invalid"):
                resolve_build_runner(project, connection=uow.connection, installation_id=first)
    print("维护权限、随机名称、缺少绑定、异宿主同名、归档库不符、重复登记与多安装歧义检查通过。")


if __name__ == "__main__":
    with (isolated_hub() as source, services(*source) as current, ExitStack() as cleanup,
          patch.dict(os.environ, CLOUDHELM_TARGET_BUILD_REQUIRED="1", CLOUDHELM_BUILD_ARTIFACT_DESTINATION="node")):
        maintenance = create_engine_from_settings(source[0].settings("migrator"), purpose="maintenance")
        cleanup.callback(maintenance.dispose)
        check(current, maintenance, source[0].baseline.installation_id)
