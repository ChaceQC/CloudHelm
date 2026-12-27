"""阶段 8 切换验收套件入口（CUT-01 多进程协作 + CUT-02 场景 A～J）。"""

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
    "run_cut01": (".cut01_stack_collaboration", "run_cut01"),
    "run_scenario_a": (".cut02_dev_ab", "run_scenario_a"),
    "run_scenario_b": (".cut02_dev_ab", "run_scenario_b"),
    "run_scenario_c": (".cut02_release_cap_cd", "run_scenario_c"),
    "run_scenario_d": (".cut02_release_cap_cd", "run_scenario_d"),
    "run_scenario_e": (".cut02_deploy_ef", "run_scenario_e"),
    "run_scenario_f": (".cut02_deploy_ef", "run_scenario_f"),
    "run_scenario_g": (".cut02_ops_gh", "run_scenario_g"),
    "run_scenario_h": (".cut02_ops_gh", "run_scenario_h"),
    "run_scenario_i": (".cut02_scale_i", "run_scenario_i"),
    "run_scenario_j": (".cut02_config_j_docker", "run_scenario_j"),
}

__all__ = list(_LAZY_EXPORTS)


def __getattr__(name: str):
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    return getattr(importlib.import_module(mod_name, __name__), attr_name)
