"""按现有工作区开发环境标识动态观测全部预览入口与上游容器地址。"""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network, ip_address, ip_interface

from packages.contracts.sandboxes.development import (
    WorkspaceDevelopmentEnvironmentObservation,
    WorkspaceDevelopmentEnvironmentSpec,
)

from .artifact_environment_docker import engine
from modules.builds.toolchain import ProbeFailure
from modules.execution.resource_envelopes import PREVIEW_ENVELOPE
from .preview_network import IPV6_DISABLED, addresses
from .workspace_development_journal import WorkspaceDevelopmentJournal


_PRIVATE_NETWORKS = tuple(IPv4Network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


class DevelopmentPreview:
    def __init__(self, development, resources):
        if getattr(development, "resources", None) is not resources:
            raise ValueError("preview_development_resources_mismatch")
        self.development, self.resources = development, resources

    def observe(self, prepare_operation_id: str) -> dict:
        access = self.development._access(prepare_operation_id, reconciliation=True)
        if access.intent.request.action != "prepare" or not access.client_request.preview:
            raise ProbeFailure("preview_development_prepare_identity_required")
        environment_id = access.environment["environment_id"]
        result: dict = {
            "environment_id": environment_id,
            "ready": False,
            "route_supported": False,
            "reservation_id": None,
            "allocation_state": None,
            "workspace_revision": None,
            "source_manifest_digest": None,
            "data_revision": None,
            "data_generation": None,
            "observed_at": None,
            "process_id": None,
            "target": None,
            "targets": {},
            "entry_targets": {},
        }
        with self.resources.admitted() as storage:
            binding = self.resources.environment(access, storage)
            if binding is None:
                return result
            resource = binding.request.resources
            if (
                resource.request_vector != PREVIEW_ENVELOPE
                or resource.accounted_vector != PREVIEW_ENVELOPE
                or resource.hard_limits != PREVIEW_ENVELOPE
            ):
                raise ProbeFailure("preview_development_reservation_mismatch")
            reservation_id = resource.identity.reservation_id
            allocation = binding.dispatcher.reconcile(reservation_id)
            result.update(reservation_id=reservation_id, allocation_state=allocation.state)
            if allocation.state != "active" or access.environment["state"] != "ready":
                return result
            controller = self.development._controller_for_access(access)
            controller.resource_binding = binding
            with binding.context():
                journal = WorkspaceDevelopmentJournal(storage)
                with journal.environment(environment_id) as session:
                    environment = session.read_environment()
                    if (
                        environment is None
                        or environment.get("state") != "ready"
                        or environment.get("pending_operation_id")
                        or environment.get("environment_revision") != access.environment["environment_revision"]
                    ):
                        return result
                    prior = WorkspaceDevelopmentEnvironmentObservation.model_validate(
                        environment["latest_observation_json"]
                    )
                    refreshed = environment.get("refresh_observation_json")
                    if refreshed is not None:
                        candidate = WorkspaceDevelopmentEnvironmentObservation.model_validate(refreshed)
                        if (
                            candidate.state == "ready"
                            and candidate.operation_id == prior.operation_id
                            and candidate.request_digest == prior.request_digest
                        ):
                            prior = candidate
                    if prior.state != "ready":
                        return result
                    result.update(
                        last_known_workspace_revision=prior.binding.workspace_revision,
                        last_known_source_manifest_digest=prior.source_manifest_digest,
                    )
                    base = WorkspaceDevelopmentEnvironmentSpec.model_validate(environment["spec"])
                    spec = WorkspaceDevelopmentEnvironmentSpec.model_validate(base.model_dump() | {
                        "binding": prior.binding,
                        "source_manifest_digest": prior.source_manifest_digest,
                        "data_revision": prior.data_revision,
                        "data_generation": prior.data_generation,
                    })
                    runtime = controller._runtime(spec, environment["prepare_operation_id"])
                    if runtime.docker is None:
                        runtime.discover(storage, prepare_operation_id=environment["prepare_operation_id"])
                    observed = runtime.observe_current(
                        prior.operation_id,
                        prior.request_digest,
                        spec,
                        storage,
                        prepare_operation_id=environment["prepare_operation_id"],
                    )
                    if (
                        observed is None
                        or observed.state != "ready"
                        or prior.runtime_fact is None
                        or observed.runtime_fact.process_id != prior.runtime_fact.process_id
                    ):
                        return result
                    targets, entry_targets = self._targets(runtime, binding)
                    primary_target = next(iter(entry_targets.values()), None)
                    result.update(
                        ready=True,
                        route_supported=bool(entry_targets),
                        workspace_revision=observed.binding.workspace_revision,
                        source_manifest_digest=observed.source_manifest_digest,
                        data_revision=observed.data_revision,
                        data_generation=observed.data_generation,
                        observed_at=observed.runtime_fact.runner.observed_at.isoformat(),
                        process_id=observed.runtime_fact.process_id,
                        target=primary_target,
                        targets=targets,
                        entry_targets=entry_targets,
                    )
                    return result

    @staticmethod
    def _targets(runtime, binding) -> tuple[dict[str, dict], dict[str, dict]]:
        docker = runtime.docker
        if docker is None or not docker.network_id or not docker.roles:
            raise ProbeFailure("preview_development_network_unconfirmed")
        binding.authorize_network(docker.network_id)
        network = engine("GET", "/networks/" + docker.network_id)
        labels = network.get("Labels") or {}
        if (
            network.get("Id") != docker.network_id
            or network.get("Internal") is not True
            or network.get("EnableIPv6") is not False
            or labels.get("cloudhelm.resource-binding") != binding.binding
        ):
            raise ProbeFailure("preview_development_network_unconfirmed")

        expected_ips = addresses(network, docker.roles)
        preview_entries = docker.preview_entries()
        entry_ports_by_service: dict[str, list[int]] = {}
        for entry in preview_entries:
            entry_ports_by_service.setdefault(entry["service"], []).append(entry["port"])

        targets: dict[str, dict] = {}
        for service_name in docker.roles:
            docker.verify_container(service_name, require_running=True)
            value = docker.inspect(service_name)
            if value["HostConfig"].get("Sysctls") != IPV6_DISABLED or value["HostConfig"].get("PortBindings"):
                raise ProbeFailure("preview_development_network_unconfirmed")
            endpoints = [
                item for item in value["NetworkSettings"]["Networks"].values()
                if item.get("NetworkID") == docker.network_id
            ]
            if len(endpoints) != 1:
                raise ProbeFailure("preview_development_target_unconfirmed")
            container_id = docker.containers[service_name]
            try:
                address = ip_address(endpoints[0]["IPAddress"])
                registered = ip_interface(network["Containers"][container_id]["IPv4Address"]).ip
            except (KeyError, ValueError):
                raise ProbeFailure("preview_development_target_unconfirmed") from None
            if (
                not isinstance(address, IPv4Address)
                or address != registered
                or str(address) != expected_ips[service_name]
                or endpoints[0].get("GlobalIPv6Address")
                or endpoints[0].get("IPv6Gateway")
                or not any(address in private for private in _PRIVATE_NETWORKS)
            ):
                raise ProbeFailure("preview_development_target_unconfirmed")

            svc_spec = docker.service_map.get(service_name)
            ports: list[int] = []
            for port in entry_ports_by_service.get(service_name, ()):
                if port not in ports:
                    ports.append(port)
            if svc_spec is not None:
                for port in docker._service_ports(svc_spec):
                    if port not in ports:
                        ports.append(port)
            targets[service_name] = {
                "ipv4": str(address),
                "address": str(address),
                "port": ports[0] if ports else None,
                "ports": ports,
                "protocol": "http",
                "container_id": container_id,
                "network_id": docker.network_id,
            }

        entry_targets: dict[str, dict] = {}
        for entry in preview_entries:
            service_name = entry["service"]
            if service_name not in targets:
                continue
            svc_target = targets[service_name]
            entry_targets[entry["name"]] = {
                "service": service_name,
                "ipv4": svc_target["ipv4"],
                "address": svc_target["ipv4"],
                "port": entry["port"],
                "mode": entry["mode"],
                "health_path": entry["health_path"],
                "docs_path": entry["docs_path"],
                "protocol": "http",
                "container_id": svc_target["container_id"],
                "network_id": docker.network_id,
            }
        return targets, entry_targets
