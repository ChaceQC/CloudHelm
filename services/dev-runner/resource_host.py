"""Explicit root maintenance entry for registered local execution boundaries."""

import json
import fcntl
import os
import re
import socket
import stat
import struct
from importlib import import_module
from contextlib import contextmanager

from pydantic import Field

from database.connection import create_engine_from_settings
from database.settings import load_database_settings
from database.uow import UnitOfWork
from modules.runner_gateway.application import ResourceApplication
from modules.execution.dispatch import ResourceDispatcher
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.identity.cli import SafeArgumentParser
from modules.platform_paths import resource_control_socket, runtime_gid, runtime_uid
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.execution.protocol import BACKEND, STORAGE_BACKEND
from .resource_channel import MAX_MESSAGE, SOCKET
from .resource_cli import LocalRunnerConfiguration, read_registration_file
from .resource_ledger import ResourceLedger, initialize_ledger
from .resource_recovery import rebind_host, reconcile_host
from .resource_runtime import ResourceRunner
from .preview_network import PROXY_CGROUP_PATTERN


class HostConfiguration(Contract):
    registrations: tuple[LocalRunnerConfiguration, ...] = Field(min_length=1, max_length=64)
    preview_proxy_cgroup: str | None = Field(default=None, pattern=PROXY_CGROUP_PATTERN)


class HostRequest(Contract):
    action: str = Field(pattern="^(accept|start|query|stop|network)$")
    executor_id: Identifier
    reservation_id: Identifier
    network_id: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")


def boundary_for(configuration, ledger):
    registration = configuration.runner
    if registration.backend == BACKEND:
        module = import_module("services.dev-runner.resource_limits")
        return module.DockerScratchBoundary(registration, configuration.argv)
    if configuration.argv:
        raise ValueError("resource_managed_backend_rejects_custom_argv")
    if registration.backend == STORAGE_BACKEND:
        module = import_module("services.dev-runner.resource_storage")
        return module.StorageBoundary(registration)
    module = import_module("services.dev-runner.resource_development")
    return module.DevelopmentBoundary(registration, ledger)


