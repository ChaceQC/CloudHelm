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
from modules.artifacts.locations import resolve_artifact_delivery_routes
from modules.artifacts.registry_store import register_artifact_location_in_uow
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.target_build import register_build_binding, resolve_build_runner
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.projects.commands import ProjectApplication
from packages.contracts.deployments.records import TargetRegistration
from packages.contracts.execution.protocol import DEVELOPMENT_BACKEND, LIFECYCLE_PROTOCOL, RunnerRegistration
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.projects.settings import CreateProjectApiRequest
from packages.contracts.releases.artifacts import (
    ArtifactContent,
    OCI_CONFIG,
    OCI_LAYER,
    OCI_MANIFEST,
    OciDescriptor,
)
from packages.contracts.releases.build_records import build_artifact_record
from tests.fixtures.runner import configuration
from tests.fixtures.hub import isolated_hub, services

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
    def _make_content(seed: str):
        arch = "sha256:" + seed * 64
        man = "sha256:" + ("1" if seed != "1" else "2") * 64
        cfg = "sha256:" + ("3" if seed != "3" else "4") * 64
        lay = "sha256:" + ("5" if seed != "5" else "6") * 64
        return ArtifactContent(
            storage_id="oci-" + arch[7:],
            archive_digest=arch,
            archive_bytes=4096,
            platform=platform,
            manifest=OciDescriptor(media_type=OCI_MANIFEST, digest=man, size_bytes=512),
            config=OciDescriptor(media_type=OCI_CONFIG, digest=cfg, size_bytes=512),
            image_id=cfg,
            layers=(OciDescriptor(media_type=OCI_LAYER, digest=lay, size_bytes=1024),),
        )

    matched_content = _make_content("a")
    other_store_content = _make_content("b")
    with UnitOfWork(hub.api.normal) as uow:
        register_artifact_location_in_uow(
            uow, project, matched_content,
            store_kind="node_archive_store", archive_store_id="archive-" + second, runner_id=second,
        )
        register_artifact_location_in_uow(
            uow, project, other_store_content,
            store_kind="node_archive_store", archive_store_id="archive-" + first, runner_id=first,
        )
    matched_artifact = build_artifact_record("app", matched_content)
    other_artifact = build_artifact_record("app", other_store_content)

    for engine in (hub.api.normal, hub.worker.control):
        with engine.connect() as db:
            selected = resolve_build_runner(project, connection=db, platform=platform)
            assert selected.installation_id == first and selected.runner_id == second
            assert selected.archive_store_id == binding["archive_store_id"] and selected.artifact_destination == "node"
            resolved = resolve_artifact_delivery_routes(
                db, project, (matched_artifact,), installation_id=first, target_platform=platform,
            )
            assert resolved.ok and len(resolved.routes) == 1
            assert resolved.routes[0].mode == "node_local"
            assert resolved.routes[0].archive_store_id == selected.archive_store_id
            assert resolved.routes[0].runner_id == second
            no_binding = resolve_artifact_delivery_routes(
                db, project, (matched_artifact,), installation_id=second, target_platform=platform,
            )
            assert not no_binding.ok and no_binding.missing[0].reason == "artifact_location_unavailable"
            wrong_store = resolve_artifact_delivery_routes(
                db, project, (other_artifact,), installation_id=first, target_platform=platform,
            )
            assert not wrong_store.ok and wrong_store.missing[0].reason == "artifact_location_unavailable"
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
