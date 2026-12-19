"""WSL 定向检查。只操作临时宿主目录，Docker 和内核探测由测试输入提供。"""

from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from modules.execution import dispatch
from modules.execution.cli import LocalRunnerConfiguration
from packages.contracts.p0.resource_contracts import AllocationIdentity, HostResourcePool, ResourceRequest, ResourceVector
from packages.contracts.p1.resource_protocol import (
    BACKEND, PoolRegistration, ReserveResourcesRequest, RunnerRegistration, resource_request_digest,
)

host = import_module("services.dev-runner.resource_host")
limits = import_module("services.dev-runner.resource_limits")
ledger = import_module("services.dev-runner.resource_ledger")
recovery = import_module("services.dev-runner.resource_recovery")
CHECK = TestCase()
IMAGE = "sha256:" + "a" * 64
ARGV = ("true",)
CAPACITY = ResourceVector(memory_mib=64, cpu_millicores=100, pids=8, disk_bytes=4 * 1024**2)


def configuration(hub="hub", generation=1):
    pool = HostResourcePool(
        host_resource_pool_id="shared", physical_host_id=ledger.observed_host_id(),
        executor_instance_ids=("one", "two"), capacity_revision=1, configured_budget=CAPACITY,
        measured_allocatable_capacity=CAPACITY, unknown_occupancy_upper_bound=ResourceVector(),
        host_identity_evidence_ref="host", capacity_evidence_ref="capacity", group_limits_evidence_ref="limits",
    )
    registration = PoolRegistration(pool=pool, hub_incarnation=hub, resource_generation=generation)
    return host.HostConfiguration(registrations=tuple(LocalRunnerConfiguration(
        pool=registration, argv=ARGV, runner=RunnerRegistration(
            executor_instance_id=key, physical_host_id=pool.physical_host_id, host_resource_pool_id="shared",
            hub_incarnation=hub, resource_generation=generation, maximum=CAPACITY, cpu_period_us=100000,
            capability_evidence_ref="evidence", image_id=IMAGE, recipe_digest=limits.recipe_digest(IMAGE, ARGV),
        )) for key in pool.executor_instance_ids))


def request(key, runner):
    identity = AllocationIdentity(
        reservation_id=key, operation_id="op-" + key, resource_group_id="group-" + key,
        resource_group_digest=runner.registration.recipe_digest, host_resource_pool_id="shared",
        executor_instance_id=runner.registration.executor_instance_id, hub_incarnation=runner.registration.hub_incarnation,
        resource_generation=runner.registration.resource_generation, cpu_period_us=100000,
    )
    value = ResourceRequest(identity=identity, request_digest=IMAGE, request_vector=CAPACITY,
                            accounted_vector=CAPACITY, hard_limits=CAPACITY)
    return value.model_copy(update={"request_digest": resource_request_digest(value)})


