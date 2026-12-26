"""在新目录重建 PRE-02 的两个 Git 仓库和隔离环境输入。"""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]


def export(repo: Path, example: str, *paths: str) -> None:
    # 只复制 Git 已追踪的示例文件，既随当前工作树更新，又避免带入本机依赖、私有配置或构建产物。
    base = f"examples/{example}"
    specs = [f"{base}/{item}" for item in paths] if paths else [base]
    listed = subprocess.check_output(
        ["git", "ls-files", "-z", "--", *specs], cwd=REPO_ROOT,
    )
    prefix = base + "/"
    for raw in listed.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8")
        if not rel.startswith(prefix):
            continue
        source = REPO_ROOT / rel
        if not source.is_file():
            continue
        target = repo / rel.removeprefix(prefix)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def git(repo: Path, *args: str, minute: int = 0) -> str:
    env = os.environ.copy()
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = "CloudHelm PRE-02"
        env[f"GIT_{role}_EMAIL"] = "pre-02@example.invalid"
        env[f"GIT_{role}_DATE"] = f"2026-12-25T00:0{minute}:00Z"
    return subprocess.check_output(
        ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgSign=false", *args],
        cwd=repo, env=env, encoding="utf-8",
    ).strip()


def start(repo: Path) -> None:
    git(repo, "init", "--quiet", "--initial-branch=main", "--object-format=sha1")
    git(repo, "add", ".")
    git(repo, "commit", "--quiet", "-m", f"初始化 {repo.name}")
    git(repo, "branch", "delivery")
    print(repo.name, "main delivery", git(repo, "rev-parse", "HEAD"))


def prepare_notes(repo: Path) -> None:
    export(repo, "standalone-project", "backend", "frontend")
    export(repo, "renamed-notes", "compose.yaml", "cloudhelm.project.json")
    nginx = repo / "frontend/nginx.conf"
    nginx.write_text(nginx.read_text(encoding="utf-8").replace("backend:8000", "api:8000"), encoding="utf-8")

    descriptor = repo / "cloudhelm.project.json"
    project = json.loads(descriptor.read_text(encoding="utf-8"))
    project["services"]["seed"] = {"build": {"context": "backend"}, "depends_on": ["store"]}
    project["services"]["api"]["depends_on"].append("seed")
    project["mutable_path_globs"].append("compose.yaml")
    descriptor.write_text(json.dumps(project, indent=2) + "\n", encoding="utf-8")

    compose = repo / "compose.yaml"
    spec = yaml.safe_load(compose.read_text(encoding="utf-8"))
    services, slots = spec["services"], spec["x-cloudhelm"]
    services["seed"] = {
        "build": "./backend", "command": ["python", "-m", "app.seed"],
        "depends_on": {"store": {"condition": "service_healthy"}},
        "environment": {"DATABASE_URL": "${DATABASE_URL}"}, "networks": ["application"],
    }
    services["api"]["depends_on"]["seed"] = {"condition": "service_completed_successfully"}
    slots["secret_refs"]["DATABASE_URL"]["services"].append("seed")
    seed = (HERE / "seed.py").read_text(encoding="utf-8")
    (repo / "backend/app/seed.py").write_text(seed, encoding="utf-8")
    compose.write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    start(repo)

    git(repo, "switch", "--quiet", "--detach")
    api = services["api"]["environment"]
    api.update(SIGN_API_URL="${SIGN_API_URL}", API_TOKEN="${API_TOKEN}")
    slots["parameters"]["SIGN_API_URL"] = {"services": ["api"], "kind": "url"}
    slots["secret_refs"]["API_TOKEN"] = {"services": ["api"], "kind": "env"}
    main = repo / "backend/app/main.py"
    with main.open("a", encoding="utf-8") as code:
        code.write((HERE / "signing.py.inc").read_text(encoding="utf-8"))
    for minute, tag, name in ((1, "candidate", "draft.p12"), (2, "signed", "client.p12")):
        api["SIGN_CERT_FILE"] = f"/run/secrets/{name}"
        slots["secret_refs"]["client_cert"] = {
            "services": ["api"], "kind": "file", "target": api["SIGN_CERT_FILE"], "mode": "0400",
        }
        compose.write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
        git(repo, "commit", "--quiet", "-am", f"签章配置 {tag}", minute=minute)
        git(repo, "tag", "--no-sign", tag)
        print(repo.name, tag, git(repo, "rev-parse", "HEAD"))
    git(repo, "switch", "--quiet", "main")


def prepare(root: Path) -> None:
    root.mkdir(parents=True)
    site = root / "static-site"
    export(site, "static-site", "site")
    export(site, "static-site/delivery")
    start(site)
    prepare_notes(root / "notes")

    for name, workers in (("blue", "1"), ("green", "2")):
        environment = root / "environments" / name
        environment.mkdir(parents=True)
        refs = {key: f"secret://{name}/{key}@v1" for key in ("DATABASE_URL", "POSTGRES_PASSWORD", "API_TOKEN")}
        config = {
            "config_revision_id": f"{name}-1",
            "parameters": {"NGINX_WORKER_PROCESSES": workers, "SIGN_API_URL": f"https://sign.{name}.invalid"},
            "secret_refs": refs,
        }
        if name == "green":
            (environment / "missing-cert.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
            config["config_revision_id"] = "green-2"
        refs["client_cert"] = f"secret://{name}/client_cert@v1"
        (environment / "ready.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="尚不存在的输出目录")
    prepare(parser.parse_args().destination)
