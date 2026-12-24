"""用临时 Hub、Remote 账本和真实便签数据库验证旧备份保持隔离。"""

from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from importlib import import_module
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import psycopg
from pydantic import SecretStr
from sqlalchemy import URL

from database.connection import create_engine_from_settings
from database.maintenance import initialize_database
from database.settings import DatabaseSettings
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.remote_application import RemoteApplication
from modules.identity.bootstrap import IdentityMaintenance
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from packages.contracts.p1.compose_contracts import ComposeEnvironmentConfig
from packages.contracts.p1.delivery_records import EnvironmentState, TargetObservation
from packages.contracts.p1.delivery_requests import (
    ApproveDeploymentPlanRequest, CreateDeploymentPlanRequest, CreateEnvironmentConfigRequest, CreateEnvironmentRequest,
)
from packages.contracts.p1.environment_secrets import CreateEnvironmentSecretRequest
from packages.contracts.p1.identity_requests import DisableUserRequest
from packages.contracts.p1.migration_chain import REFERENCE_CHAIN, REFERENCE_HEAD
from packages.contracts.p1.remote_delivery import RemoteObservationRequest, RemotePoll
from scripts import p4_backup, p4_recovery, p4_restore_compare
from scripts.p4_backup_drill import DOCKER, IMAGE, _postgres
from scripts.p4_permits_fixture import CONFIG, PROJECT, RELEASE, TARGET, enroll, release_inputs
from scripts.p4_sessions_fixture import create_pair, services

Ledger = import_module("services.remote-agent.ledger").Ledger


def cli(module, *arguments, expected=0):
    output, error = StringIO(), StringIO()
    with patch.object(sys, "argv", [module.__name__, *map(str, arguments)]), redirect_stdout(output), redirect_stderr(error):
        code = module.main()
    assert code == expected, (module.__name__, code, error.getvalue())
    return json.loads(output.getvalue() or error.getvalue())


def prepare_plan(hub, token):
    delivery = DeliveryApplication(hub.api.normal, hub.api.control,
                                   enqueue_deployment=engineering_enqueuer(hub.client, "deployment"))
    remote = RemoteApplication(hub.worker.normal)

    def command(request, target=None):
        result = delivery.command(hub.actor, PROJECT, request, idempotency_key=uuid4().hex, target_id=target)
        assert result.status_code in (200, 201), result.body.code
        return result.body

    with release_inputs():
        release = command(RELEASE)
        binding = command(CreateEnvironmentRequest(environment_id="compare-" + uuid4().hex,
            target_id=TARGET.target_id, installation_id=TARGET.installation_id)).object_id
        key_file = hub.directory / "delivery_secret.key"
        key_file.write_bytes(secrets.token_bytes(32))
        os.chmod(key_file, 0o600)
        os.environ["CLOUDHELM_DELIVERY_SECRET_KEY_FILE"] = str(key_file)
        pw_sec = delivery.create_secret(
            hub.actor, PROJECT, binding,
            CreateEnvironmentSecretRequest(name="POSTGRES_PASSWORD", kind="env", value=SecretStr("owner-compare-secret")),
        )
        url_sec = delivery.create_secret(
            hub.actor, PROJECT, binding,
            CreateEnvironmentSecretRequest(
                name="DATABASE_URL", kind="env",
                value=SecretStr("postgresql+psycopg://reference_app:app-compare-secret@postgres:5432/reference_notes"),
            ),
        )
        config = ComposeEnvironmentConfig(
            config_revision_id=CONFIG.config_revision_id,
            parameters=CONFIG.parameters,
            secret_refs={"POSTGRES_PASSWORD": pw_sec.secret_ref, "DATABASE_URL": url_sec.secret_ref},
        )
        command(CreateEnvironmentConfigRequest(release_id=release.object_id, expected_config_revision=0,
            configuration=config, resources=TARGET.capacity), binding)
        state = EnvironmentState(environment_revision=0)
        observation = TargetObservation(observation_id="empty", binding_id=binding, target_id=TARGET.target_id,
            installation_id=TARGET.installation_id, generation=TARGET.generation, executor_instance=TARGET.executor_instance,
            reconciled=True, state=state, observed_at=datetime.now(UTC))
        remote.observe(token, RemoteObservationRequest(observation=observation))
        plan = command(CreateDeploymentPlanRequest(release_id=release.object_id,
            config_revision_id=CONFIG.config_revision_id, expected_environment_revision=0,
            expected_state_digest=delivery_digest(state), start_before=datetime.now(UTC) + timedelta(hours=1)), binding)
        approval = command(ApproveDeploymentPlanRequest(plan_digest=plan.digest,
            expires_at=datetime.now(UTC) + timedelta(minutes=30)), plan.object_id)
        result = remote.poll(token, RemotePoll(executor_instance=TARGET.executor_instance, generation=TARGET.generation))
        assert result.deployment and result.deployment.operation_id == approval.operation_id, result.code
        return result.deployment


