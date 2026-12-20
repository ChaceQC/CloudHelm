"""仅供 P4 临时目录内的独立 Linux 演练入口，不接入常驻 Remote Agent。"""

import argparse
import json
import os
import socket
import stat
import subprocess
from contextlib import ExitStack, closing
from pathlib import Path
from urllib.parse import urlsplit

from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p0.emergency_contracts import EmergencyAccessProfile
from packages.contracts.p1.delivery_records import TargetRegistration
from . import emergency_ledger
from .backend import Backend
from .channel import Channel, read_private
from .docker_io import Docker
from .emergency_auth import Authority, issue_drill, send_request
from .emergency_workflow import LocalRequest, dispatch
from .ledger import Ledger, RemoteError
from .resources import Resources


def serve_once(path, backend, registration, authority, *, config=None):
    directory = path.parent.stat()
    if directory.st_uid != os.getuid() or stat.S_IMODE(directory.st_mode) != 0o710:
        raise RemoteError("emergency_socket_permissions_invalid")
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        listener.bind(str(path))
        try:
            os.chown(path, -1, directory.st_gid)
            path.chmod(0o660)
            listener.listen(1)
            with listener.accept()[0] as peer, ExitStack() as connections:
                peer.settimeout(10)
                request = LocalRequest.model_validate_json(peer.recv(4096))
                authority.authenticate(peer, request)
                try:
                    # 离线核对和恢复不依赖 Hub 凭据。只在重连时打开机器通道。
                    if request.command in ("report", "decision", "handback") and backend.channel is None:
                        backend.channel = connections.enter_context(closing(Channel(config["hub_url"],
                            config["token_file"], verify=config.get("ca_file", True))))
                    result = dispatch(backend, registration, request, authority)
                except RemoteError as error:
                    result = {"error": str(error)}
                peer.sendall(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        finally:
            path.unlink()


def serve_drill(config, revoke):
    registration = TargetRegistration.model_validate(config["registration"])
    state = Path(config["state_directory"]).resolve(strict=True)
    root = state.parent
    endpoint = Path(config["docker_socket"]).resolve()
    if (not registration.installation_id.startswith("p4-drill-") or not root.is_relative_to("/tmp")
            or root == Path("/tmp") or not endpoint.is_relative_to(root)
            or urlsplit(config["hub_url"]).hostname not in ("127.0.0.1", "::1")):
        raise RemoteError("emergency_isolated_drill_required")
    with closing(Ledger(state, registration.installation_id, maintenance=True)) as ledger:
        emergency_ledger.install(ledger)
        authority = Authority(ledger, registration, config["emergency_drill"])
        if revoke:
            authority.revoke()
            return
        docker = Docker(state / "docker-public", endpoint)
        resources = Resources(docker, **config["resources"])
        backend = Backend(ledger, docker, resources, None, secret_files=config["secret_files"])
        serve_once(root / "control" / "admin.sock", backend, registration, authority, config=config)


def main():
    parser = argparse.ArgumentParser(description="CloudHelm P4 本机应急演练")
    parser.add_argument("--isolated-drill", action="store_true")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--issue", metavar="PROFILE")
    parser.add_argument("--administrator-public-key-file")
    parser.add_argument("--approval-file")
    parser.add_argument("--approval-digest")
    mode.add_argument("--serve-once", metavar="CONFIG")
    mode.add_argument("--revoke", metavar="CONFIG")
    mode.add_argument("--socket")
    parser.add_argument("--signing-key-file")
    parser.add_argument("--request")
    args = parser.parse_args()
    if not args.isolated_drill:
        raise SystemExit("emergency_not_enabled_before_p4")
    try:
        if args.issue:
            if not args.signing_key_file or not args.administrator_public_key_file or not args.approval_file:
                parser.error("请指定所有者签名文件、管理员公钥文件和授权输出文件")
            signed = issue_drill(EmergencyAccessProfile.model_validate_json(read_private(args.issue)),
                read_private(args.administrator_public_key_file), read_private(args.signing_key_file))
            with os.fdopen(os.open(args.approval_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                    "w", encoding="utf-8") as output:
                output.write(signed.model_dump_json())
            print(json.dumps({"approval_digest": delivery_digest(signed.approval)}))
        elif args.socket:
            if not args.signing_key_file or not args.request or not args.approval_digest:
                parser.error("请指定管理员签名文件、授权摘要和本机命令")
            reply = send_request(args.socket, args.signing_key_file, LocalRequest.model_validate_json(args.request),
                args.approval_digest)
            result = json.loads(reply)
            if "error" in result:
                raise SystemExit(result["error"])
            print(reply)
        else:
            serve_drill(json.loads(read_private(args.serve_once or args.revoke)), bool(args.revoke))
    except RemoteError as error:
        raise SystemExit(str(error)) from None
    except (KeyError, ValueError, TypeError, OSError, subprocess.TimeoutExpired):
        raise SystemExit("emergency_configuration_or_state_unavailable") from None


if __name__ == "__main__":
    main()
