"""在临时 systemd 服务里检查候选容器、宿主防火墙和 HTTPS 代理。"""

import asyncio
from contextlib import ExitStack
from importlib import import_module
import io
import json
import os
from pathlib import Path
from secrets import token_hex
import socket
import ssl
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
import uvicorn

from modules.delivery.release_recipe import compile_release_runtime
from packages.contracts.projects.descriptor import ProjectDescriptor, ProjectPreviewConfig, ProjectPreviewEntry
from packages.contracts.sandboxes.preview_policy import PreviewProxyIdentity
from packages.contracts.sandboxes.previews import PreviewEntryEndpoint, PreviewUpstream
from tests.integration.previews.preview_modes_and_review import _make_preview_env

ROOT = Path(__file__).resolve().parents[3] / "examples"
runner = import_module("services.dev-runner.candidate_preview_docker")
context = import_module("services.dev-runner.resource_context")
network = import_module("services.dev-runner.resource_network")
journal = import_module("services.dev-runner.candidate_preview_journal")
headers_mod = import_module("services.hub-api.preview_headers")
proxy = import_module("services.hub-api.preview_proxy")
transport = import_module("services.hub-api.preview_transport")
_COOKIE_NAME = headers_mod.COOKIE_HTTPS.decode("ascii")


def image(stack, name, files):
    """只把示例用到的文件送进离线构建，使用本机已有的三个基础镜像。"""
    tag = "cloudhelm-preview-check-" + token_hex(6) + ":" + name
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for path, raw in files.items():
            if path == "Dockerfile":
                raw = raw.replace(b"FROM nodebase ", b"FROM node:22.23.2-bookworm-slim ")
                raw = raw.replace(b"FROM nginxbase ", b"FROM nginx:1.29-alpine ")
            info = tarfile.TarInfo(path)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    subprocess.run(["docker", "build", "--network=none", "--provenance=false", "-q", "-t", tag, "-"],
                   input=archive.getvalue(), check=True, stdout=subprocess.DEVNULL)
    stack.callback(subprocess.run, ["docker", "image", "rm", tag], check=True, stdout=subprocess.DEVNULL)
    identity = runner.engine("GET", "/images/" + tag + "/json")["Id"]
    return SimpleNamespace(role=name, manifest_digest=identity, config_digest=identity)


def inputs(stack, case):
    if case == "fastapi":
        descriptor = ProjectDescriptor(project_kind="fastapi", preview={
            "mode": "api_http", "entry_service": "catalog", "container_port": 8765,
            "health_path": "/health", "docs_path": "/docs",
        })
        compose = """name: catalog
services:
  catalog:
    build: ./catalog
    networks: [application]
networks:
  application:
    internal: true
"""
        artifacts = {"catalog": image(stack, "catalog", {
            "Dockerfile": b"""FROM cloudhelm-reference-backend:p0.2-r1
WORKDIR /catalog
COPY catalog.py .
ENTRYPOINT ["python", "-m", "uvicorn", "catalog:app", "--host", "0.0.0.0", "--port", "8765"]
CMD []
""",
            "catalog.py": b"""from fastapi import FastAPI
app = FastAPI(title="Catalog")
@app.get("/health")
def health():
    return {"status": "ok"}
""",
        })}
    else:
        example_name = "node-pair" if case == "node-pair-multi" else case
        base = ROOT / example_name
        source = base / "delivery" if example_name == "static-site" else base
        descriptor = ProjectDescriptor.model_validate_json((source / "cloudhelm.project.json").read_bytes())
        if case == "node-pair-multi":
            descriptor = descriptor.model_copy(update={
                "preview": ProjectPreviewConfig(
                    mode="web_http",
                    entry_service="web",
                    container_port=8080,
                    entries=(
                        ProjectPreviewEntry(
                            name="web", service="web", container_port=8080, mode="web_http", health_path="/",
                        ),
                        ProjectPreviewEntry(
                            name="api", service="api", container_port=3000, mode="api_http", health_path="/status",
                        ),
                    ),
                ),
            })
        compose = (source / "compose.yaml").read_text(encoding="utf-8")
        is_node_pair = example_name == "node-pair"
        artifacts = {}
        for role in ("web", "api") if is_node_pair else ("site",):
            paths = (("Dockerfile", "package.json", "package-lock.json", "health.mjs", "server.mjs", "version.txt")
                     if is_node_pair else ("package.json", "package-lock.json", "build.mjs", "src/index.html",
                                           "src/edition.js", "src/app.js"))
            files = {path: (base / role / path).read_bytes() for path in paths}
            if not is_node_pair:
                for path in ("Dockerfile", "nginx.conf"):
                    files[path] = (source / role / path).read_bytes()
            artifacts[role] = image(stack, role, files)
    runtime = compile_release_runtime(compose, tuple(artifacts.values()))
    return descriptor.preview, artifacts, runtime.services


