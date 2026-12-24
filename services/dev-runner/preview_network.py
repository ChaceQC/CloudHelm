"""受控预览环境的逐实例网络地址分配与宿主机 iptables 最小放行规则。"""

import json
import re
import shlex
from ipaddress import IPv4Network, ip_address
from pathlib import Path

from .artifact_environment_docker import command, engine


PROXY_CGROUP_PATTERN = r"^system[.]slice/[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}[.]service$"
IPV6_DISABLED = {"net.ipv6.conf.all.disable_ipv6": "1", "net.ipv6.conf.default.disable_ipv6": "1"}
TOPOLOGY_LABEL = "cloudhelm.preview-topology"
MAX_ROLES = 20
MAX_ENTRY_TARGETS = 8
MAX_INTERNAL_EDGES = 128
_SERVICE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


def enabled(group):
    return group is not None and group.request.resources.hard_limits.preview_slots == 1


def _validate_roles(roles) -> tuple[str, ...]:
    if isinstance(roles, (str, bytes)) or not roles:
        raise ValueError("preview_network_roles_invalid")
    ordered = tuple(roles)
    if not 1 <= len(ordered) <= MAX_ROLES:
        raise ValueError("preview_network_roles_invalid")
    seen: set[str] = set()
    for role in ordered:
        if not isinstance(role, str) or not _SERVICE_PATTERN.fullmatch(role) or role in seen:
            raise ValueError("preview_network_roles_invalid")
        seen.add(role)
    return ordered


def _validate_port(port) -> int:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("preview_network_port_invalid")
    return port


def _validate_edge_port(port) -> int:
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("preview_network_port_invalid")
    return port


def _validate_entry_targets(entry_targets, role_set: set[str]) -> tuple[tuple[str, int], ...]:
    if isinstance(entry_targets, (str, bytes)) or not isinstance(entry_targets, (tuple, list)):
        raise ValueError("preview_network_entry_targets_invalid")
    if not 1 <= len(entry_targets) <= MAX_ENTRY_TARGETS:
        raise ValueError("preview_network_entry_targets_invalid")
    normalized: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for item in entry_targets:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise ValueError("preview_network_entry_targets_invalid")
        service, port = item[0], _validate_port(item[1])
        if not isinstance(service, str) or not _SERVICE_PATTERN.fullmatch(service) or service not in role_set:
            raise ValueError("preview_network_entry_targets_invalid")
        pair = (service, port)
        if pair not in seen:
            seen.add(pair)
            normalized.append(pair)
    return tuple(normalized)


def _validate_topology(roles, entry_targets, internal_edges=()):
    ordered = _validate_roles(roles)
    role_set = set(ordered)
    normalized_entries = _validate_entry_targets(entry_targets, role_set)
    edges_input = tuple(internal_edges)
    if len(edges_input) > MAX_INTERNAL_EDGES:
        raise ValueError("preview_network_edges_invalid")
    normalized_edges: list[tuple[str, str, int]] = []
    seen_edges: set[tuple[str, str, int]] = set()
    for edge in edges_input:
        if not isinstance(edge, (tuple, list)) or len(edge) != 3:
            raise ValueError("preview_network_edges_invalid")
        source, target, port = edge[0], edge[1], _validate_edge_port(edge[2])
        if source not in role_set or target not in role_set or source == target:
            raise ValueError("preview_network_edges_invalid")
        item = (source, target, port)
        if item not in seen_edges:
            seen_edges.add(item)
            normalized_edges.append(item)
    return ordered, normalized_entries, tuple(normalized_edges)


def encode_topology(roles, entry_targets, internal_edges=()) -> str:
    ordered, entries, edges = _validate_topology(roles, entry_targets, internal_edges)
    payload = json.dumps(
        {
            "roles": list(ordered),
            "entry_targets": [[service, port] for service, port in entries],
            "internal_edges": [[src, dst, port] for src, dst, port in edges],
        },
        separators=(",", ":"),
    )
    if len(payload) > 4096:
        raise ValueError("preview_network_topology_too_large")
    return payload


