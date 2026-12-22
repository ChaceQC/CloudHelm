"""按批准的发布规格和步骤执行，并按原操作查询结果。"""

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import ComposeParseError, bind_environment_config
from modules.delivery.deployment_planning import plan_steps
from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p1.delivery_records import EnvironmentState
from packages.contracts.p1.migration_chain import NOTES_TITLE_HEAD, REFERENCE_CHAIN
from packages.contracts.p1.remote_bootstrap import REFERENCE_DATABASE_REFS
from packages.contracts.p1.remote_delivery import RemotePlan
from . import archive_receipts, archives, containers, emergency_ledger, observations, step_receipts
from .channel import read_private
from .deadline import GHCR_REJECTIONS
from .evidence import Collector
from .ledger import RemoteError, private_directory
from .loopback import entry, probe_internal


def _application_url(value, database_service=None):
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        raise RemoteError("remote_database_secret_scope_invalid") from None
    if (url.drivername != "postgresql+psycopg" or not url.host or url.username != "reference_app"
            or (database_service is not None and url.host != database_service)
            or url.database != "reference_notes" or url.port not in (None, 5432) or not url.password or url.query):
        raise RemoteError("remote_database_secret_scope_invalid")
    return url


class Backend:
    def __init__(self, ledger, docker, resources, channel, *, secret_files):
        self.ledger, self.docker, self.resources, self.channel = ledger, docker, resources, channel
        self.secret_files = dict(secret_files)
        if not ledger.directory.resolve().is_relative_to(resources.mount):
            raise RemoteError("remote_state_outside_admitted_filesystem")
        self.directory = private_directory(ledger.directory / "execution")
        self.current = None
        self.observed_deployment = None
        self.revision = None
        self.last_state = None
        self.evidence = Collector()
        # 仅常驻 Remote Agent 接管目标机回环端口。开发 Runner 复用执行配方。
        self.loopback = None
        self._hub_time = None

    def sync_hub_time(self, hub_time):
        # 从收到响应时开始计时，不把无法确定的网络耗时提前加进上报时间。
        self._hub_time = hub_time, time.clock_gettime_ns(time.CLOCK_BOOTTIME)

    def utc_now(self):
        if self._hub_time is None:
            # 离线发布验证和本机维护没有在线轮询。
            return datetime.now(UTC)
        sampled, received_ns = self._hub_time
        elapsed_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME) - received_ns
        return sampled + timedelta(microseconds=elapsed_ns // 1000)

    def validate(self, deployment):
        plan = deployment.plan
        try:
            expected = bind_environment_config(deployment.manifest.runtime, plan.configuration.configuration)
            if expected != plan.normalized_spec:
                raise RemoteError("remote_recipe_unsupported")
            steps, inputs = plan_steps(deployment.manifest, plan.binding, plan.configuration,
                expected, plan.expected_state, plan, recovery_of=getattr(plan, "recovery_of", None),
                ghcr_approval=getattr(plan, "ghcr_approval", None))
        except ComposeParseError:
            raise RemoteError("remote_recipe_unsupported") from None
        except TaskBoundaryError as error:
            raise RemoteError(error.code) from None
        if steps != plan.steps or inputs != plan.step_inputs:
            raise RemoteError("remote_step_recipe_mismatch")
        if self.loopback:
            self.loopback.require_available(plan)
        if self.current is None or self.current.operation_id != deployment.operation_id:
            self.last_state = None
        self.current = deployment
        self.check_current(deployment)
        # Reject a mismatched slot or a pending rotation before accepting work and transferring archives.
        self._check_database_inputs(deployment)

    def check_local_gate(self):
        if (self.ledger.directory / "maintenance").exists():
            raise RemoteError("remote_maintenance_active")
        if self.current is None:
            raise RemoteError("remote_plan_not_selected")
        emergency_ledger.check_normal(self.ledger, self.current)
        self.resources.verify(self.current.plan.configuration.resources)

    def check_current(self, deployment):
        self.check_local_gate()
        if self.utc_now() >= min(deployment.plan.start_before, deployment.approval.expires_at):
            raise RemoteError("remote_plan_expired")
        refs = deployment.plan.configuration.configuration.secret_refs
        if refs and not set(refs.values()) <= set(self.available_secret_refs()):
            raise RemoteError("remote_secret_reference_unavailable")
        if self.last_state is not None and self.observe(deployment) != self.last_state:
            raise RemoteError("remote_actual_state_drift")

    def available_secret_refs(self):
        available = []
        for reference, path in self.secret_files.items():
            try:
                value = read_private(path).decode("utf-8").strip()
                if reference == REFERENCE_DATABASE_REFS["DATABASE_URL"]:
                    _application_url(value)
                if value:
                    available.append(reference)
            except (RemoteError, OSError, UnicodeError):
                continue
        return tuple(sorted(available))

    def observe_retained(self, binding, baseline):
        row = self.ledger.db.execute(
            "SELECT id,digest,payload FROM operations WHERE binding=? AND status='succeeded' "
            "AND id NOT LIKE 'restart-%' ORDER BY rowid DESC LIMIT 1",
            (binding.binding_id,)).fetchone()
        if row is None:
            raise RemoteError("remote_closeout_baseline_missing")
        previous = RemotePlan.model_validate_json(row["payload"])
        plan = previous.plan
        if (previous.operation_id != row["id"] or previous.plan_digest != row["digest"] or plan.binding != binding
                or plan.release_id != baseline.release_id
                or plan.configuration.configuration.config_revision_id != baseline.config_revision_id):
            raise RemoteError("remote_original_operation_binding_invalid")
        state = self.observe(previous)
        # 连续两次归档中断也只增加环境修订，服务仍归属最后一次成功部署。
        if state.environment_revision == plan.expected_state.environment_revision + 1:
            state = state.model_copy(update={"environment_revision": baseline.environment_revision})
        if state != baseline and not state.unregistered_resources:
            state = state.model_copy(update={"unregistered_resources": ("retained-state-drift",)})
        return previous, state

    def observe_binding(self, binding):
        self.evidence.containers.clear()
        self.observed_deployment = None
        if self.loopback:
            self.loopback.published.pop(binding.binding_id, None)
        row = self.ledger.db.execute("SELECT id,status,payload FROM operations WHERE binding=? "
            "AND id NOT LIKE 'restart-%' ORDER BY rowid DESC LIMIT 1",
            (binding.binding_id,)).fetchone()
        if self.loopback and self.loopback.binding == binding and (
                row is None or row["status"] == "active" and self.ledger.step(row["id"], "service_update")):
            self.loopback.close()
        if row is not None:
            deployment = RemotePlan.model_validate_json(row["payload"])
            if deployment.plan.binding != binding or deployment.operation_id != row["id"]:
                raise RemoteError("remote_original_operation_binding_invalid")
            recovered = emergency_ledger.is_recovered(self.ledger, row["id"])
            if row["status"] == "closed_retained" and not recovered:
                baseline = self.ledger.db.execute("SELECT value FROM environments WHERE binding=?", (binding.binding_id,)).fetchone()
                if baseline is None:
                    raise RemoteError("remote_closeout_baseline_missing")
                retained = EnvironmentState.model_validate_json(baseline[0])
                if retained.release_id is None:
                    return retained
                deployment, state = self.observe_retained(binding, retained)
            elif (self.ledger.db.execute("PRAGMA user_version").fetchone()[0] == 1
                    and self.ledger.db.execute("SELECT 1 FROM closeouts WHERE operation=?", (row["id"],)).fetchone()):
                return deployment.plan.expected_state.model_copy(update={"unregistered_resources": ("unresolved-execution",)})
            else:
                state = emergency_ledger.observed_revision(self.ledger, deployment, self.observe(deployment))
            unresolved = self.ledger.db.execute("SELECT 1 FROM steps WHERE operation=? AND status='unknown' LIMIT 1",
                (deployment.operation_id,)).fetchone()
            if self.loopback and row["status"] in {"succeeded", "closed_retained"}:
                if (not unresolved and not state.unregistered_resources
                        and (recovered or row["status"] == "closed_retained"
                             or state.environment_revision == deployment.plan.expected_state.environment_revision + 1)
                        and all(service.state == "running" for service in state.services.values())):
                    try:
                        if self.loopback.binding is None:
                            self.resources.verify(deployment.plan.configuration.resources)
                        self.loopback.verify(self.docker, self._entry_origin(deployment, state))
                        # 恢复计划可以沿用旧入口容器。持续采样仍应匹配这次生效的计划。
                        self.observed_deployment = deployment
                        return state
                    except RemoteError:
                        state = state.model_copy(update={"unregistered_resources": ("entry-unreachable",)})
                if self.loopback.binding == binding:
                    self.loopback.close()
            if unresolved:
                state = state.model_copy(update={"unregistered_resources": (*state.unregistered_resources, "unresolved-execution")})
            return state
        from urllib.parse import quote

        filters = quote(json.dumps({"label": ["cloudhelm.namespace=" + binding.namespace]}))
        containers_present = self.docker.api("GET", "/containers/json?all=1&filters=" + filters)
        volumes = self.docker.api("GET", "/volumes").get("Volumes") or []
        networks = self.docker.api("GET", "/networks")
        unknown = bool(containers_present or any(item["Name"].startswith(binding.namespace + "-") for item in (*volumes, *networks)))
        return EnvironmentState(environment_revision=0,
            unregistered_resources=("unregistered-runtime",) if unknown else ())

    def _entry_origin(self, deployment, state):
        role, _ = entry(deployment.plan)
        service = state.services.get(role)
        if not service or not service.operation_id:
            raise RemoteError("remote_actual_state_drift")
        if service.operation_id == deployment.operation_id:
            return deployment
        # 只修后端或切回本地旧前端时，转发仍须验证正在运行的容器所属计划。
        source, _ = emergency_ledger.original(self.ledger, service.operation_id)
        if source.plan.binding != deployment.plan.binding:
            raise RemoteError("remote_actual_state_drift")
        return source

    def _environment(self, deployment, role):
        result = dict(deployment.plan.normalized_spec.services[role].environment)
        for key, reference in tuple(result.items()):
            if reference.startswith("secret://"):
                result[key] = read_private(self.secret_files[reference]).decode("utf-8").strip()
        return result

    def observe(self, deployment):
        published = set()
        state = observations.observe(self.docker, self.ledger, deployment, self._environment,
            self.evidence.containers, published)
        if self.loopback:
            self.loopback.published[deployment.plan.binding.binding_id] = published
        return state

    def execute(self, deployment, step, revision, *, grant_id=None):
        self.revision = revision
        self.last_state = None
        dispatch = {"artifact_prepare": self._artifacts, "runtime_input_check": self._inputs,
            "database_migrate": self._migrate, "service_update": self._services, "health_verify": self._health}
        try:
            result = dispatch[step.step_id](deployment, step)
        except RemoteError as error:
            # Docker 已应答失败时可以核对现场。连接中断时请求可能仍在执行，不能据此确认失败。
            if (step.kind == "artifact_prepare" and getattr(deployment.plan, "ghcr_approval", None)
                    and str(error) in GHCR_REJECTIONS):
                result = {"status": "failed_known", "reason_code": str(error)}
            elif step.step_id == "service_update" and str(error) == "remote_docker_request_unresolved":
                result = step_receipts.SERVICE_FAILURE
            elif step.step_id in {"service_update", "health_verify"} and str(error) == "remote_health_failed":
                result = step_receipts.HEALTH_FAILURE
            else:
                raise
        if grant_id and step.step_id in {"runtime_input_check", "service_update", "health_verify"}:
            directory = private_directory(self.directory / deployment.operation_id)
            step_receipts.record_completed(directory, deployment, step, grant_id, result)
        return self._observed_result(deployment, step, result)

    def query(self, deployment, step):
        self.last_state = None
        if step.kind == "artifact_prepare":
            return archive_receipts.query_completed(self.docker, deployment, self.directory / deployment.operation_id)
        intent = self.ledger.step(deployment.operation_id, step.step_id)
        # 开发 Runner 的临时账本只保存输入摘要。
        if intent is None or (intent if isinstance(intent, str) else intent["digest"]) != step.input_digest:
            return {"status": "unknown"}
        if step.kind == "database_migrate":
            # 网络或卷创建失败时数据库可能还不存在，此时启动查询容器也无法核对原操作。
            database = "/" + deployment.plan.binding.namespace + "-" + containers.database_service(deployment.plan)
            if not any(database in item["Names"] and item["State"] == "running"
                       for item in containers.inventory(self.docker, deployment)):
                return {"status": "unknown"}
            outcome = self._migration_process(deployment, step, query_only=True)
        elif step.step_id in {"runtime_input_check", "service_update", "health_verify"}:
            outcome = step_receipts.query_completed(self.directory / deployment.operation_id,
                deployment, step, intent["grant_id"], now=self.utc_now())
            if outcome is None and step.step_id != "service_update":
                return {"status": "unknown"}
        else:
            return {"status": "unknown"}
        return self._observed_result(deployment, step, outcome)

    def _observed_result(self, deployment, step, outcome):
        plan = deployment.plan
        self.last_state = state = self.observe(deployment)
        if step.kind == "runtime_input_check":
            return outcome if state == plan.expected_state else {"status": "unknown"}
        if step.kind == "artifact_prepare":
            return outcome
        if state.unregistered_resources:
            return {"status": "unknown"}
        target = plan.step_inputs["health_verify"]["database_revision"]
        if step.kind == "database_migrate":
            expected = plan.expected_state.database_revision if outcome["status"] == "failed_known" else target
            return outcome if state.database_revision == expected else {"status": "unknown"}
        if state.database_revision != target:
            return {"status": "unknown"}
        if outcome and outcome["status"] != "succeeded":
            return outcome
        if (state.environment_revision == plan.expected_state.environment_revision + 1
                and state.release_id == plan.release_id
                and state.config_revision_id == plan.configuration.configuration.config_revision_id
                and set(state.services) == set(plan.normalized_spec.services)
                and all(service.state == "running" for service in state.services.values())):
            return outcome or {"status": "succeeded"}
        # 没有执行结束的凭据时，混合状态本身无法证明 Docker 已停止处理原请求。
        if step.step_id == "service_update" and outcome is not None:
            return step_receipts.SERVICE_FAILURE
        return {"status": "unknown"}

    def previous_completion(self, deployment):
        binding = deployment.plan.binding
        row = self.ledger.db.execute(
            "SELECT id, digest, payload FROM operations WHERE binding=? AND status='succeeded' AND id!=? "
            "AND id NOT LIKE 'restart-%' "
            "ORDER BY rowid DESC LIMIT 1", (binding.binding_id, deployment.operation_id)).fetchone()
        if row is not None:
            try:
                previous = RemotePlan.model_validate_json(row["payload"])
                if (previous.operation_id == row["id"] and previous.plan_digest == row["digest"]
                        and previous.plan.binding == binding):
                    return archive_receipts.completion_record(previous)
            except (ValidationError, RemoteError):
                pass
        return None

    def _artifacts(self, deployment, step):
        work_deadline = time.monotonic() + step.max_runtime_seconds
        directory = self.directory / deployment.operation_id
        facts = archives.prepare_bounded(self.channel, self.docker, deployment, directory,
            resources=self.resources, work_deadline=work_deadline, previous_completion=self.previous_completion(deployment))
        return {"status": "succeeded", "archives": facts}

    def _check_database_inputs(self, deployment, *, running=False):
        plan = deployment.plan
        database = containers.database_service(plan)
        if database is None:
            return
        refs = plan.configuration.configuration.secret_refs
        if refs["POSTGRES_PASSWORD"] == refs["DATABASE_URL"]:
            raise RemoteError("remote_database_secret_scope_invalid")
        service = plan.step_inputs["health_verify"].get("migration_service", "backend")
        url = _application_url(self._environment(deployment, service)["DATABASE_URL"], database)
        owner = self._environment(deployment, database)
        if (not owner["POSTGRES_PASSWORD"] or owner["POSTGRES_DB"] != url.database
                or owner["POSTGRES_USER"] != "reference_owner"):
            raise RemoteError("remote_database_secret_scope_invalid")
        if running or database in plan.expected_state.services:
            actual = self.docker.inspect(plan.binding.namespace + "-" + database)
            previous = plan.expected_state.services.get(database)
            operation = previous.operation_id if previous else deployment.operation_id
            if (actual["Config"]["Labels"].get("cloudhelm.operation") != operation
                    or actual["Image"] != plan.step_inputs["service_update"]["expected_loaded_image_ids"][database]):
                raise RemoteError("remote_actual_state_drift")
            containers.check_database_mount(self.docker, plan, actual)
            environment = dict(value.split("=", 1) for value in actual["Config"].get("Env", ()) if "=" in value)
            if any(environment.get(key) != value for key, value in owner.items()):
                raise RemoteError("remote_database_secret_rotation_requires_plan")
        return service, url, owner

    def _inputs(self, deployment, step):
        if self.loopback:
            self.loopback.require_available(deployment.plan)
        update = deployment.plan.step_inputs["service_update"]
        containers.verify_images(self.docker, update, update["order"])
        self._check_database_inputs(deployment)
        return {"status": "succeeded", "configuration_digest": delivery_digest(deployment.plan.configuration)}

    def _migrate(self, deployment, step):
        self.check_local_gate()
        containers.prepare_storage(self.docker, deployment, self.revision, self.resources.authorize_network)
        database = containers.database_service(deployment.plan)
        name = deployment.plan.binding.namespace + "-" + database
        if database not in deployment.plan.expected_state.services:
            containers.create_service(self.docker, self.resources, deployment, database,
                self._environment(deployment, database), self.revision)
        containers.wait_ready(self.docker, name, condition="service_healthy",
            deadline=time.monotonic() + 60, failure="remote_database_readiness_unresolved")
        return self._migration_process(deployment, step, query_only=False)

    def _migration_process(self, deployment, step, *, query_only):
        # 查询进程沿用原操作和数据库身份，只读迁移账本与业务数据。
        from . import migration

        plan = deployment.plan
        chain = deployment.manifest.definition.deployment_migrations()
        service, application_url, owner = self._check_database_inputs(deployment, running=True)
        url = application_url.set(username=owner["POSTGRES_USER"], password=owner["POSTGRES_PASSWORD"])
        request = {"operation_id": deployment.operation_id, "input_digest": step.input_digest,
            "installation_id": plan.binding.installation_id,
            "database_instance_id": plan.step_inputs["database_migrate"]["database_instance_id"],
            "target_database_revision": plan.step_inputs["database_migrate"]["target_database_revision"],
            "migration_chain": [item.model_dump(mode="json") for item in chain],
            "reference_schema": chain == REFERENCE_CHAIN or (
                chain[:-1] == REFERENCE_CHAIN and chain[-1].revision == NOTES_TITLE_HEAD),
            "query_only": query_only, "expected_revision": plan.expected_state.database_revision}
        if not query_only:
            request["application_password"] = application_url.password
        script = Path(migration.__file__).read_text(encoding="utf-8")
        script += "\nimport sys\npayload=json.load(sys.stdin)\nprint(json.dumps(execute(payload['url'],payload['request'])))\n"
        name = plan.binding.namespace + ("-migration-query" if query_only else "-migration")
        image = plan.step_inputs["service_update"]["expected_loaded_image_ids"][service]
        raw = self.docker.command("run", "--name", name, "--rm", "-i", "--network", plan.binding.namespace + "-application",
            "--cgroup-parent", self.resources.parent, "--memory", str(plan.configuration.resources.memory_mib * 1024**2),
            "--cpus", str(plan.configuration.resources.cpu_millicores / 1000), "--pids-limit", str(plan.configuration.resources.pids),
            "--pull=never", "--entrypoint", "python", image, "-c", script,
            input_bytes=json.dumps({"url": url.render_as_string(hide_password=False), "request": request}).encode("utf-8"), timeout=600)
        fact = json.loads(raw)
        if (fact.get("operation_id") != deployment.operation_id or fact.get("input_digest") != step.input_digest):
            return {"status": "unknown"}
        if (not query_only and fact.get("status") == "failed_known"
                and fact["database_revision"] == request["expected_revision"]):
            return {"status": "failed_known", "reason_code": "remote_migration_rolled_back"}
        if (fact.get("status") != "succeeded" or fact.get("database_revision") != request["target_database_revision"]
                or fact.get("postchecks") != list(migration.POSTCHECKS)):
            return {"status": "unknown"}
        return {"status": "succeeded", "database_operation_id": fact["operation_id"],
            "database_input_digest": fact["input_digest"], "database_postchecks": fact["postchecks"]}

    def _services(self, deployment, step):
        plan = deployment.plan
        update = plan.step_inputs["service_update"]
        restart = [name for name in update["order"] if name in update["downtime_services"]]
        if self.loopback:
            self.loopback.require_available(plan)
        no_database = containers.database_service(plan) is None
        if no_database or step.kind == "approved_compensation":
            containers.verify_images(self.docker, update, restart)
        if no_database:
            self.check_local_gate()
            containers.prepare_storage(self.docker, deployment, self.revision, self.resources.authorize_network)
        # 只更新前端时，先确认沿用的 API 可用，再动旧前端。
        for role in restart:
            self._wait_dependencies(deployment, role, replaced=False)
        if self.loopback and entry(plan)[0] in restart:
            self.loopback.close()
        for role in reversed(restart):
            self.check_local_gate()
            name = plan.binding.namespace + "-" + role
            if any("/" + name in item["Names"] for item in containers.inventory(self.docker, deployment)):
                self.docker.api("POST", "/containers/" + name + "/stop?t=20", expected=(204, 304))
                self.docker.api("DELETE", "/containers/" + name)
        for role in restart:
            self._wait_dependencies(deployment, role, replaced=True)
            self.check_local_gate()
            containers.create_service(self.docker, self.resources, deployment, role,
                self._environment(deployment, role), self.revision)
        return {"status": "succeeded"}

    def _wait_dependencies(self, deployment, role, *, replaced):
        plan = deployment.plan
        for name, dependency in (plan.normalized_spec.services[role].depends_on or {}).items():
            if (name in plan.step_inputs["service_update"]["downtime_services"]) != replaced:
                continue
            actual = containers.wait_ready(self.docker, plan.binding.namespace + "-" + name,
                condition=dependency.condition, deadline=time.monotonic() + 60)
            if dependency.condition == "service_healthy" and containers.database_service(plan) is None:
                probe_internal(self.docker, deployment, name, actual)

    def _health(self, deployment, step):
        startup_deadline = time.monotonic() + 60
        while True:
            try:
                self._probe(deployment)
                break
            except RemoteError as error:
                if (str(error) in {"remote_network_ownership_conflict", "remote_actual_state_drift"}
                        or time.monotonic() >= startup_deadline):
                    raise
                time.sleep(1)
        window = deployment.plan.step_inputs["health_verify"]["window_seconds"]
        started, deadline, samples = self.utc_now(), time.monotonic() + window, 0
        while True:
            self._probe(deployment)
            samples += 1
            if time.monotonic() >= deadline:
                break
            time.sleep(2)
        return {"status": "succeeded", "health_started_at": started.isoformat(),
            "health_finished_at": self.utc_now().isoformat(), "health_samples": samples}

    def _probe(self, deployment, *, deadline=None):
        namespace = deployment.plan.binding.namespace
        health = deployment.plan.step_inputs["health_verify"]
        role, port = entry(deployment.plan)
        probes = health["http_probes"]
        for service in health["required_services"]:
            if service == role and self.loopback:
                continue  # 下面会同时核对入口容器、网桥和本机响应。
            actual = self.docker.inspect(namespace + "-" + service)
            if not actual["State"]["Running"]:
                raise RemoteError("remote_health_failed")
            if service != role and health["database_revision"] is None:
                probe_internal(self.docker, deployment, service, actual, deadline=deadline)
        if health["database_revision"] is None and not self.loopback:
            raise RemoteError("remote_health_failed")
        for probe in probes:
            if probe["service"] != role and health["database_revision"] is not None:
                code = "import sys, urllib.request; assert urllib.request.urlopen(sys.argv[1], timeout=2).status == int(sys.argv[2])"
                self.docker.command("exec", namespace + "-" + probe["service"], "python", "-c", code,
                    f"http://127.0.0.1:{probe.get('port', 8000)}" + probe["path"], str(probe["expected_status"]))
            elif not self.loopback:
                self.docker.command("exec", namespace + "-" + role, "wget", "-q", "-O", "/dev/null",
                    f"http://127.0.0.1:{port.target}" + probe["path"])
        if self.loopback:
            source = deployment
            if role not in deployment.plan.step_inputs["service_update"]["downtime_services"]:
                source = self._entry_origin(deployment, deployment.plan.expected_state)
            self.loopback.verify(self.docker, source, probes=probes, deadline=deadline)
