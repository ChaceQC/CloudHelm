"""隔离库的交还演练。仅在进程内传递本轮凭据和维护消息，不开放普通远端接口。"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from types import SimpleNamespace
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import select, update

from database.commands import lock_and_get, save_result
from database.readiness import assert_recovery_baseline
from database.uow import UnitOfWork
from modules.delivery.emergency_application import (
    _approve, approval_command, query_decision, receive_receipt, receive_report,
)
from modules.delivery.emergency_store import maintenance_record
from modules.delivery.permit_clock import PermitClock
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.remote_auth import _authenticate_remote_credential, enroll_remote
from modules.delivery.remote_tables import remote_credentials, remote_results
from modules.delivery.target_facts import collect_target_observation, lock_target_execution, register_observation
from modules.identity.actors import AuthoritativeResource
from modules.identity.authentication import TOKEN_PREFIX, _token_digest, authenticate_current
from modules.identity.authorization import authorize_current
from modules.identity.bootstrap import _insert_session, _revoke_session
from modules.workflow.recovery import _current_recovery
from packages.contracts.p1.delivery_records import TargetObservation
from packages.contracts.p1.emergency_management import ApproveEmergencyHandback


class RecoveryChannel:
    def __init__(self, engine, approval, target):
        self.engine, self.approval = engine, approval
        self.identity = approval["recovery_id"]
        # 同一进程从隔离核对切到普通通道，沿用本次还原新建的身份和时钟。
        self.clock = PermitClock()
        self.clock.incarnation = self.identity
        self.key = SecretStr("chra1_" + token_urlsafe(32))
        assert target.installation_id == approval["installation_id"] and target.installation_id.startswith("p4-drill-")
        with UnitOfWork(engine) as uow:
            assert_recovery_baseline(uow.connection)
            assert _current_recovery(uow.connection) == self.identity
            enroll_remote(uow, credential_id="recovery-" + self.identity, project_id=approval["project_id"],
                target_id=target.target_id, installation_id=target.installation_id, token=self.key,
                expires_at=datetime.now(UTC) + timedelta(minutes=5))

    @contextmanager
    def transaction(self):
        with UnitOfWork(self.engine) as uow:
            db = uow.connection
            assert_recovery_baseline(db)
            assert _current_recovery(db) == self.identity
            credential = _authenticate_remote_credential(uow, self.key)
            lock_target_execution(db, credential["installation_id"])
            yield db, credential

    def report(self, result):
        # 新凭据不具备补交旧步骤结果的权限，只比对原库已经接收的内容。
        with self.transaction() as (db, _):
            digest = delivery_digest(result)
            saved = db.scalar(select(remote_results.c.value_json).where(remote_results.c.id == "result-" + digest[7:]))
            assert saved == result.model_dump(mode="json")

    def emergency_report(self, report):
        assert delivery_digest(report) == self.approval["recovery_result_digest"]
        with self.transaction() as (db, credential):
            return receive_report(db, credential, report, self.identity)

    def emergency_decision(self, maintenance_id):
        assert maintenance_id == self.approval["maintenance_id"]
        with self.transaction() as (db, credential):
            return query_decision(db, credential, maintenance_id, self.identity)

    def emergency_receipt(self, receipt):
        assert receipt.handback.maintenance_id == self.approval["maintenance_id"]
        with self.transaction() as (db, credential):
            return receive_receipt(db, credential, receipt, self.identity)

    def approve_as_owner(self):
        """模拟演练项目所有者重新登录。一次性会话在同一事务撤销。"""
        project, maintenance = self.approval["project_id"], self.approval["maintenance_id"]
        with UnitOfWork(self.engine) as uow:
            db = uow.connection
            assert_recovery_baseline(db)
            state, record = maintenance_record(db, project, maintenance)
            assert state.hub_incarnation == _current_recovery(db) == self.identity
            assert record.recheck_id and record.status == "awaiting_hub"
            assert record.recovery_result_digest == self.approval["recovery_result_digest"]
            bearer = SecretStr(TOKEN_PREFIX + token_urlsafe(32))
            session = uuid4().hex
            _insert_session(uow, "owner", session, _token_digest(bearer), 60)
            actor = authenticate_current(uow, bearer)
            resource = AuthoritativeResource(project, "project", project)
            grant = authorize_current(uow, actor, resource, "project.manage").envelope
            request = ApproveEmergencyHandback(recovery_result_digest=record.recovery_result_digest,
                resource_scope=record.report.gate.resource_scope, recheck_id=record.recheck_id)
            command = approval_command(grant, maintenance, request, uuid4().hex)
            assert lock_and_get(db, command) is None
            decision = _approve(db, command, project, maintenance, request)
            save_result(db, command, decision, status_code=200, authorization=grant)
            _revoke_session(uow, session)
            return decision

    def finish(self, agent, binding, inventory):
        target = agent.registration
        state = inventory.states[binding.binding_id]
        observation = TargetObservation(observation_id="recovered-" + uuid4().hex, binding_id=binding.binding_id,
            target_id=target.target_id, installation_id=target.installation_id,
            executor_instance=target.executor_instance, generation=target.generation,
            reconciled=not state.unregistered_resources, state=state,
            available_secret_refs=agent.backend.available_secret_refs(), observed_at=datetime.now(UTC))
        with UnitOfWork(self.engine) as uow:
            db = uow.connection
            assert_recovery_baseline(db)
            credential = _authenticate_remote_credential(uow, self.key)
            proof = collect_target_observation(SimpleNamespace(read_observation=lambda _: observation), binding)
            register_observation(uow, credential["project_id"], proof)
            db.execute(update(remote_credentials).where(
                remote_credentials.c.credential_id == credential["credential_id"]).values(revoked=True))
