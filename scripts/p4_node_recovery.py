"""P4-15 在原节点销毁前保存两份密文，在 WSL 用原 Release 和新身份恢复便签。"""

from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from modules.artifacts.content_store import ArtifactStore
from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p1.build_records import build_artifact_record
from scripts.p4_backup_drill import _run
from scripts.p4_delivery_check import database_facts, request
from scripts.p4_encrypted_backup import new_identity, retrieve_backup
from scripts.p4_integrated import check_frontend, deploy, environment, serve_https
from scripts.p4_node_ssh import ssh
from scripts.p4_notes_data import restore_notes
from scripts.p4_offsite import Transfer


def capture(root, node, binding, release, final, artifacts):
    root.mkdir(mode=0o700)
    vault = root / "vault"
    vault.mkdir(mode=0o700)
    tools = os.environ["P4_NODE_TOOLS"]
    trial = Path(artifacts).relative_to("/var/lib").parts[0]
    code = subprocess.check_output(["git", "rev-parse", "HEAD"], encoding="utf-8").strip()
    remote = "/var/tmp/cloudhelm-p4-" + uuid4().hex
    client = Transfer(remote)
    expected = dict(project_id=binding.project_id, release_id=release.release_id, operation_id=final["operation_id"],
                    installation_id=binding.installation_id, database_revision=final["database_revision"])
    # 临时 Hub 退出后仍能用原部署信息核对副本。下载中断时，核对材料和身份文件都留在本地。
    record = dict(remote=remote, code_ref=code, node_runner_id=release.node_runner_id, deployment=expected,
                  notes_digest=final["notes_digest"])
    (root / "expected.json").write_text(json.dumps(record), encoding="utf-8")
    print("本轮备份私有目录（本地、远端）", root, remote, flush=True)
    ssh(f"systemctl stop {trial}-runner && mkdir -m 700 {remote} && chown 58537:58537 {remote}")

    def save(name, command):
        identity = root / name
        new_identity(identity)
        recipient = subprocess.check_output(["age-keygen", "-y", identity])
        started = monotonic()
        info = json.loads(ssh(f"export PATH={tools}:$PATH PYTHONPATH={tools}/deps; {command}", data=recipient))
        (root / f"{name}.info.json").write_text(json.dumps(info), encoding="utf-8")
        file = f"{remote}/{name}.age"
        size, checksum, _ = ssh(f"stat -c %s {file} && sha256sum {file}").split()
        size = int(size)
        (root / f"{name}.age.json").write_text(json.dumps(dict(size=size, sha256=checksum)), encoding="utf-8")
        client.transfer(vault / (name + ".age"), download=True, expected=(size, checksum))
        print(name, "备份加密并异机保存（秒）", round(monotonic() - started, 3), flush=True)
        return info

    images = save("images", f"cd {tools}/{trial} && setpriv --reuid=58537 --regid=58537 --clear-groups "
                  f"{tools}/runtime/bin/python3.12 -X utf8 -B -m scripts.p4_node_seal {artifacts} {remote} {code}")
    assert images["manifest_sha256"] and images["object_id"] == release.node_runner_id
    print("OCI 清单", images["manifest_sha256"], images["captured_at"], flush=True)
    ssh(f"chown root:root {remote}")
    assert node.run("idle")["status"] == "idle"
    before_snapshot = monotonic()
    ssh(f"systemctl stop {node.unit}")
    notes = save("notes", f"cd {node.root} && {node.command} snapshot && mv notes.age {remote}/notes.age")
    assert notes["sha256"] and all(notes[key] == value for key, value in expected.items())
    # 从开始销毁演练节点计时。用同一时钟测量整个导出窗口，避免把两台机器的时差计入恢复点。
    failure = monotonic()
    print("已核对业务快照", notes["project_id"], notes["release_id"], notes["at"],
          "即将清理原节点", datetime.now(UTC), "停写前至故障（秒）", round(failure - before_snapshot, 3), flush=True)
    ssh(f"rm -f -- {remote}/notes.age {remote}/images.age && rmdir -- {remote}")
    return images["manifest_sha256"], notes, final["notes_digest"], failure


def restore_files(root, digest, notes, releases):
    vault, retrieved, archives = root / "vault", root / "retrieved", root / "archives"
    manifest = retrieve_backup(vault / "images.age", retrieved, root / "images", digest)
    assert manifest["kind"] == "oci" and all(r.node_runner_id == manifest["object_id"] for r in releases)
    status = _run("restore", retrieved, "--digest", digest, "--to", archives)
    assert status["status"] == "isolated"
    checked = {}
    with ArtifactStore(archives) as store:
        for release in releases:
            for item in release.artifacts:
                if item.storage_id not in checked:
                    checked[item.storage_id] = store.query(item.storage_id)
                assert build_artifact_record(item.role, checked[item.storage_id]) == item, "release_artifact_mismatch"
    assert {p.name for p in archives.iterdir()} == checked.keys()
    with (root / "notes.json").open("xb") as output:
        subprocess.run(["age", "-d", "-i", root / "notes", vault / "notes.age"], check=True,
                       stdout=output, stderr=subprocess.DEVNULL)
    assert hashlib.sha256((root / "notes.json").read_bytes()).hexdigest() == notes["sha256"]
    print("已对照原发布记录核对", len(releases), "个版本，归档数", len(checked),
          "原始字节", sum(item.archive_bytes for item in checked.values()), flush=True)
    return archives


def recover(root, saved, remote, delivery, actor, engine):
    digest, notes, expected, started = saved
    print("原节点已退出演练，故障至清理完毕（秒）", round(monotonic() - started, 3), flush=True)
    project = notes["project_id"]
    versions = [item.value for item in delivery.list_releases(actor, project).items]
    assert len(versions) == 3
    latest = next(item for item in versions if item.release_id == notes["release_id"])
    archives = restore_files(root, digest, notes, versions)
    print("故障至副本核对（秒）", round(monotonic() - started, 3), flush=True)
    archives.chmod(0o500)
    try:
        with (serve_https(root / "tls", remote) as address,
              patch.dict(os.environ, CLOUDHELM_REMOTE_PORT=address[0].rsplit(":", 1)[1],
                         CLOUDHELM_REMOTE_CA_FILE=address[1], CLOUDHELM_NODE_ARTIFACT_ROOT=str(archives)),
              environment(root / "replacement", address, engine, delivery, actor, latest) as replacement):
            agent, binding, config = replacement
            assert binding.installation_id != notes["installation_id"]
            result = deploy(agent, delivery, actor, binding, config, latest.release_id)
            assert result.observed_state.database_revision == notes["database_revision"]
            print("新安装", binding.installation_id, "故障至新部署健康（秒）", round(monotonic() - started, 3), flush=True)
            docker = agent.backend.docker
            facts = database_facts(docker, binding.namespace)
            assert request("/api/notes") == []
            restore_notes(docker, binding.namespace, root)
            check_frontend("我的便签", "我的便签")
            before = request("/api/notes")
            assert len(before) == 3 and delivery_digest(before) == expected
            payload = {"title": "异机恢复", "body": uuid4().hex}
            added = request("/api/notes", payload, 201)
            assert added["id"] == 4 and payload.items() <= added.items()
            assert request("/api/notes") == [*before, added]
            assert database_facts(docker, binding.namespace) == facts
            assert [item.value for item in delivery.list_releases(actor, project).items] == versions
            print("原三条便签一致，新增便签编号", added["id"], "迁移和索引", *facts,
                  "故障至业务读写（秒）", round(monotonic() - started, 3), flush=True)
    finally:
        archives.chmod(0o700)