def decode_topology(network):
    labels = network.get("Labels") or {}
    raw = labels.get(TOPOLOGY_LABEL)
    if raw is None:
        raise ValueError("preview_network_topology_required")
    if not isinstance(raw, str) or len(raw) > 4096:
        raise ValueError("preview_network_topology_invalid")
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise ValueError("preview_network_topology_invalid") from None
    if not isinstance(parsed, dict) or set(parsed) != {"roles", "entry_targets", "internal_edges"}:
        raise ValueError("preview_network_topology_invalid")
    return _validate_topology(parsed["roles"], parsed["entry_targets"], parsed["internal_edges"])


def addresses(network, roles):
    ordered = _validate_roles(roles)
    configurations = network.get("IPAM", {}).get("Config", [])
    if (network.get("Driver") != "bridge" or network.get("Internal") is not True
            or network.get("EnableIPv6") is not False or len(configurations) != 1):
        raise ValueError("preview_network_ipv4_only_required")
    subnet = IPv4Network(configurations[0]["Subnet"])
    # 子网扣除网络号 subnet[0]、网关 subnet[1] 和广播地址 subnet[-1]，剩余可用地址需容纳全部服务。
    if (not subnet.is_private or subnet.num_addresses < len(ordered) + 3
            or ip_address(configurations[0]["Gateway"]) != subnet[1]):
        raise ValueError("preview_network_address_pool_unsupported")
    return {role: str(subnet[index + 2]) for index, role in enumerate(ordered)}


def endpoint(network_id, role, roles):
    return {"Aliases": [role], "IPAMConfig": {"IPv4Address": addresses(
        engine("GET", "/networks/" + network_id), roles)[role]}}


def _proxy_cgroup(value):
    if value is None or not re.fullmatch(PROXY_CGROUP_PATTERN, value):
        raise ValueError("preview_network_proxy_cgroup_unconfigured")
    path = Path("/sys/fs/cgroup")
    for part in value.split("/"):
        path /= part
        state = path.lstat()
        processes = (path / "cgroup.procs").stat(follow_symlinks=False)
        if (not path.is_dir() or path.is_symlink() or state.st_uid != 0 or state.st_mode & 0o022
                or processes.st_uid != 0 or processes.st_mode & 0o022):
            raise ValueError("preview_network_proxy_cgroup_not_controlled")
    return path.stat().st_ino


def _iptables(*arguments, required=True):
    return command(["/usr/sbin/iptables", "-w", "2", *arguments], required=required)


def _chain(name, rules, comment):
    existing = _iptables("-S", name, required=False)
    if existing.returncode == 1:
        _iptables("-N", name)
        for rule in rules:
            _iptables("-A", name, *rule[:-2], "-m", "comment", "--comment", comment, *rule[-2:])
    elif existing.returncode:
        raise ValueError("preview_network_firewall_unavailable")
    values = [shlex.split(line) for line in _iptables("-S", name).stdout.decode("utf-8").splitlines()
              if line.startswith("-A ")]
    if len(values) != len(rules):
        raise ValueError("preview_network_owned_chain_changed")
    for rule in rules:
        result = _iptables("-C", name, *rule[:-2], "-m", "comment", "--comment", comment,
                           *rule[-2:], required=False)
        if result.returncode:
            raise ValueError("preview_network_owned_chain_changed")


def build_rules(targets, interface, proxy_cgroup, *, entry_targets, internal_edges=()):
    output = []
    inbound = []
    for entry_service, entry_port in entry_targets:
        port_text = str(entry_port)
        output.append([
            "-p", "tcp", "-d", targets[entry_service], "--dport", port_text,
            "-m", "cgroup", "--path", proxy_cgroup, "-j", "ACCEPT",
        ])
        inbound.append([
            "-p", "tcp", "-s", targets[entry_service], "--sport", port_text,
            "-m", "conntrack", "--ctstate", "ESTABLISHED", "-j", "ACCEPT",
        ])
    forward = []
    for source, target, port in internal_edges:
        pair = ["-i", interface, "-o", interface, "-p", "tcp"]
        if port == 0:
            forward.append(pair + ["-s", targets[source], "-d", targets[target], "-j", "ACCEPT"])
            forward.append(pair + [
                "-s", targets[target], "-d", targets[source],
                "-m", "conntrack", "--ctstate", "ESTABLISHED", "-j", "ACCEPT",
            ])
        else:
            edge_port = str(port)
            forward.append(pair + ["-s", targets[source], "-d", targets[target], "--dport", edge_port, "-j", "ACCEPT"])
            forward.append(pair + [
                "-s", targets[target], "-d", targets[source], "--sport", edge_port,
                "-m", "conntrack", "--ctstate", "ESTABLISHED", "-j", "ACCEPT",
            ])
    return {
        "OUTPUT": output + [["-j", "DROP"]],
        "INPUT": inbound + [["-j", "DROP"]],
        "FORWARD": forward + [["-j", "DROP"]],
    }


