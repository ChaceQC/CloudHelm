"""用合成 OCI 归档检查节点的 GHCR 拉取、容器启动和断线核对，不连接网络或 Docker。"""

import io
import json
import os
import tarfile
import time
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from pydantic import ValidationError

from modules.artifacts.oci_archive import inspect_oci_archive
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import bind_environment_config
from modules.delivery.deployment_planning import ghcr_authorized, plan_steps
from modules.delivery.ghcr import GhcrError, ghcr_image_from_archive
from modules.delivery.release_recipe import compile_release_runtime, delivery_digest
from packages.contracts.p1.build_artifacts import ArtifactLimits
from packages.contracts.p1.build_records import build_artifact_record
from packages.contracts.p1.ghcr import GhcrUploadApproval
from packages.contracts.p1.project_descriptor import REFERENCE_NOTES_DESCRIPTOR
from packages.contracts.p1.remote_delivery import RemotePlan
from scripts.p1.check_artifact_content import archive, digest, image
from scripts.p4_emergency_fixture import _BUILTIN_NOTES_COMPOSE, deployment
from scripts.p5_ghcr_check import Response

node = import_module("services.remote-agent.backend")
Agent = import_module("services.remote-agent.runtime").Agent


def recipe(artifacts, approval, *, identity="oci_config", namespace=None):
    base = deployment()
    binding = base.plan.binding
    if namespace:
        binding = binding.model_copy(update={"namespace": namespace})
    target = base.plan.model_copy(update=dict(binding=binding, docker_identity_kind=identity))
    runtime = compile_release_runtime(_BUILTIN_NOTES_COMPOSE, artifacts, delivery=REFERENCE_NOTES_DESCRIPTOR.delivery)
    manifest = base.manifest.model_copy(update=dict(artifacts=artifacts, runtime=runtime))
    config = base.plan.configuration
    spec = bind_environment_config(runtime, config.configuration)
    steps, inputs = plan_steps(manifest, binding, config, spec, target.expected_state, target,
                               ghcr_approval=approval)
    for key in ("artifact_prepare", "service_update"):
        assert inputs[key]["pull"] == "never" and inputs[key]["build"] is False
    plan = target.model_copy(update=dict(normalized_spec=spec, ghcr_approval=approval,
        manifest_digest=delivery_digest(manifest), steps=steps, step_inputs=inputs))
    value = delivery_digest(plan)
    approved = base.approval.model_copy(update=dict(plan_digest=value, operation_id="deployment-" + value[7:]))
    result = RemotePlan(operation_id=approved.operation_id, plan_digest=value, plan=plan,
                        manifest=manifest, approval=approved)
    result = RemotePlan.model_validate_json(result.model_dump_json())
    node.Backend.validate(Mock(loopback=None, current=None), result)
    return result


