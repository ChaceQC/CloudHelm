"""P4-15 镜像留在目标机，只把便签密文传回 WSL。用原 Release 在同机新安装恢复。"""

from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from scripts.p4_encrypted_backup import new_identity
from scripts.p4_integrated import approve_observed, serve_https
from scripts.p4_node_hub import installation, wait_deployment, wait_observation
from scripts.p4_node_ssh import ssh, tunnel
from scripts.p4_offsite import Transfer


def capture(root, node, binding, versions, final, artifacts):
    root.mkdir(mode=0o700)
    tools = node.tools
    trial = Path(artifacts).relative_to("/var/lib").parts[0]
    code = subprocess.check_output(["git", "rev-parse", "HEAD"], encoding="utf-8").strip()
    remote = "/var/tmp/cloudhelm-p4-" + uuid4().hex
    latest = versions[-1]
    assert all(r.project_id == binding.project_id and r.node_runner_id == "p4-node-builder"
               and r.archive_store_id == latest.archive_store_id for r in versions)
    selected = sorted({item.storage_id for r in versions for item in r.artifacts})
    expected = dict(project_id=binding.project_id, release_id=latest.release_id, operation_id=final["operation_id"],
                    installation_id=binding.installation_id, database_revision=final["database_revision"])
    record = dict(remote=remote, code_ref=code, node_runner_id=latest.node_runner_id,
                  archive_store_id=latest.archive_store_id, deployment=expected,
                  storage_ids=selected, notes_digest=final["notes_digest"])
    (root / "expected.json").write_text(json.dumps(record), encoding="utf-8")
    print("本轮备份私有目录（本地、远端）", root, remote, flush=True)

    # 镜像身份由节点管理员单独保存，构建账号只收到公钥和本项目归档 ID。
    env = f"export PATH={tools}:$PATH PYTHONPATH={tools}/deps"
    images = json.loads(ssh(f"""set -e
        {env}
        umask 077
        systemctl stop {trial}-runner
        mkdir -m 700 {remote}
        age-keygen -o {remote}.identity 2>/dev/null
        age-keygen -y -o {remote}/recipient {remote}.identity
        chown 58537:58537 {remote} {remote}/recipient
        cd {tools}/{trial}
        setpriv --reuid=58537 --regid=58537 --clear-groups {tools}/runtime/bin/python3.12 -X utf8 -B \
            -m scripts.p4_node_seal save {artifacts} {remote} {code}
        chown root:root {remote}
    """, data=json.dumps(selected).encode("ascii")))
    (root / "images.info.json").write_text(json.dumps(images), encoding="utf-8")
    assert images["object_id"] == latest.node_runner_id
    print("目标机保存归档", len(selected), "密文字节", images["encrypted_bytes"],
          "清单", images["manifest_sha256"], images["captured_at"], flush=True)
    assert node.run("idle")["status"] == "idle"
    before_snapshot = monotonic()
    notes = capture_notes(root, node, remote, env)
    assert all(notes[key] == value for key, value in expected.items())
    ssh(f"rm -- {remote}/notes.age")
    failure = monotonic()
    print("已核对业务快照", notes["project_id"], notes["release_id"], notes["at"],
          "开始清理原安装", datetime.now(UTC), "停写前至故障（秒）", round(failure - before_snapshot, 3), flush=True)
    return remote, images["manifest_sha256"], notes, final["notes_digest"], failure


def capture_notes(root, node, remote, env):
    identity = root / "notes"
    new_identity(identity)
    recipient = subprocess.check_output(["age-keygen", "-y", identity])
    notes = json.loads(ssh(f"{env}; systemctl stop {node.unit} && cd {node.root} && "
                           f"{node.command} snapshot && mv notes.age {remote}/notes.age", data=recipient))
    (root / "notes.info.json").write_text(json.dumps(notes), encoding="utf-8")
    size, checksum, _ = ssh(f"stat -c %s {remote}/notes.age && sha256sum {remote}/notes.age").split()
    check = dict(size=int(size), sha256=checksum)
    (root / "notes.age.json").write_text(json.dumps(check), encoding="utf-8")
    Transfer(remote).transfer(root / "notes.age", download=True, expected=(int(size), checksum))
    return notes


def recover(root, saved, remote, delivery, actor, engine, tools):
    vault, digest, notes, expected, started = saved
    print("原安装和构建盘已清理，耗时（秒）", round(monotonic() - started, 3), flush=True)
    project = notes["project_id"]
    versions = [item.value for item in delivery.list_releases(actor, project).items]
    assert len(versions) == 3 and all(r.node_runner_id == "p4-node-builder" for r in versions)
    latest = next(item for item in versions if item.release_id == notes["release_id"])
    payload = subprocess.check_output(["age", "-d", "-i", root / "notes", root / "notes.age"],
                                      stderr=subprocess.DEVNULL)
    assert hashlib.sha256(payload).hexdigest() == notes["sha256"]

    def restore_images(node):
        archives = node.root + "/archives"
        records = [item.model_dump(mode="json") for release in versions for item in release.artifacts]
        checked = json.loads(ssh(f"cd {node.root} && PATH={tools}:$PATH PYTHONPATH={tools}/deps "
            f"{tools}/runtime/bin/python3.12 -X utf8 -B -m scripts.p4_node_seal restore {archives} {vault} {digest}",
            data=json.dumps(records).encode("utf-8")))
        print("目标机已核对三版归档", checked, "故障至核对（秒）", round(monotonic() - started, 3), flush=True)
        return archives

    with (serve_https(root / "tls", remote) as address,
          patch.dict(os.environ, CLOUDHELM_REMOTE_PORT=address[0].rsplit(":", 1)[1],
                     CLOUDHELM_REMOTE_CA_FILE=address[1]),
          installation(root / "replacement", address, actor, delivery, engine, latest,
                       tools=tools, restore=restore_images, replacement=True) as installed):
        node, binding, config, _ = installed
        assert binding.installation_id != notes["installation_id"]
        with tunnel(address[0], node.port):
            wait_observation(delivery, actor, binding)
            operation = approve_observed(delivery, actor, binding, config, latest.release_id)
            result = wait_deployment(delivery, actor, binding, operation)
            assert result.observed_state.database_revision == notes["database_revision"]
            print("新安装", binding.installation_id, "故障至新部署健康（秒）", round(monotonic() - started, 3), flush=True)
            header = dict(notes, installation_id=binding.installation_id, operation_id=operation, notes_digest=expected)
            restored = node.run("restore", data=json.dumps(header).encode("utf-8") + b"\n" + payload)
            assert restored["status"] == "restored" and restored["notes"] == 4
            assert [item.value for item in delivery.list_releases(actor, project).items] == versions
            print("原三条便签一致，新增第四条。故障至业务读写（秒）", round(monotonic() - started, 3), flush=True)
    ssh(f"rm -- {vault}/images.age {vault}/recipient {vault}.identity && rmdir -- {vault}")
