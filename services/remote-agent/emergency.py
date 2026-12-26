"""生产可用的本机应急维护入口：由节点配置显式启用，支持单次与常驻 Unix Socket 监听。"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import stat
import subprocess
from contextlib import ExitStack, closing
from pathlib import Path

from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.records import TargetRegistration
from packages.contracts.maintenance.emergency import EmergencyAccessProfile
from . import emergency_ledger
from .backend import Backend
from .channel import Channel, read_private
from .docker_io import Docker
from .emergency_auth import Authority, issue_approval, send_request
from .emergency_workflow import LocalRequest, dispatch
from .ledger import Ledger, RemoteError
from .resources import Resources


def _check_socket_parent(path: Path):
    if path.is_symlink() or path.parent.is_symlink():
        raise RemoteError("emergency_socket_permissions_invalid")
    directory = path.parent.stat()
    if directory.st_uid != os.getuid() or stat.S_IMODE(directory.st_mode) != 0o710:
        raise RemoteError("emergency_socket_permissions_invalid")
    return directory


def _handle_peer(peer, backend, registration, authority, *, config=None) -> None:
    with peer, ExitStack() as connections:
        peer.settimeout(10)
        opened_channel = False
        try:
            request = LocalRequest.model_validate_json(peer.recv(4096))
            authority.authenticate(peer, request)
            # 离线核对和恢复不依赖 Hub 凭据，只在重连同步时打开机器通道。
            if request.command in ("report", "decision", "handback") and backend.channel is None:
                if config is None:
                    raise RemoteError("remote_channel_unavailable")
                backend.channel = connections.enter_context(
                    closing(Channel(config["hub_url"], config["token_file"], verify=config.get("ca_file", True)))
                )
                opened_channel = True
            result = dispatch(backend, registration, request, authority)
        except RemoteError as error:
            result = {"error": str(error)}
        except (ValueError, KeyError, TypeError):
            result = {"error": "emergency_request_invalid"}
        finally:
            if opened_channel:
                backend.channel = None
        peer.sendall(json.dumps(result, ensure_ascii=False).encode("utf-8"))


def serve_once(path, backend, registration, authority, *, config=None) -> None:
    path = Path(path)
    directory = _check_socket_parent(path)
    if path.exists():
        path.unlink()
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        listener.bind(str(path))
        try:
            os.chown(path, -1, directory.st_gid)
            path.chmod(0o660)
            listener.listen(1)
            peer, _ = listener.accept()
            _handle_peer(peer, backend, registration, authority, config=config)
        finally:
            path.unlink(missing_ok=True)


def serve_forever(
    path,
    backend,
    registration,
    authority,
    *,
    config=None,
    max_requests: int | None = None,
    stop_event=None,
) -> int:
    path = Path(path)
    directory = _check_socket_parent(path)
    if path.exists():
        path.unlink()
    handled = 0
    stop_requested = False

    def _on_signal(_signum, _frame):
        nonlocal stop_requested
        stop_requested = True

    previous_term = None
    try:
        previous_term = signal.signal(signal.SIGTERM, _on_signal)
    except ValueError:
        previous_term = None

    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        listener.bind(str(path))
        try:
            os.chown(path, -1, directory.st_gid)
            path.chmod(0o660)
            listener.listen(4)
            listener.settimeout(1.0)
            while not stop_requested:
                if stop_event is not None and stop_event.is_set():
                    break
                if max_requests is not None and handled >= max_requests:
                    break
                try:
                    peer, _ = listener.accept()
                except TimeoutError:
                    continue
                try:
                    _handle_peer(peer, backend, registration, authority, config=config)
                except OSError:
                    pass
                handled += 1
        except KeyboardInterrupt:
            pass
        finally:
            if previous_term is not None:
                signal.signal(signal.SIGTERM, previous_term)
            path.unlink(missing_ok=True)
    return handled


def _emergency_config(config: dict, state_directory: Path) -> tuple[dict, Path]:
    emergency_cfg = config.get("emergency")
    if not isinstance(emergency_cfg, dict) or emergency_cfg.get("enabled") is not True:
        raise RemoteError("emergency_disabled")
    raw_socket = emergency_cfg.get("socket_path")
    if raw_socket is not None:
        if not isinstance(raw_socket, str) or not raw_socket.strip():
            raise RemoteError("emergency_socket_permissions_invalid")
        socket_path = Path(raw_socket)
    else:
        socket_path = state_directory.parent / "control" / "admin.sock"
    return emergency_cfg, socket_path


def serve(config: dict, *, revoke: bool = False, once: bool = False) -> None:
    registration = TargetRegistration.model_validate(config["registration"])
    state = Path(config["state_directory"]).resolve(strict=True)
    emergency_cfg, socket_path = _emergency_config(config, state)
    endpoint = Path(config["docker_socket"]).resolve()
    with closing(Ledger(state, registration.installation_id, maintenance=True)) as ledger:
        emergency_ledger.install(ledger)
        authority = Authority(ledger, registration, emergency_cfg)
        if revoke:
            authority.revoke()
            return
        docker = Docker(state / "docker-public", endpoint)
        resources = Resources.from_config(docker, config["resources"])
        backend = Backend(ledger, docker, resources, None)
        if once:
            serve_once(socket_path, backend, registration, authority, config=config)
        else:
            serve_forever(socket_path, backend, registration, authority, config=config)


def main() -> None:
    parser = argparse.ArgumentParser(description="CloudHelm 本机应急维护服务与管理工具")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--issue", metavar="PROFILE")
    parser.add_argument("--administrator-public-key-file")
    parser.add_argument("--approval-file")
    parser.add_argument("--approval-digest")
    parser.add_argument("--approval-scope", choices=("single_boot", "cross_reboot"), default="single_boot")
    mode.add_argument("--serve", metavar="CONFIG")
    mode.add_argument("--serve-once", metavar="CONFIG")
    mode.add_argument("--revoke", metavar="CONFIG")
    mode.add_argument("--socket")
    parser.add_argument("--signing-key-file")
    parser.add_argument("--request")
    args = parser.parse_args()
    try:
        if args.issue:
            if not args.signing_key_file or not args.administrator_public_key_file or not args.approval_file:
                parser.error("请指定所有者签名文件、管理员公钥文件和授权输出文件")
            signed = issue_approval(
                EmergencyAccessProfile.model_validate_json(read_private(args.issue)),
                read_private(args.administrator_public_key_file),
                read_private(args.signing_key_file),
                approval_scope=args.approval_scope,
            )
            with os.fdopen(
                os.open(args.approval_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                "w",
                encoding="utf-8",
            ) as output:
                output.write(signed.model_dump_json())
            print(json.dumps({"approval_digest": delivery_digest(signed.approval)}))
        elif args.socket:
            if not args.signing_key_file or not args.request or not args.approval_digest:
                parser.error("请指定管理员签名文件、授权摘要和本机命令")
            reply = send_request(
                args.socket,
                args.signing_key_file,
                LocalRequest.model_validate_json(args.request),
                args.approval_digest,
            )
            result = json.loads(reply)
            if "error" in result:
                raise SystemExit(result["error"])
            print(reply)
        elif args.serve:
            serve(json.loads(read_private(args.serve)), revoke=False, once=False)
        else:
            serve(json.loads(read_private(args.serve_once or args.revoke)), revoke=bool(args.revoke), once=True)
    except RemoteError as error:
        raise SystemExit(str(error)) from None
    except (KeyError, ValueError, TypeError, OSError, subprocess.TimeoutExpired):
        raise SystemExit("emergency_configuration_or_state_unavailable") from None


if __name__ == "__main__":
    main()
