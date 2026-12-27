"""交付域钩子注册：提供环境绑定校验、宿主机容量核算、归档仓库读写与构建 Runner 解析。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sqlalchemy import and_, select

from modules.delivery.deployment_store import ensure_archive_store_in_uow
from modules.delivery.deployment_tables import (
    delivery_archive_stores,
    delivery_targets,
    environment_bindings,
    project_build_bindings,
)
from modules.delivery.remote_capacity import deployed_on_host
from modules.delivery.target_build import required_build_runner, resolve_build_runner
from modules.execution.tables import resource_runners
from modules.workflow.hooks import register_hook


def _check_deployment_bindings(connection, project_id: str, binding_ids: Sequence[str]) -> bool:
    unique = set(binding_ids)
    if not unique:
        return True
    found = set(
        connection.scalars(
            select(environment_bindings.c.binding_id).where(
                environment_bindings.c.project_id == project_id,
                environment_bindings.c.binding_id.in_(unique),
            )
        ).all()
    )
    return found == unique


def _read_archive_store(db, store_id: str):
    return db.execute(
        select(
            delivery_archive_stores.c.archive_store_id,
            delivery_archive_stores.c.physical_host_id,
            delivery_archive_stores.c.runner_id,
        ).where(delivery_archive_stores.c.archive_store_id == store_id)
    ).mappings().one_or_none()


def _readable_node_stores(
    connection,
    *,
    project_id: str,
    installation_id: str,
    target_platform: str,
) -> dict[str, dict[str, str]]:
    binding = project_build_bindings.c
    target = delivery_targets.c
    store = delivery_archive_stores.c
    runner = resource_runners.c

    rows = connection.execute(
        select(
            binding.archive_store_id,
            binding.runner_id,
            target.physical_host_id.label("target_host"),
            store.physical_host_id.label("store_host"),
            store.runner_id.label("store_runner_id"),
            runner.registration_json.label("runner_registration"),
        )
        .select_from(project_build_bindings)
        .join(
            delivery_targets,
            and_(
                target.project_id == binding.project_id,
                target.target_id == binding.target_id,
                target.installation_id == binding.installation_id,
            ),
        )
        .join(delivery_archive_stores, store.archive_store_id == binding.archive_store_id)
        .outerjoin(resource_runners, runner.executor_instance_id == binding.runner_id)
        .where(
            binding.project_id == project_id,
            binding.installation_id == installation_id,
            binding.platform == target_platform,
            binding.archive_store_id.is_not(None),
        )
    ).mappings().all()

    readable: dict[str, dict[str, str]] = {}
    for row in rows:
        store_id = row["archive_store_id"]
        target_host = row["target_host"]
        if not store_id or row["store_host"] != target_host or row["store_runner_id"] != row["runner_id"]:
            continue
        reg = row["runner_registration"]
        if isinstance(reg, Mapping):
            runner_host = reg.get("physical_host_id")
            if runner_host is not None and runner_host != target_host:
                continue
            runner_store = reg.get("archive_store_id")
            if runner_store is not None and runner_store != store_id:
                continue
        readable[store_id] = {
            "archive_store_id": store_id,
            "runner_id": row["runner_id"],
            "physical_host_id": target_host,
        }
    return readable


def register_delivery_hooks() -> None:
    """注册交付域对外提供的命名钩子。"""
    register_hook("delivery.check_deployment_bindings", _check_deployment_bindings)
    register_hook("delivery.deployed_on_host", deployed_on_host)
    register_hook("delivery.ensure_archive_store_in_uow", ensure_archive_store_in_uow)
    register_hook("delivery.read_archive_store", _read_archive_store)
    register_hook("delivery.readable_node_stores", _readable_node_stores)
    register_hook("delivery.required_build_runner", required_build_runner)
    register_hook("delivery.resolve_build_runner", resolve_build_runner)