@contextmanager
def _host_lock():
    socket_path = resource_control_socket()
    descriptor = os.open(socket_path + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        state = os.fstat(descriptor)
        if not stat.S_ISREG(state.st_mode) or state.st_uid != 0 or state.st_nlink != 1 or state.st_mode & 0o077:
            raise ValueError("resource_host_lock_identity_mismatch")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("resource_host_already_running") from None
        if os.path.lexists(socket_path):
            previous = os.lstat(socket_path)
            if not stat.S_ISSOCK(previous.st_mode) or previous.st_uid != 0:
                raise ValueError("resource_host_socket_identity_mismatch")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.settimeout(1)
                try:
                    probe.connect(socket_path)
                except ConnectionRefusedError:
                    current = os.lstat(socket_path)
                    if (current.st_dev, current.st_ino) != (previous.st_dev, previous.st_ino):
                        raise ValueError("resource_host_socket_changed")
                    os.unlink(socket_path)
                else:
                    raise ValueError("resource_host_socket_has_live_listener")
        yield
    finally:
        os.close(descriptor)


def initialize(configuration):
    if os.geteuid() != 0:
        raise ValueError("resource_host_explicit_root_maintenance_required")
    pool = configuration.registrations[0].pool
    for entry in configuration.registrations:
        if entry.pool != pool:
            raise ValueError("resource_local_host_registration_mismatch")
        boundary_for(entry, None)  # Check the recipe before recording an immutable registration.
    with _host_lock():
        initialize_ledger(pool, tuple(entry.runner for entry in configuration.registrations))


def local_runners(configuration):
    runners = {}
    for entry in configuration.registrations:
        identity = entry.runner.executor_instance_id
        if identity in runners:
            raise ValueError("resource_host_duplicate_runner")
        ledger = ResourceLedger(entry.pool, entry.runner)
        runners[identity] = ResourceRunner(ledger, boundary_for(entry, ledger))
    if runners.keys() != set(configuration.registrations[0].pool.pool.executor_instance_ids):
        raise ValueError("resource_ledger_full_registration_required")
    return runners


def serve(configuration, application):
    from modules.bootstrap_hooks import register_all_hooks

    register_all_hooks()
    with _host_lock():
        runners = local_runners(configuration)
        reconcile_host(runners, application)
        dispatchers = {key: ResourceDispatcher(application, runner) for key, runner in runners.items()}
        _serve_dispatchers(dispatchers, configuration.preview_proxy_cgroup)


def _serve_dispatchers(dispatchers, preview_proxy_cgroup=None):
    socket_path = resource_control_socket()
    service_uid, service_gid = runtime_uid(), runtime_gid()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(socket_path)
        identity = os.lstat(socket_path)
        os.chown(socket_path, 0, service_gid)
        os.chmod(socket_path, 0o660)
        listener.listen(8)
        try:
            while True:
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(50)
                    try:
                        _, uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                        if uid not in {0, service_uid}:
                            raise ValueError("resource_host_peer_rejected")
                        with connection.makefile("rb") as stream:
                            raw = stream.readline(MAX_MESSAGE + 1)
                        if len(raw) > MAX_MESSAGE or not raw.endswith(b"\n"):
                            raise ValueError("resource_host_request_bound_exceeded")
                        request = HostRequest.model_validate_json(raw)
                        dispatcher = dispatchers[request.executor_id]
                        if request.action == "network":
                            if request.network_id is None:
                                raise ValueError("resource_network_identity_required")
                            dispatcher._request(request.reservation_id)
                            with dispatcher.runner.ledger.locked() as db:
                                resources, fact = dispatcher.runner._read(db, request.reservation_id)
                                if fact.state != "running":
                                    raise ValueError("resource_network_requires_running_binding")
                                application = dispatcher.application
                                application.check_start(request.reservation_id)
                                from .resource_network import authorize

                                authorize(dispatcher.runner.boundary, resources, request.network_id,
                                          preview_proxy_cgroup=preview_proxy_cgroup)
                            dispatcher.reconcile(request.reservation_id)
                            receipt = dispatcher.runner.query(request.reservation_id)
                            response = {"status": "ok", "receipt": receipt.model_dump(mode="json")}
                            connection.sendall(json.dumps(response, separators=(",", ":")).encode("utf-8") + b"\n")
                            continue
                        if request.network_id is not None:
                            raise ValueError("resource_network_identity_unexpected")
                        method = {"accept": dispatcher.deliver, "start": dispatcher.start,
                                  "stop": dispatcher.stop, "query": dispatcher.reconcile}[request.action]
                        method(request.reservation_id)
                        receipt = dispatcher.runner.query(request.reservation_id)
                        response = {"status": "ok", "receipt": None if receipt is None else receipt.model_dump(mode="json")}
                    except Exception:
                        response = {"status": "rejected"}  # No database/configuration/daemon exception text.
                    try:
                        connection.sendall(json.dumps(response, separators=(",", ":")).encode("utf-8") + b"\n")
                    except OSError:
                        pass  # A lost reply does not stop the host or erase its durable receipt.
        finally:
            current = os.lstat(socket_path)
            if stat.S_ISSOCK(current.st_mode) and (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                os.unlink(socket_path)


def main():
    parser = SafeArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("register", "initialize", "rebind", "serve", "serve-independent",
                                          "enable-preview-slot", "add-build-storage"))
    parser.add_argument("--registration-file", required=True)
    parser.add_argument("--updated-registration-file")
    parser.add_argument("--preview-registration-file")
    parser.add_argument("--build-registration-file")
    arguments = parser.parse_args()
    engine = None
    try:
        if os.geteuid() != 0:
            raise ValueError("resource_host_explicit_root_maintenance_required")
        if arguments.build_registration_file is not None and arguments.action != "add-build-storage":
            raise ValueError("resource_build_registration_unexpected")
        if arguments.preview_registration_file is not None and arguments.action != "enable-preview-slot":
            raise ValueError("resource_preview_registration_unexpected")
        if (arguments.updated_registration_file is not None) != (arguments.action == "rebind"):
            raise ValueError("resource_updated_registration_argument_mismatch")
        configuration = read_registration_file(arguments.registration_file, HostConfiguration)
        if arguments.action == "rebind":
            updated = read_registration_file(arguments.updated_registration_file, HostConfiguration)
            with _host_lock():
                rebind_host(local_runners(configuration), configuration, updated)
            print(json.dumps({"status": "rebound", "runner_count": len(configuration.registrations)}))
            return 0
        if arguments.action == "initialize":
            initialize(configuration)
            print(json.dumps({"status": "initialized", "runner_count": len(configuration.registrations)}))
            return 0
        if arguments.action == "serve-independent":
            # Another host's Runner: no database settings are read and no engine exists.
            from .resource_host_independent import serve_independent

            serve_independent(configuration)
            return 0
        role = "migrator" if arguments.action in {"register", "enable-preview-slot", "add-build-storage"} else "worker"
        from modules.bootstrap_hooks import register_all_hooks

        register_all_hooks()
        engine = create_engine_from_settings(load_database_settings(role), purpose="maintenance" if role == "migrator" else "control")
        if arguments.action == "register":
            with UnitOfWork(engine) as uow:
                for entry in configuration.registrations:
                    register_pool_in_uow(uow, entry.pool)
                    register_runner_in_uow(uow, entry.runner)
            print(json.dumps({"status": "registered", "runner_count": len(configuration.registrations)}))
        elif arguments.action == "enable-preview-slot":
            if arguments.preview_registration_file is None:
                raise ValueError("resource_preview_registration_required")
            updated = read_registration_file(arguments.preview_registration_file, HostConfiguration)
            from .resource_preview_registration import enable_preview_slot

            with _host_lock():
                result = enable_preview_slot(engine, configuration, updated)
            print(json.dumps({"status": result}))
        elif arguments.action == "add-build-storage":
            if arguments.build_registration_file is None:
                raise ValueError("resource_build_registration_required")
            updated = read_registration_file(arguments.build_registration_file, HostConfiguration)
            from .resource_build_registration import add_build_storage

            with _host_lock():
                result = add_build_storage(engine, configuration, updated)
            print(json.dumps({"status": result}))
        else:
            serve(configuration, ResourceApplication(engine, engine))
        return 0
    except Exception as error:
        code = str(error) if type(error) is ValueError else "resource_host_unavailable"
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code):
            code = "resource_host_rejected"
        print(json.dumps({"status": "rejected", "code": code}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