def run(root, containers):
    original, updated = configuration(), configuration("recovered", 2)
    pool = original.registrations[0].pool
    registrations = tuple(entry.runner for entry in original.registrations)
    with CHECK.assertRaisesRegex(ValueError, "ledger_missing"):
        host.local_runners(original)
    CHECK.assertFalse(ledger.ROOT.exists())
    with CHECK.assertRaisesRegex(ValueError, "unaccounted_container"):
        ledger.initialize_ledger(pool, registrations)
    containers.clear()
    ledger.initialize_ledger(pool, registrations)
    runners = host.local_runners(original)
    first = runners["one"]
    job = request("first", first)
    CHECK.assertEqual(first.accept(job, backend=BACKEND).state, "accepted")
    with patch.object(first.boundary, "start", return_value={}) as launch:
        receipt = first.start("first", lambda: None)
        launch.assert_called_once()
    submitted = ReserveResourcesRequest(expected_version=1, expected_control_revision=1,
        expected_input_validity_revision=1, expires_at_utc=datetime(2030, 1, 1, tzinfo=UTC), resources=job)
    with (patch.object(dispatch, "UnitOfWork") as unit, patch.object(dispatch, "assert_schema_ready"),
          patch.object(dispatch, "lock_pool", return_value=pool)):
        rows = unit.return_value.__enter__.return_value.connection.execute.return_value
        rows.all.return_value = [("first", submitted.model_dump(mode="json"), receipt.sequence,
                                  receipt.model_dump(mode="json"), {"state": "orphaned"})]
        with CHECK.assertRaisesRegex(ValueError, "behind_hub"):
            dispatch.check_local_ledger(Mock(), pool, [])
        CHECK.assertEqual(dispatch.check_local_ledger(Mock(), pool, [(job, receipt)]), {"first"})
    containers.append({"Labels": {limits.LABEL: receipt.process_binding, "cloudhelm.reservation": "first"},
                       "State": "running"})
    db_file = first.ledger.path
    backup = db_file.read_bytes()
    db_file.unlink()
    with CHECK.assertRaisesRegex(ValueError, "ledger_missing"):
        first.query("first")
    with CHECK.assertRaisesRegex(ValueError, "ledger_missing"):
        host.local_runners(original)
    with CHECK.assertRaisesRegex(ValueError, "existing_state"):
        ledger.initialize_ledger(pool, registrations)
    CHECK.assertFalse(db_file.exists())
    db_file.write_bytes(b"invalid database")
    db_file.chmod(0o600)
    with CHECK.assertRaisesRegex(ValueError, "ledger_corrupt"):
        host.local_runners(original)
    db_file.write_bytes(backup)
    runners = host.local_runners(original)
    first, second = runners["one"], runners["two"]
    with patch.object(first.boundary, "observe", return_value=("running", False, {})) as observe:
        recovery.reconcile_host(runners)
        observe.assert_called_once_with(job)
    CHECK.assertEqual(first.start("first", lambda: CHECK.fail("重复启动")), receipt)
    with CHECK.assertRaisesRegex(ValueError, "occupancy_unresolved"):
        recovery.rebind_host(runners, original, updated)
    with patch.object(first.boundary, "observe", side_effect=OSError):
        CHECK.assertEqual(first.query("first").state, "unknown")
    CHECK.assertEqual(second.accept(request("busy", second), backend=BACKEND).state, "closed_unstarted")
    with patch.object(first.boundary, "observe", return_value=("stopped", False, {})):
        CHECK.assertFalse(first.query("first").disk_reclaimed)
    CHECK.assertEqual(second.accept(request("retained", second), backend=BACKEND).state, "closed_unstarted")
    with patch.object(first.boundary, "stop", return_value=(True, {})):
        CHECK.assertTrue(first.stop("first").disk_reclaimed)
    with CHECK.assertRaisesRegex(ValueError, "unaccounted_container"):
        recovery.reconcile_host(runners)
    containers.clear()
    group = root / "cloudhelmresourceleftover.slice"
    group.mkdir()
    with CHECK.assertRaisesRegex(ValueError, "unaccounted_group"):
        recovery.rebind_host(runners, original, updated)
    group.rmdir()
    recovery.rebind_host(runners, original, updated)
    with CHECK.assertRaisesRegex(ValueError, "registration_conflict"):
        host.local_runners(original)
    runners = host.local_runners(updated)
    recovery.reconcile_host(runners)
    CHECK.assertTrue(runners["one"].query("first").disk_reclaimed)
    second = runners["two"]
    CHECK.assertEqual(second.accept(request("next", second), backend=BACKEND).state, "accepted")
    with second.ledger.locked() as db:
        db.execute("DELETE FROM allocations WHERE reservation_id='next'")
    with CHECK.assertRaisesRegex(ValueError, "ledger_incomplete"):
        runners["one"].query("first")


if __name__ == "__main__":
    stale = [{"Labels": {limits.LABEL: "old", "cloudhelm.reservation": "old"}, "State": "running"}]
    with TemporaryDirectory(dir=Path.home()) as temp:
        path = Path(temp)
        with (patch.object(ledger, "ROOT", path / "resources"),
              patch.multiple(recovery, CGROUP_ROOT=path, RUNTIME_ROOT=path),
              patch.object(recovery, "engine", return_value=stale),
              patch.object(limits.DockerScratchBoundary, "check_capability", return_value=None)):
            run(path, stale)
    print("P4-06 Runner 账本、原操作核对、共享宿主和换绑检查通过。")
