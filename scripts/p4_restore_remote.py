"""在私有 Hub 和空的 Remote Agent 账本上核对维护状态与还原后的执行身份。"""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from types import SimpleNamespace
from unittest import TestCase

from pydantic import SecretStr

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.target_facts import collect_target_registration, register_target, replace_unplanned_target_executor
from modules.workflow.recovery_compare import TargetRequest
from packages.contracts.p1.remote_delivery import RemotePoll
from scripts import p4_recovery, p4_restore_compare
from scripts.p1.target_fixture import register_target_pool
from scripts.p4_permits_fixture import TARGET
from scripts.p4_restore_compare_check import Ledger, cli
from scripts.p4_sessions_fixture import PROJECT


def _enroll(uow, credential_id):
    token = SecretStr("chra1_" + token_urlsafe(32))
    enroll_remote(uow, credential_id=credential_id, project_id=PROJECT, target_id=TARGET.target_id,
                  installation_id=TARGET.installation_id, token=token, expires_at=datetime.now(UTC) + timedelta(hours=1))
    return token


class RestoreRemote:
    installation_id = TARGET.installation_id

    def __init__(self, root: Path):
        self.root = root
        self.directory = root / "remote"
        self.original = RemotePoll(executor_instance=TARGET.executor_instance, generation=TARGET.generation)

    def register(self, engine):
        with closing(Ledger(self.directory, self.installation_id, initialize=True)):
            pass
        with UnitOfWork(engine) as uow:
            proof = collect_target_registration(SimpleNamespace(read_registration=lambda: TARGET))
            register_target_pool(uow, TARGET)
            register_target(uow, PROJECT, proof)
            self.old_token = _enroll(uow, "remote-before-restore")
        assert not RemoteApplication(engine).bindings(self.old_token, self.original).bindings

    def inventory(self, first, source) -> Path:
        request = TargetRequest.model_validate(first["target_requests"][self.installation_id])
        assert not request.bindings
        # 目标机没有部署环境，盘点只需读取临时账本，不连接宿主的 Docker。
        config = dict(state_directory=self.directory, registration=TARGET.model_dump(mode="json"),
            docker_socket=self.directory / "docker.sock", resources=dict(
                mount_root=self.directory, cgroup_path=self.directory, cgroup_parent="drill",
                daemon_pid_file=self.directory / "docker.pid"))
        path = self.root / "remote-inventory.json"
        lock = self.directory / "maintenance"
        lock.touch(exist_ok=False)
        locked = p4_restore_compare.inventory(request, config)
        path.write_text(locked.model_dump_json(), encoding="utf-8")
        evidence = [*source, "--target-inventory", path]
        blocked = cli(p4_recovery, "inspect", *evidence, expected=1)
        assert blocked["blockers"] == {"target_unresolved": {self.installation_id: {
            "maintenance": True, "operations": [], "unexpected_bindings": []}}}
        denied = cli(p4_recovery, "authorize", *evidence, "--review-digest", blocked["review_digest"],
                     "--verified-target", self.installation_id, expected=1)
        assert denied["reason"] == "recovery_unresolved"
        lock.unlink()
        current = p4_restore_compare.inventory(request, config)
        assert current == locked.model_copy(update={"maintenance": False})
        path.write_text(current.model_dump_json(), encoding="utf-8")
        return path

    def check(self, engine):
        updated = TARGET.model_copy(update={"executor_instance": "p4-restored-executor",
                                            "generation": TARGET.generation + 1})
        with UnitOfWork(engine) as uow:
            proof = collect_target_registration(SimpleNamespace(read_registration=lambda: updated))
            replace_unplanned_target_executor(uow, PROJECT, TARGET.executor_instance, proof)
            # 旧凭据应在还原隔离时就已撤销，重新登记时不再撤销。
            token = _enroll(uow, "remote-after-restore")
        channel = RemoteApplication(engine)
        current = RemotePoll(executor_instance=updated.executor_instance, generation=updated.generation)
        check = TestCase()
        with check.assertRaisesRegex(TaskBoundaryError, "remote_authentication_failed"):
            channel.bindings(self.old_token, current)
        with check.assertRaisesRegex(TaskBoundaryError, "remote_executor_stale"):
            channel.bindings(token, self.original)
        assert not channel.bindings(token, current).bindings
        assert channel.poll(token, current).status == "idle"
        print("目标机维护期间授权被拒，换绑后新凭据查询成功，旧凭据和旧执行器均被拒绝", self.installation_id, flush=True)
