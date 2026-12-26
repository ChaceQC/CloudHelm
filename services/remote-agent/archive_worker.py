"""Fresh process for one archive step; no ledger or inherited network clients."""

import json
import os
import sys
import time

from .deadline import parent_death_signal


def main():
    parent_death_signal(int(sys.argv[1]))
    from packages.contracts.nodes.remote_channel import RemotePlan
    from . import archive_receipts, archives
    from .channel import Channel, RemoteChannelError
    from .docker_io import Docker
    from .ledger import RemoteError, private_directory
    from .resources import Resources

    request = json.loads(sys.stdin.buffer.read(2_000_001))
    deployment = RemotePlan.model_validate(request["deployment"])
    work_deadline = request["work_deadline"]
    channel = Channel(**request["channel"])
    try:
        docker = Docker(**request["docker"])
        resources = Resources.from_config(docker, request["resources"])
        directory = private_directory(request["directory"])
        facts = archives.prepare(
            channel,
            docker,
            deployment,
            directory,
            check_resources=lambda: resources.verify(deployment.plan.configuration.resources),
            node_root=os.environ.get("CLOUDHELM_NODE_ARTIFACT_ROOT"),
            archive_store_id=os.environ.get("CLOUDHELM_ARCHIVE_STORE_ID"),
            work_deadline=work_deadline,
            previous_completion=request["previous_completion"],
            registry_credentials=request.get("registry_credentials") or {},
        )
        if time.monotonic() >= work_deadline:
            raise RemoteError("remote_archive_deadline_exceeded")
        archive_receipts.record_completed(deployment, directory, facts)
        result = {"ok": True, "value": facts}
    except RemoteChannelError as error:
        result = {"ok": False, "code": error.code}
    except RemoteError as error:
        if not archives.known_rejection(deployment.plan, str(error)):
            raise
        result = {"ok": False, "code": str(error)}
    finally:
        channel.close()
    output = json.dumps(result, separators=(",", ":")).encode("utf-8")
    if len(output) > 131072:
        raise ValueError("result too large")
    sys.stdout.buffer.write(output)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        # A daemon, network, or validation error is reconciled under the original identity.
        raise SystemExit(1) from None
