"""原库停写后另存任务、完成报告和待本机确认的交还审批。可信摘要由管理员在备份之外保管。"""

from datetime import UTC, datetime
from hashlib import sha256
import os
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from database.readiness import DatabaseNotReady
from modules.collaboration.facts import read_completion_report
from modules.collaboration.recovery import CompletionRecord, completion_record
from modules.delivery.emergency_evidence import HandbackApproval, pending_approvals
from modules.workflow.recovery_compare import TaskInventory
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.engineering_contracts import UtcTimestamp


class FrozenInventory(Contract):
    format: Literal[1] = 1
    freeze_id: Identifier
    captured_at: UtcTimestamp
    manifest_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    inventory: TaskInventory
    completions: dict[Identifier, CompletionRecord]
    handback_approvals: dict[Identifier, HandbackApproval] = Field(default_factory=dict)


def export_inventory(connection, current, *, freeze_id, manifest_sha256, destination: Path):
    completions = {}
    for key, task in current.tasks.items():
        if task.state == "completed":
            report = read_completion_report(connection, task.model_dump())
            if report is None:
                raise DatabaseNotReady("recovery_completion_missing")
            completions[key] = completion_record(connection, report)
    try:
        frozen = FrozenInventory(freeze_id=freeze_id, captured_at=datetime.now(UTC),
                                 manifest_sha256=manifest_sha256, inventory=current, completions=completions,
                                 handback_approvals=pending_approvals(connection))
        data = frozen.model_dump_json().encode("utf-8")
        with open(destination, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as output:
            output.write(data)
    except (OSError, ValueError):
        raise DatabaseNotReady("recovery_inventory_export_failed") from None
    return {"status": "exported", "installation_id": current.installation_id, "freeze_id": freeze_id,
            "captured_at": frozen.captured_at.isoformat(), "manifest_sha256": manifest_sha256,
            "inventory_sha256": sha256(data).hexdigest(), "tasks": len(current.tasks),
            "completion_reports": len(completions), "handback_approvals": len(frozen.handback_approvals)}


def read_inventory(path, digest):
    try:
        data = Path(path).read_bytes()
        if sha256(data).hexdigest() != digest:
            raise DatabaseNotReady("recovery_inventory_digest_mismatch")
        frozen = FrozenInventory.model_validate_json(data)
    except (OSError, ValueError):
        raise DatabaseNotReady("recovery_inventory_invalid") from None
    completed = {key for key, task in frozen.inventory.tasks.items() if task.state == "completed"}
    if completed != frozen.completions.keys():
        raise DatabaseNotReady("recovery_completion_missing")
    return frozen