def prepare_hub(root):
    with psycopg.connect(dbname="postgres", autocommit=True) as admin:
        admin.execute("CREATE DATABASE hub OWNER cloudhelm_migrator")

    def settings(role):
        return DatabaseSettings(role, SecretStr(f"postgresql+psycopg://cloudhelm_{role}@/hub"))

    initialize_database(settings("migrator"))
    engine = create_engine_from_settings(settings("migrator"), purpose="maintenance")
    actor, token = enroll(IdentityMaintenance(engine), root)
    engine.dispose()
    for name in ("git", "artifacts"):
        (root / name).mkdir()
    with services(SimpleNamespace(runtime_dir=root, settings=settings), actor.session_id) as hub:
        task_id, _ = create_pair(hub)
        deployment = prepare_plan(hub, token)
    os.environ["PGUSER"] = "cloudhelm_migrator"
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], encoding="utf-8").strip()
    backup = cli(p4_backup, "hub", root / "backup", "--database", "hub", "--git", root / "git",
                 "--artifacts", root / "artifacts", "--freeze-id", "compare", "--code-ref", commit,
                 "--escrow-id", "drill")
    os.environ["PGUSER"] = "postgres"
    for name in ("isolated", "matching"):
        cli(p4_backup, "restore", root / "backup", "--digest", backup["manifest_sha256"],
            "--database", name, "--to", root / name)
    os.environ["CLOUDHELM_MIGRATOR_DATABASE_URL"] = "postgresql+psycopg://cloudhelm_migrator@/isolated"
    (root / "current").write_text("postgresql+psycopg://cloudhelm_migrator@/hub", encoding="utf-8")
    return task_id, deployment


@contextmanager
def project_database(root, deployment):
    socket = root / "project"
    socket.mkdir()
    namespace = deployment.plan.binding.namespace
    name = namespace + "-postgres"
    container = subprocess.check_output([
        *DOCKER, "run", "--rm", "--detach", "--network=none", "--pull=never", "--name", name,
        "--label", "cloudhelm.namespace=" + namespace, "--user", f"{os.getuid()}:{os.getgid()}",
        "--tmpfs", f"/var/lib/postgresql/data:mode=0700,uid={os.getuid()},gid={os.getgid()}",
        "--volume", f"{socket}:/var/run/postgresql", "--env", "POSTGRES_HOST_AUTH_METHOD=trust",
        "--env", "POSTGRES_USER=reference_owner", "--env", "POSTGRES_DB=reference_notes", IMAGE,
    ], encoding="utf-8").strip()
    try:
        for _ in range(60):
            if subprocess.run([*DOCKER, "exec", container, "pg_isready", "-h", "127.0.0.1", "-U", "reference_owner",
                               "-d", "reference_notes"], capture_output=True).returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("临时项目数据库未就绪")
        step = next(item for item in deployment.plan.steps if item.kind == "database_migrate")
        with closing(Ledger(root / "remote", TARGET.installation_id)) as ledger:
            ledger.receive(deployment)
            # 在隔离账本中模拟迁移已经开始，但进程没有保存迁移结果。
            ledger.db.execute("INSERT INTO steps VALUES (?,?,?,?,'unknown',NULL)",
                              (deployment.operation_id, step.step_id, step.input_digest, "drill-grant"))
        request = dict(operation_id=deployment.operation_id, installation_id=TARGET.installation_id,
            database_instance_id=name, input_digest=step.input_digest, target_database_revision=REFERENCE_HEAD,
            expected_revision=None, migration_chain=[item.model_dump() for item in REFERENCE_CHAIN],
            application_identity="reference_app", application_password=secrets.token_urlsafe(32),
            reference_schema=True, query_only=False)
        url = URL.create("postgresql+psycopg", username="reference_owner", database="reference_notes",
                         query={"host": str(socket)})
        migration = import_module("services.remote-agent.migration")
        result = migration.execute(url, request, directory=Path("examples/standalone-project/backend/migrations/versions"))
        assert result["status"] == "succeeded"
        with psycopg.connect(host=str(socket), user="reference_owner", dbname="reference_notes", autocommit=True) as db:
            sql = """SELECT operation_id, input_digest, version_num, v.xmin::text, o.xmin::text
                     FROM cloudhelm_delivery.operations o CROSS JOIN public.alembic_version v"""
            before = db.execute(sql).fetchall()
            assert len(before) == 1 and before[0][:3] == (deployment.operation_id, step.input_digest, REFERENCE_HEAD)
            yield
            assert db.execute(sql).fetchall() == before
    finally:
        subprocess.run([*DOCKER, "stop", "--timeout", "5", container], capture_output=True, check=True)