def authorize(network, binding, proxy_cgroup, *, roles, entry_targets, internal_edges=()):
    """在任意容器启动前安装本实例防火墙规则，只放行声明的代理入口和服务间通信边。"""
    identity = network["Id"]
    interface = "br-" + identity[:12]
    if ((network.get("Options") or {}).get("com.docker.network.bridge.name", interface) != interface
            or (network.get("Labels") or {}).get("cloudhelm.resource-binding") != binding):
        raise ValueError("preview_network_binding_mismatch")
    ordered, normalized_entries, normalized_edges = _validate_topology(roles, entry_targets, internal_edges)
    targets = addresses(network, ordered)
    inode = _proxy_cgroup(proxy_cgroup)
    index = (Path("/sys/class/net") / interface / "ifindex").read_text(encoding="utf-8").strip()
    if Path("/proc/sys/net/bridge/bridge-nf-call-iptables").read_text(encoding="utf-8").strip() != "1":
        raise ValueError("preview_network_bridge_filtering_required")
    command(["/usr/sbin/sysctl", "-w", f"net.ipv6.conf.{interface}.disable_ipv6=1"])
    comment = f"cloudhelm-preview:{binding}:{identity}:{index}:{inode}"
    names = {chain: "CHP" + chain[0] + identity[:20] for chain in ("OUTPUT", "INPUT", "FORWARD")}
    chains = build_rules(
        targets, interface, proxy_cgroup,
        entry_targets=normalized_entries, internal_edges=normalized_edges,
    )
    for chain in ("OUTPUT", "INPUT", "FORWARD"):
        _chain(names[chain], chains[chain], comment)
        for direction in (("-i", "-o") if chain == "FORWARD" else ("-o",) if chain == "OUTPUT" else ("-i",)):
            rule = [direction, interface, "-m", "comment", "--comment", comment, "-j", names[chain]]
            present = _iptables("-C", chain, *rule, required=False)
            if present.returncode == 1:
                _iptables("-I", chain, "1", *rule)
            elif present.returncode:
                raise ValueError("preview_network_firewall_unavailable")


def release(binding):
    """在绑定资源组停止后清理本实例防火墙链与网桥。"""
    owned = {}
    for chain in ("OUTPUT", "INPUT", "FORWARD"):
        for line in _iptables("-S", chain).stdout.decode("utf-8").splitlines():
            values = shlex.split(line)
            if "--comment" not in values:
                continue
            comment = values[values.index("--comment") + 1]
            match = re.fullmatch(r"cloudhelm-preview:(resource-[0-9a-f]{40}):([0-9a-f]{64}):([0-9]+):([0-9]+)", comment)
            if match is None or match[1] != binding:
                continue
            interface, target = "br-" + match[2][:12], "CHP" + chain[0] + match[2][:20]
            direction = values[2]
            if direction not in ({"-i", "-o"} if chain == "FORWARD" else {"-o"} if chain == "OUTPUT" else {"-i"}) or values != [
                    "-A", chain, direction, interface, "-m", "comment", "--comment", comment, "-j", target]:
                raise ValueError("preview_network_owned_jump_changed")
            owned.setdefault((interface, match[3]), []).append((chain, values[2:], target, comment))
    for (interface, index), rules in owned.items():
        path = Path("/sys/class/net") / interface
        if path.exists():
            if (path / "ifindex").read_text(encoding="utf-8").strip() != index or not (path / "bridge").is_dir():
                raise ValueError("preview_network_interface_identity_changed")
            command(["/usr/sbin/ip", "link", "delete", "dev", interface])
        targets = {}
        for chain, rule, target, comment in rules:
            targets[target] = comment
            _iptables("-D", chain, *rule)
        for target, comment in targets.items():
            lines = [shlex.split(line) for line in _iptables("-S", target).stdout.decode("utf-8").splitlines()
                     if line.startswith("-A ")]
            if any("--comment" not in values or values[values.index("--comment") + 1] != comment for values in lines):
                raise ValueError("preview_network_owned_chain_changed")
            _iptables("-F", target)
            _iptables("-X", target)
