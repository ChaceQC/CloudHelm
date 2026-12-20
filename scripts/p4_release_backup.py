"""停掉构建服务后，在最后一个任务完成前保存 Git、OCI 归档和整个 Hub。"""

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import psycopg
from pydantic import SecretStr

from database.maintenance import initialize_database
from database.settings import DatabaseSettings
from scripts import p4_backup, p4_recovery
from scripts.p4_completed_task import complete_task
from scripts.p4_encrypted_backup import new_identity, retrieve_backup, seal_backup
from scripts.p4_offsite import offsite
from scripts.p4_restore_compare_check import cli
from scripts.p4_sessions_fixture import services


@dataclass
class ReleaseDatabase:
    runtime_dir: Path
    database: str

    def settings(self, role):
        url = f"postgresql+psycopg://cloudhelm_{role}@/{self.database}?host={self.runtime_dir / self.database}"
        return DatabaseSettings(role, SecretStr(url))

    def initialize(self):
        with psycopg.connect(dbname="postgres", autocommit=True) as admin:
            admin.execute("CREATE DATABASE hub OWNER cloudhelm_migrator")
        self.baseline = initialize_database(self.settings("migrator"))
        self.project_name = self.baseline.installation_id


def capture(db, manifests, session_id):
    root = db.runtime_dir
    os.environ["PGUSER"] = "cloudhelm_migrator"
    code = subprocess.check_output(["git", "rev-parse", "HEAD"], encoding="utf-8").strip()
    backup = cli(p4_backup, "hub", root / "backup", "--database", db.database, "--git", root / "git",
                 "--artifacts", root / "artifacts", "--freeze-id", "before-completion", "--code-ref", code,
                 "--escrow-id", "local-drill")
    with services(db, session_id) as hub:
        report = complete_task(SimpleNamespace(actor=hub.actor, task_id=manifests[-1].task_id,
                                               app=hub.tasks, pools=hub.api))
        assert report.basis.integrated_source_ref.revision == manifests[-1].source_commit
    os.environ["CLOUDHELM_MIGRATOR_DATABASE_URL"] = "postgresql+psycopg://cloudhelm_migrator@/hub"
    record = cli(p4_recovery, "export-inventory", "--to", root / "stopped.json", "--freeze-id", "final-stop",
                 "--manifest-sha256", backup["manifest_sha256"])
    assert record["completion_reports"] == 3
    print("已停写", code, "备份清单", backup["manifest_sha256"], "停写记录", record["inventory_sha256"],
          "完成报告", report.report_id, flush=True)
    return backup, record, manifests


def upload(root, stack, backup, *, transfer_dir=None):
    """提前异机保存备份和停写记录。销毁源库后再取回，摘要不随密文传送。"""
    private = transfer_dir or root
    vault = private / "vault"
    vault.mkdir(mode=0o700)
    key = private / "identity"
    new_identity(key)
    seal_backup(root / "backup", vault / "hub.age", key)
    inventory = root / "stopped.json"
    subprocess.run(["age", "-e", "-i", key, "-o", vault / "stopped.age", inventory], check=True)
    fetch = stack.enter_context(offsite(vault))
    shutil.rmtree(root / "backup")
    inventory.unlink()
    shutil.rmtree(root / "git")
    if (root / "artifacts").is_dir():
        shutil.rmtree(root / "artifacts")

    def retrieve():
        fetch()
        subprocess.run(["age", "-d", "-i", key, "-o", inventory, vault / "stopped.age"], check=True)
        retrieve_backup(vault / "hub.age", root / "backup", key, backup["manifest_sha256"])

    return retrieve
