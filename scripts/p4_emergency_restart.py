"""首次审批后重开目标机账本，再换 Hub 通道、重新交还并部署。容器响应由脚本模拟。"""

import argparse
import os
import time
from contextlib import closing
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from modules.delivery.permit_clock import ExecutorClock
from scripts import p4_emergency_local_check as admin
from scripts.p4_emergency_fixture import _release, state_of
from scripts.p4_live_emergency import Agent, approve, handback, local_call, maintenance
from scripts.p4_live_emergency_hub import hub
from scripts.p4_permits_fixture import CONFIG, SimulatedBackend


class DrillBackend(SimulatedBackend):
    def execute(self, deployment, step, revision, *, grant_id):
        if step.kind != "service_update":
            return super().execute(deployment, step, revision, grant_id=grant_id)
        self.state = self.last_state = state_of(deployment)
        return {"status": "succeeded"}

    def observe_binding(self, binding):
        if self.current:
            self.state = admin.storage.observed_revision(self.ledger, self.current, self.state)
        return self.state


def exercise(root, instance, *, restore_hub=None):
    directory, path = root / "state", root / "control" / "admin.sock"
    path.parent.mkdir(mode=0o710)
    path.parent.chmod(0o710)
    target = instance.target
    with closing(admin.local.Ledger(directory, target.installation_id, initialize=True)) as ledger:
        admin.storage.install(ledger)
        backend = DrillBackend(ledger)
        agent = Agent(ledger, instance.channel, ExecutorClock(), backend, target)
        original = instance.deploy(agent, 0)
        # 先把首装后的现场上报给 Hub，供还原时与目标机账本对照。
        assert agent.run_once() == "no_pending_plan"
        key, _, pairing, issue = admin.pair(root, ledger, target, instance.binding.binding_id)
        revisions, authority = count(1), None

        def call(*, renew=False, **fields):
            nonlocal authority
            if renew:
                authority = issue(next(revisions), ledger=ledger)
            return local_call(instance, agent, path, key, authority, **fields)

        def restart(_backend, _deployment, _plan, check_start):
            check_start()
            return backend.state

        with (patch.object(admin.actions, "inspect", return_value=backend.state),
              patch.object(admin.actions, "execute", side_effect=restart) as action,
              patch.object(admin.actions, "_live", return_value=(backend.state, {}))):
            result = maintenance(instance, agent, call, "backend")
            assert action.call_count == 1
        if restore_hub:
            return restore_hub(instance, agent, call, result)
        digest = approve(instance, agent, call, result)

    with closing(admin.local.Ledger(directory, target.installation_id)) as ledger:
        backend = DrillBackend(ledger)
        backend.channel = instance.channel
        backend.current, status = admin.storage.original(ledger, original.operation_id)
        assert status == "succeeded"
        backend.state = state_of(backend.current)
        agent = Agent(ledger, instance.channel, ExecutorClock(), backend, target)
        authority = admin.auth.Authority(ledger, target, pairing)
        state = call(command="status", maintenance_id=result["report"]["gate"]["maintenance_id"])
        assert state["report_recorded"] and not state["unlocked"] and state["gate"] == result["report"]["gate"]
        print("重开目标机账本，原部署", original.operation_id)
        with patch.object(admin.actions, "_live", return_value=(backend.state, {})):
            actual, identity = handback(instance, agent, call, result, digest, restart_hub=True)
        if instance.desktop:
            ready = root / "desktop.ready"
            ready.touch(mode=0o600)
            print("请在桌面核对交还结果，核对完删除此文件继续部署并清理", ready, flush=True)
            deadline = time.monotonic() + 600
            while ready.exists() and time.monotonic() < deadline:
                time.sleep(1)
            if ready.exists():
                raise TimeoutError("等待桌面核对交还结果超时")
        deployed = instance.deploy(agent, 0)
        assert deployed.plan.expected_state == actual and deployed.plan.generation == 2
        assert deployed.operation_id != original.operation_id and instance.environment_revision() == 3
        grants = ledger.db.execute("SELECT json_extract(acceptance,'$.grant.binding.hub_incarnation') "
            "FROM grants WHERE operation=?", (deployed.operation_id,)).fetchall()
        assert [row[0] for row in grants] == [identity] * len(deployed.plan.steps)
        print("交还后重新部署", deployed.operation_id, "环境修订 3，新身份许可数", len(grants))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请启用 Python 断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop", action="store_true", help="Hub 重启后等待桌面审批，交还后暂停供桌面核对")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="p4-emergency-", dir="/tmp") as work:
        os.environ["CLOUDHELM_STATE_ROOT"] = work
        versions = [_release(1, CONFIG).artifacts]
        with hub(Path(work), None, versions, db_port=55649, channel_port=55650, desktop=args.desktop) as instance:
            exercise(Path(work), instance)
