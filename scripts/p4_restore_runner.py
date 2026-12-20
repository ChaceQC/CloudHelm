"""在临时宿主账本和隔离 Hub 上核对恢复前后的 Runner 登记与凭据。"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from unittest.mock import patch

from pydantic import SecretStr

from database.uow import UnitOfWork
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.execution.runner_application import RunnerChannelApplication
from modules.execution.runner_auth import RunnerChannelError, enroll_runner
from packages.contracts.p1.runner_channel import RunnerBinding
from scripts import p4_recovery
from scripts.p4_restore_compare_check import cli
from scripts.p4_runner_check import CHECK, configuration, host, ledger, recovery


def _enroll(uow, credential_id):
    token = SecretStr("chru1_" + token_urlsafe(32))
    enroll_runner(uow, credential_id=credential_id, host_resource_pool_id="shared",
                  token=token, expires_at=datetime.now(UTC) + timedelta(hours=1))
    return token


class RestoreRunner:
    def __init__(self, directory):
        self.directory = directory
        self.original = configuration()
        self.binding = RunnerBinding(executor_instance_id="one", resource_generation=1)

    @contextmanager
    def _isolated_host(self):
        # 仅模拟空闲宿主的 Docker 和系统目录，登记与换绑都写入本次演练的 SQLite 账本。
        with (patch.object(ledger, "ROOT", self.directory / "resources"),
              patch.multiple(recovery, CGROUP_ROOT=self.directory, RUNTIME_ROOT=self.directory),
              patch.object(recovery, "engine", return_value=[])):
            yield

    def register(self, engine):
        pool = self.original.registrations[0].pool
        runners = tuple(entry.runner for entry in self.original.registrations)
        with self._isolated_host():
            ledger.initialize_ledger(pool, runners)
        with UnitOfWork(engine) as uow:
            register_pool_in_uow(uow, pool)
            for runner in runners:
                register_runner_in_uow(uow, runner)
            self.old_token = _enroll(uow, "before-restore")
        before = RunnerChannelApplication(engine).hello(self.old_token, self.binding)
        assert before.pool == pool and before.runners == runners

    def rebind(self, report, authorize):
        assert report["runner_pools"] == [
            {"host_resource_pool_id": "shared", "hub_incarnation": "hub", "resource_generation": 1}]
        missing = cli(p4_recovery, *authorize, expected=1)
        assert missing["reason"] == "recovery_pool_registration_required"
        original = self.directory / "original.json"
        original.write_text(self.original.model_dump_json(), encoding="utf-8")
        stale = cli(p4_recovery, *authorize, "--registration-file", original, expected=1)
        assert stale["reason"] == "recovery_pool_registration_mismatch"

        self.updated = configuration(report["hub_incarnation"], 2)
        with self._isolated_host():
            recovery.rebind_host(host.local_runners(self.original), self.original, self.updated)
        registration = self.directory / "rebound.json"
        registration.write_text(self.updated.model_dump_json(), encoding="utf-8")
        return registration

    def check(self, engine):
        channel = RunnerChannelApplication(engine)
        with self._isolated_host():
            with CHECK.assertRaisesRegex(ValueError, "resource_local_registration_conflict"):
                host.local_runners(self.original)
            recovery.reconcile_host(host.local_runners(self.updated), channel.resources)
        with UnitOfWork(engine) as uow:
            token = _enroll(uow, "after-restore")
        current = self.binding.model_copy(update={"resource_generation": 2})
        with CHECK.assertRaisesRegex(RunnerChannelError, "runner_authentication_failed"):
            channel.hello(self.old_token, current)
        with CHECK.assertRaisesRegex(RunnerChannelError, "runner_executor_stale"):
            channel.hello(token, self.binding)
        after = channel.hello(token, current)
        assert after.pool == self.updated.registrations[0].pool
        assert after.runners == tuple(entry.runner for entry in self.updated.registrations)
        print("共享池两台 Runner 换绑成功，旧凭据和旧登记均被拒绝", after.pool.hub_incarnation, flush=True)
