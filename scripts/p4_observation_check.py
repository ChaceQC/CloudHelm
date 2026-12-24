"""WSL 定向检查。数据库为一次性实例，容器观测只使用本地构造的数据。"""

import secrets
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

from sqlalchemy import URL, create_engine, text

from packages.contracts.p1.delivery_records import EnvironmentState
from packages.contracts.p1.migration_chain import REFERENCE_CHAIN, REFERENCE_HEAD
from scripts.p1.database_fixture import database_fixture

backend = import_module("services.remote-agent.backend")
channel = import_module("services.remote-agent.channel")
migration = import_module("services.remote-agent.migration")


def check_migration():
    directory = Path("examples/standalone-project/backend/migrations/versions")
    request = dict(operation_id="original", installation_id="installation", database_instance_id="fixture",
        input_digest="sha256:" + "a" * 64, target_database_revision=REFERENCE_HEAD, expected_revision=None,
        migration_chain=[revision.model_dump() for revision in REFERENCE_CHAIN], reference_schema=True,
        application_identity="reference_app",
        application_password=secrets.token_urlsafe(32), query_only=False)
    with database_fixture(port=55643, initialize=False) as fixture:
        url = URL.create("postgresql+psycopg", username="cloudhelm_fixture_admin", host="127.0.0.1",
            database="cloudhelm", port=fixture.port,
            password=channel.read_private(fixture.runtime_dir / "bootstrap_password").decode("utf-8"))
        with patch.object(migration, "_record_success", side_effect=ValueError):
            assert migration.execute(url, request, directory=directory)["status"] == "failed_known"
        # 丢弃成功响应。查询不给迁移脚本目录，必须从原操作记录和数据库恢复结果。
        migration.execute(url, request, directory=directory)
        query = request | {"query_only": True}
        actual = migration.execute(url, query)
        assert actual["status"] == "succeeded" and actual["postchecks"] == migration.POSTCHECKS
        assert migration.execute(url, query | {"operation_id": "other"})["status"] == "unknown"
        assert migration.execute(url, query | {"input_digest": "sha256:" + "b" * 64})["status"] == "unknown"
        engine = create_engine(url, hide_parameters=True)
        with engine.begin() as connection:
            assert connection.scalar(text("SELECT count(*) FROM cloudhelm_delivery.operations")) == 1
            connection.execute(text("DROP INDEX public.ix_notes_updated_at"))
        engine.dispose()
        assert migration.execute(url, query)["status"] == "unknown"


def check_services(directory):
    spec = Obj(ports=(), restart="always", environment={}, configs=None)
    services = {name: spec for name in ("postgres", "backend", "frontend")}
    binding = Obj(namespace="test", installation_id="fixture")
    digest = "sha256:" + "a" * 64
    step = Obj(kind="service_update", step_id="service_update", input_digest=digest)

    def deployment(version, baseline):
        images = {role: "sha256:" + ("0" if role == "postgres" else version) * 64 for role in services}
        artifacts = [Obj(role=role, manifest_digest=image, config_digest=image) for role, image in images.items()]
        inputs = {"service_update": {"expected_loaded_image_ids": images, "downtime_services": ["backend", "frontend"]},
            "database_migrate": {"database_identity": "reference_owner", "database_name": "reference_notes"},
            "health_verify": {"database_revision": "0003", "database_service": "postgres"}}
        plan = Obj(binding=binding, expected_state=baseline, release_id="release-" + version,
            step_inputs=inputs, normalized_spec=Obj(services=services, configs=None, secret_file_mounts={}, config_file_mounts={}),
            docker_identity_kind="oci_config",
            configuration=Obj(configuration=Obj(config_revision_id="config-" + version), secret_digests={}))
        return Obj(operation_id="operation-" + version, plan_digest=digest, plan=plan, manifest=Obj(artifacts=artifacts))

    def container(source, role):
        return {"Id": source.operation_id + "-" + role,
            "Image": source.plan.step_inputs["service_update"]["expected_loaded_image_ids"][role],
            "Config": {"Labels": backend.containers.labels(source, source.plan.expected_state.environment_revision + 1)},
            "HostConfig": {"RestartPolicy": {"Name": spec.restart}}, "State": {"Running": True},
            "NetworkSettings": {"Networks": {"test-application": {}}}}

    old = deployment("1", EnvironmentState(environment_revision=0))
    live = {"test-" + role: container(old, role) for role in services}
    docker = Obj(inspect=live.__getitem__, api=lambda *_: [{"Names": [name]} for name in live],
        command=lambda *_: b"0003")
    ledger = Mock(directory=directory)
    ledger.step.return_value = {"digest": digest, "grant_id": "grant"}
    ledger.db.execute.return_value.fetchone.return_value = {"digest": digest, "payload": "previous"}
    agent = backend.Backend(ledger, docker, Obj(mount=directory), None)
    baseline = agent.observe(old).model_copy(update={"database_revision": "0002"})
    new = deployment("2", baseline)
    live["test-backend"] = container(new, "backend")
    with patch.object(backend.RemotePlan, "model_validate_json", return_value=old):
        assert agent.query(new, step)["status"] == "unknown"
        mixed = agent.last_state
        assert mixed.environment_revision == 2 and mixed.release_id is None and mixed.database_revision == "0003"
        assert mixed.services["backend"].release_id == "release-2" and mixed.services["frontend"].release_id == "release-1"
        agent._services = Mock(side_effect=backend.RemoteError("remote_docker_request_unresolved"))
        assert agent.execute(new, step, 2, grant_id="grant")["status"] == "failed_known"
        assert agent.query(new, step)["status"] == "failed_known" and agent._services.call_count == 1
        live["test-frontend"]["Image"] = digest
        assert agent.query(new, step)["status"] == "unknown"
        assert agent.last_state.services["frontend"].release_id is None

    recovery = deployment("2", mixed)
    recovery.operation_id, recovery.plan.recovery_of = "repair", new.operation_id
    recovery.plan.step_inputs["service_update"]["downtime_services"] = ["frontend"]
    live["test-frontend"] = container(recovery, "frontend")
    ledger.step.side_effect = lambda op, kind: None if (op, kind) == ("repair", "database_migrate") else ledger.step.return_value
    ledger.db.execute.side_effect = lambda sql, params: Mock(fetchone=lambda: {"digest": digest, "payload": params[0]})
    with patch.object(backend.RemotePlan, "model_validate_json", side_effect={old.operation_id: old, new.operation_id: new}.get):
        step.kind = "approved_compensation"
        assert agent.query(recovery, step)["status"] == "succeeded"
        assert agent.last_state.environment_revision == 3 and agent.last_state.services["backend"] == mixed.services["backend"]
        health = Obj(kind="health_verify", step_id="health_verify", input_digest=digest)
        agent._health = Mock(side_effect=backend.RemoteError("remote_health_failed"))
        assert agent.execute(recovery, health, 3, grant_id="grant")["status"] == "failed_known"
        assert agent.query(recovery, health)["status"] == "failed_known"


if __name__ == "__main__":
    with TemporaryDirectory() as root:
        check_services(Path(root))
    check_migration()
    print("部分服务更新、原操作查询、事务失败及迁移成功后丢响应检查通过")