async def visit(case, spec, ready, directory):
    primary_host = case + ".preview.invalid"
    identity = PreviewProxyIdentity(proxy_id="check", boot_id="one")
    declared_entries = spec.all_entries()
    entry_endpoints = []
    upstreams = []
    seen_upstreams = set()
    origin_hosts = {}
    for idx, item in enumerate(declared_entries):
        target = ready["entry_targets"][item.name]
        host = primary_host if idx == 0 else f"{item.name}--{case}.preview.invalid"
        origin_url = f"https://{host}"
        origin_hosts[item.name] = host
        entry_endpoints.append(PreviewEntryEndpoint(
            name=item.name,
            service=item.service,
            port=target["port"],
            mode=item.mode,
            entry_origin=origin_url,
            health_path=item.health_path,
            docs_path=item.docs_path,
        ))
        key = (item.service, target["port"])
        if key not in seen_upstreams:
            seen_upstreams.add(key)
            upstreams.append(PreviewUpstream(service=item.service, host=target["ipv4"], port=target["port"]))

    primary = entry_endpoints[0]
    env = _make_preview_env(
        "env-" + case, primary_host, mode=primary.mode, entry=primary.service, port=primary.port,
        health_path=primary.health_path, docs_path=primary.docs_path, proxy_id=identity,
    )
    env = env.model_copy(update={"upstreams": tuple(upstreams), "entries": tuple(entry_endpoints)})
    valid_origins = {endpoint.entry_origin for endpoint in entry_endpoints}
    # 测试会话只在这个回环监听器内有效，转发、连接状态和 TLS 使用实际实现。
    access = SimpleNamespace(
        proxy_identity=identity,
        pending_revocations=lambda _: (),
        environment_for_origin=lambda origin: env if origin in valid_origins else None,
        authenticate=lambda cookie, eid: SimpleNamespace(
            environment=env,
            authorization=SimpleNamespace(binding=SimpleNamespace(authorization_id="preview-check")),
        ),
    )
    app = FastAPI()
    app.state.runtime = SimpleNamespace(previews=access, preview_environments=SimpleNamespace(installation=None))
    app.add_middleware(proxy.PreviewProxy)
    cert, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", key, "-out", cert], check=True, stderr=subprocess.DEVNULL)
    server = transport.PreviewServer(uvicorn.Config(app, log_level="error", access_log=False,
        ssl_certfile=str(cert), ssl_keyfile=str(key), proxy_headers=False))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started and not serving.done():
                    await asyncio.sleep(0.02)
            async with httpx.AsyncClient(base_url=f"https://127.0.0.1:{port}", trust_env=False,
                    verify=ssl.create_default_context(cafile=str(cert)), headers={"Host": primary_host}) as client:
                assert (await client.get("/")).status_code == 403
                client.cookies.set(_COOKIE_NAME, "check")
                home = await client.get("/")
                if case == "fastapi":
                    assert home.status_code == 302 and home.headers["location"] == "/docs"
                    assert "Swagger UI" in (await client.get("/docs")).text
                    assert (await client.get("/openapi.json")).json()["info"]["title"] == "Catalog"
                    assert (await client.get("/health")).json() == {"status": "ok"}
                elif case in {"node-pair", "node-pair-multi"}:
                    expected_ver = (ROOT / "node-pair" / "web/version.txt").read_text().strip()
                    assert home.status_code == 200 and home.text == expected_ver
                    assert (await client.get("/api/status")).json() == {"status": "ok"}
                    if case == "node-pair-multi":
                        api_host = origin_hosts["api"]
                        api_status = await client.get("/status", headers={"Host": api_host})
                        assert api_status.status_code == 200 and api_status.json() == {"status": "ok"}
                        api_debug = await client.get("/", headers={"Host": api_host})
                        assert api_debug.status_code == 200 and "/status" in api_debug.text
                else:
                    assert home.status_code == 200 and "观星手册" in home.text
                    assert (await client.get("/app.js")).status_code == 200
        finally:
            server.should_exit = True
            await serving


def check(case, cgroup):
    with ExitStack() as stack:
        directory = Path(stack.enter_context(TemporaryDirectory(prefix="cloudhelm-preview-")))
        os.environ["CLOUDHELM_STATE_ROOT"] = str(directory)
        spec, artifacts, services = inputs(stack, case)
        operation = "candidate-preview-" + token_hex(16)
        binding = "resource-" + token_hex(20)
        unit = "cloudhelmcheck" + token_hex(8) + ".slice"
        request = SimpleNamespace(hard_limits=SimpleNamespace(preview_slots=1))
        boundary = SimpleNamespace(socket=lambda _: "/var/run/docker.sock", binding=lambda _: binding)
        group = SimpleNamespace(binding=binding, unit=unit, path=Path("/sys/fs/cgroup") / unit,
            socket=boundary.socket(request), request=SimpleNamespace(resources=request), observe=lambda: None,
            authorize_network=lambda nid: network.authorize(boundary, request, nid, preview_proxy_cgroup=cgroup))
        stack.enter_context(context.BoundGroup.context(group))
        stack.callback(network.release, binding)
        digest = "sha256:" + token_hex(32)
        journal.write(directory / "execution.json", {"binding_digest": digest, "attempted_roles": [], "stop_facts": {}})
        entries = spec.all_entries()
        runtime = runner.CandidatePreviewDocker(
            operation, digest, group, directory, artifacts,
            services=services,
            output_roles=tuple(artifacts),
            preview_entries=entries,
            migration_config=None,
            network_mode="preview",
        )
        stack.callback(runtime.stop)
        runtime.prepare(group.observe)
        ready = runtime.wait_ready(group.observe)
        assert ready["host_ports_published"] is False
        assert set(ready["entry_targets"]) == {entry.name for entry in entries}
        if case == "node-pair":
            with socket.socket() as client:
                client.settimeout(0.5)
                assert client.connect_ex((ready["containers"]["api"]["ipv4"], 3000)) != 0
        asyncio.run(visit(case, spec, ready, directory))
    print(case, [(e.name, e.service, e.container_port) for e in entries], "ok", flush=True)


if __name__ == "__main__":
    cgroup = Path("/proc/self/cgroup").read_text(encoding="utf-8").strip().removeprefix("0::/")
    if not cgroup.startswith("system.slice/cloudhelm-preview-check-") or os.geteuid() != 0:
        raise SystemExit("请按预览手册用临时 systemd 服务执行。")
    for case in ("static-site", "node-pair", "node-pair-multi", "fastapi"):
        check(case, cgroup)