def check_newer_task(root, task_id, authorize, unchanged):
    # 另建一份任务完成后的对照库，便于单独检查目标机变化。
    with psycopg.connect(dbname="postgres", autocommit=True) as db:
        db.execute("CREATE DATABASE completed TEMPLATE hub")
    (root / "current").write_text("postgresql+psycopg://cloudhelm_migrator@/completed", encoding="utf-8")
    # 只构造独立的任务状态和报告索引，不走正式验收或批准任务完成。
    with psycopg.connect(dbname="completed") as db:
        db.execute("""INSERT INTO cloudhelm.task_completion_reports
                      (report_id,task_id,command_id,report_json,report_digest)
                      SELECT 'drill-report',task_id,created_by_command_id,'{}',%s
                      FROM cloudhelm.tasks JOIN cloudhelm.task_declarations USING (declaration_id) WHERE task_id=%s""",
                   (delivery_digest({}), task_id))
        db.execute("""UPDATE cloudhelm.tasks SET state='completed', completion_report_id='drill-report',
                      ordinary_progress_closed=true, version=version+1, control_revision=control_revision+1
                      WHERE task_id=%s""", (task_id,))
    assert cli(p4_recovery, *authorize, "--review-digest", unchanged["review_digest"],
               expected=1)["reason"] == "recovery_review_changed"
    task = cli(p4_recovery, "inspect", "--current-hub-file", root / "current",
               "--target-inventory", root / "inventory", expected=1)
    assert list(task["blockers"]) == ["changed_tasks"]
    assert task["blockers"]["changed_tasks"] == [{"task_id": task_id, "backup_state": "active",
        "current_state": "completed", "current_completion_report_id": "drill-report"}]
    assert cli(p4_recovery, *authorize, "--review-digest", task["review_digest"],
               expected=1)["reason"] == "recovery_unresolved"
    (root / "current").write_text("postgresql+psycopg://cloudhelm_migrator@/hub", encoding="utf-8")


