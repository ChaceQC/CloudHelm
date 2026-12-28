"""全栈多进程协作与端到端验收套件入口。"""

from __future__ import annotations

import importlib

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "HubApiProcess": ("._harness", "HubApiProcess"),
    "HubWorkerProcess": ("._harness", "HubWorkerProcess"),
    "IsolatedStack": ("._harness", "IsolatedStack"),
    "NodeChannelProcess": ("._harness", "NodeChannelProcess"),
    "RemoteAgentProcess": ("._harness", "RemoteAgentProcess"),
    "RunnerAgentProcess": ("._harness", "RunnerAgentProcess"),
    "pick_free_port": ("._harness", "pick_free_port"),
    "run_stack_collaboration": (".stack_collaboration", "run_stack_collaboration"),
    "run_dev_streaming_pause": (".development_flows", "run_dev_streaming_pause"),
    "run_dev_dependencies_and_rework": (".development_flows", "run_dev_dependencies_and_rework"),
    "run_independent_release": (".release_and_capacity", "run_independent_release"),
    "run_shared_host_capacity": (".release_and_capacity", "run_shared_host_capacity"),
    "run_deployment_rework_triage": (".deployment_and_migration", "run_deployment_rework_triage"),
    "run_mixed_versions_and_migration": (".deployment_and_migration", "run_mixed_versions_and_migration"),
    "run_monitoring_and_webhooks": (".operations_and_remediation", "run_monitoring_and_webhooks"),
    "run_live_hotfix_and_backmerge": (".operations_and_remediation", "run_live_hotfix_and_backmerge"),
    "run_scale_and_queries": (".scale_and_queries", "run_scale_and_queries"),
    "run_container_secret_mounts": (".container_secret_mounts", "run_container_secret_mounts"),
}

__all__ = list(_LAZY_EXPORTS)


def __getattr__(name: str):
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    return getattr(importlib.import_module(mod_name, __name__), attr_name)