def main():
    members = image(compressed=True)
    raw = {"frontend": archive(image()), "backend": archive(members), "postgres": archive(image()) + bytes(512)}
    artifacts = tuple(build_artifact_record(role, inspect_oci_archive(io.BytesIO(data), ArtifactLimits()))
                      for role, data in raw.items())
    backend = artifacts[1]
    scope = dict(project_id="drill-project", repository="example/notes")
    ref = ghcr_image_from_archive(io.BytesIO(raw["backend"]), **scope, artifact=backend,
                                  pull_identity="node", max_bytes=backend.archive_bytes)
    approved = recipe(artifacts, GhcrUploadApproval(image=ref, push_identity="publisher", approved_for_upload=True))
    local = recipe(artifacts, None)
    check, hub, docker = TestCase(), Mock(), Mock()
    approval = approved.plan.ghcr_approval
    with patch.dict(os.environ, CLOUDHELM_GHCR_APPROVAL_ID=approval.operation_id):
        assert ghcr_authorized(approval) and ghcr_authorized(None)
        for changes in (dict(repository="other/notes"), dict(pull_identity="other"),
                        dict(max_bytes=ref.max_bytes + 1), dict(project_id="other")):
            changed = approval.model_copy(update={"image": ref.model_copy(update=changes)})
            assert not ghcr_authorized(changed)
            wire = approved.model_dump(mode="json")
            wire["plan"]["ghcr_approval"] = changed.model_dump(mode="json")
            with check.assertRaisesRegex(ValidationError, "deployment_ghcr_binding_invalid"):
                RemotePlan.model_validate(wire)
    with patch.dict(os.environ, CLOUDHELM_GHCR_APPROVAL_ID=""):
        assert not ghcr_authorized(approval) and ghcr_authorized(None)
    with check.assertRaisesRegex(TaskBoundaryError, "deployment_ghcr_binding_invalid"):
        recipe(artifacts, changed)
    hub.download.side_effect = lambda operation, item, output, **kw: output.write(raw[item.role])
    docker.api.return_value = dict(Id=backend.config_digest, Os="linux", Architecture="amd64",
                                   RootFS=dict(Layers=json.loads(members[3][1])["rootfs"]["diff_ids"]))
    blobs = {digest(data): data for _, data, _ in members[2:]}

    def respond(method, path, **kwargs):
        assert method == "GET"
        if path.startswith("/token?"):
            return Response(200, b'{"token":"test-session"}')
        if path == "/v2/example/notes/manifests/" + backend.manifest_digest:
            return Response(200, blobs[backend.manifest_digest])
        assert path.startswith("/v2/example/notes/blobs/")
        return Response(200, blobs[path.rsplit("/", 1)[1]])

    def prepare(item, parent):
        directory = parent / item.operation_id
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        return node.archives.prepare(hub, docker, item, directory, check_resources=lambda: {"available_bytes": 2**30},
                                     work_deadline=time.monotonic() + 30)

    with (TemporaryDirectory() as temp, patch("modules.delivery.ghcr_registry._request", side_effect=respond) as http,
          patch.dict(os.environ, CLOUDHELM_GHCR_PULL_CREDENTIAL_FILE=temp + "/credential")):
        root = Path(temp)
        credential = root / "credential"
        credential.touch(mode=0o600)
        ledger = Mock(directory=root)
        executor = node.Backend(ledger, docker, Mock(mount=root), hub)
        executor.observe = Mock(return_value=approved.plan.expected_state)
        agent = Agent(ledger, hub, None, executor, None)
        step = approved.plan.steps[0]
        intent = dict(digest=step.input_digest, result=None, grant_id="test-grant")
        fixture = dict(**scope, access="pull", identity="node", username="actor", token="read-fixture")
        for field, value in dict(project_id="other", repository="other/notes", identity="other", access="push").items():
            credential.write_text(json.dumps(fixture | {field: value}), encoding="utf-8")
            with check.assertRaisesRegex(node.RemoteError, "remote_ghcr_access_denied"):
                prepare(approved, root / field)
        assert not http.called
        credential.write_text(json.dumps(fixture), encoding="utf-8")
        with patch.dict(blobs, {backend.manifest_digest: b"{}"}):
            with check.assertRaisesRegex(node.RemoteError, "remote_archive_content_mismatch"):
                prepare(approved, root / "wrong-digest")
        with patch("modules.delivery.ghcr_registry._request", side_effect=GhcrError("ghcr_transfer_unknown")) as lost:
            with check.assertRaisesRegex(node.RemoteError, "remote_archive_transfer_unknown"):
                prepare(approved, executor.directory)
            assert agent._original(approved, step, intent).status == "unknown"
            assert lost.call_count == 1
        part_name = backend.storage_id + ".tar.part"
        with patch.object(node.archives, "_measure_layers",
                          side_effect=node.RemoteError("remote_unpack_bound_exceeded")):
            with check.assertRaisesRegex(node.RemoteError, "remote_unpack_bound_exceeded"):
                prepare(approved, root / "measure-fail")
        assert not os.path.lexists(root / "measure-fail" / approved.operation_id / part_name)
        with patch.object(node.archive_receipts, "image_layers", side_effect=tarfile.TarError("corrupt")):
            with check.assertRaises(tarfile.TarError):
                prepare(approved, root / "layers-fail")
        assert not os.path.lexists(root / "layers-fail" / approved.operation_id / part_name)
        assert not hub.download.called and not docker.command.called
        executor.directory = root / "lost-report"
        directory = executor.directory / approved.operation_id
        facts = prepare(approved, executor.directory)
        assert [call.args[1].role for call in hub.download.call_args_list] == ["frontend", "postgres"]
        node.archive_receipts.record_completed(approved, directory, facts)
        http.reset_mock()
        assert agent._original(approved, step, intent).status == "succeeded"
        with patch.dict(docker.api.return_value, Architecture="arm64"):
            assert agent._original(approved, step, intent).status == "unknown"
        stale_dir = root / "stale-part" / approved.operation_id
        stale_dir.mkdir(mode=0o700, parents=True)
        stale_part = stale_dir / part_name
        stale_part.write_bytes(b"stale-partial-bytes")
        os.chmod(stale_part, 0o644)
        with check.assertRaisesRegex(node.RemoteError, "remote_archive_file_not_private"):
            prepare(approved, root / "stale-part")
        assert stale_part.is_file()
        os.chmod(stale_part, 0o600)
        assert prepare(approved, root / "stale-part") == facts
        assert not os.path.lexists(stale_part)
        assert (stale_dir / (backend.storage_id + ".tar")).is_file()
        http.reset_mock()
        hub.reset_mock()
        prepare(local, root)
        assert hub.download.call_count == 3 and not http.called
        assert all(call.args[:2] == ("image", "load") for call in docker.command.call_args_list)
        assert node.containers.runtime_image(local.plan, "backend").startswith("cloudhelm/")
        docker.api.reset_mock()
        docker.api.return_value = {"Id": "created"}
        docker.inspect.return_value = {"Image": backend.manifest_digest}
        with check.assertRaisesRegex(node.RemoteError, "remote_loaded_image_identity_mismatch"):
            node.containers.create_service(docker, Mock(), approved, "backend", {}, 1)
        assert docker.api.call_count == 1 and docker.api.call_args.args[2]["Image"] == backend.config_digest
    print("节点离线检查通过，覆盖拉取权限、摘要、断线核对、平台、容器镜像和归档交付。")


if __name__ == "__main__":
    main()