def compare(root, task_id, deployment):
    with closing(Ledger(root / "remote", TARGET.installation_id, initialize=True)):
        pass
    config = dict(state_directory=str(root / "remote"), registration=TARGET.model_dump(mode="json"),
        docker_socket="/var/run/docker.sock", resources=dict(mount_root=str(root),
            cgroup_path=str(root), cgroup_parent="drill", daemon_pid_file=str(root / "unused")))
    (root / "remote.json").write_text(json.dumps(config), encoding="utf-8")
    first = cli(p4_recovery, "inspect", expected=1)
    assert set(first["blockers"]) == {"task_inventory_missing", "target_inventory_scope"}, first["blockers"]
    evidence = ("--current-hub-file", root / "current", "--target-inventory", root / "inventory")
    authorize = ["authorize", *evidence, "--verified-target", TARGET.installation_id]
    for workflow in first["workflows"]:
        assert workflow["state"] == "ENQUEUED"
        authorize.extend(["--allow-workflow", workflow["workflow_id"]])

    def inspect(review, code):
        request = review["target_requests"][TARGET.installation_id]
        (root / "request").write_text(json.dumps(request), encoding="utf-8")
        inventory = cli(p4_restore_compare, "--request", root / "request", "--config", root / "remote.json")
        (root / "inventory").write_text(json.dumps(inventory), encoding="utf-8")
        return cli(p4_recovery, "inspect", *evidence, expected=code)

    unchanged = inspect(first, 0)
    assert not unchanged["blockers"] and len(unchanged["workflows"]) == 4
    # 管理员停用账号不会产生任务事件。只在另一份原库副本中修改，保留后续的相同状态对照组。
    with psycopg.connect(dbname="postgres", autocommit=True) as admin:
        admin.execute("CREATE DATABASE disabled TEMPLATE hub")
    url = "postgresql+psycopg://cloudhelm_migrator@/disabled"
    engine = create_engine_from_settings(DatabaseSettings("migrator", SecretStr(url)), purpose="maintenance")
    IdentityMaintenance(engine).disable_user(DisableUserRequest(user_id="owner"))
    engine.dispose()
    (root / "current").write_text(url, encoding="utf-8")
    disabled = cli(p4_recovery, "inspect", *evidence, expected=1)
    assert disabled["blockers"] == {"changed_operations": ["users"]}
    assert cli(p4_recovery, *authorize, "--review-digest", disabled["review_digest"],
               expected=1)["reason"] == "recovery_unresolved"
    print("停用用户后，任务未变化，旧备份授权仍被拒绝。")
    check_newer_task(root, task_id, authorize, unchanged)
    with patch.dict(os.environ, CLOUDHELM_MIGRATOR_DATABASE_URL="postgresql+psycopg://cloudhelm_migrator@/matching"):
        other = cli(p4_recovery, "inspect", *evidence, expected=1)
        assert other["blockers"] == {"target_inventory_mismatch": [TARGET.installation_id]}
        agreed = inspect(other, 0)
        assert cli(p4_recovery, *authorize, "--review-digest", agreed["review_digest"])["status"] == "ready"
    with project_database(root, deployment):
        report = inspect(first, 1)
        assert set(report["blockers"]) == {"changed_environments", "target_unresolved"}
        change, = report["blockers"]["changed_environments"]
        assert (change["backup_database_revision"], change["current_database_revision"]) == (None, REFERENCE_HEAD)
        assert report["blockers"]["target_unresolved"][TARGET.installation_id]["operations"] == [deployment.operation_id]
        assert cli(p4_recovery, *authorize, "--review-digest", unchanged["review_digest"],
                   expected=1)["reason"] == "recovery_review_changed"
        assert cli(p4_recovery, *authorize, "--review-digest", report["review_digest"],
                   expected=1)["reason"] == "recovery_unresolved"
        assert report["workflows"] == first["workflows"]
        with psycopg.connect(dbname="isolated") as db:
            row = db.execute("""SELECT mode, has_database_privilege('cloudhelm_worker','isolated','CONNECT'),
                has_database_privilege('cloudhelm_api','isolated','CONNECT'),
                (SELECT count(*) FROM dbos.workflow_status WHERE status='ENQUEUED'),
                (SELECT count(*) FROM cloudhelm.agent_runs WHERE state='queued')
                FROM cloudhelm.runtime_baseline""").fetchone()
            assert row == ("recovery_required", False, False, 4, 2), row
    print("旧任务完成记录阻断授权，4 个工作流和 2 个 Run 保持排队。远端迁移记录仍为 1 条。")


def main():
    if not __debug__:
        raise RuntimeError("请启用 Python 断言")
    os.umask(0o077)
    for key in list(os.environ):
        if key.startswith(("PG", "CLOUDHELM_", "DBOS_")):
            del os.environ[key]
    with TemporaryDirectory(prefix="p4-compare-", dir="/tmp") as directory:
        root = Path(directory)
        with _postgres(root / "source"):
            compare(root, *prepare_hub(root))
    print("临时容器和演练目录已清理。", datetime.now(UTC).isoformat())


if __name__ == "__main__":
    main()
