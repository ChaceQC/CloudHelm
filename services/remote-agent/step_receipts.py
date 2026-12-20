"""在原检查结束时保存证据，供最终观测或结果入账中断后核对。"""

import json
import os
from datetime import UTC, datetime
from typing import Literal

from pydantic import Field

from modules.artifacts.content_files import new_file, regular_at
from modules.artifacts.errors import ArtifactContentError
from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p0.decision_common import Contract
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from .archive_receipts import operation_directory
from .ledger import RemoteError


SERVICE_FAILURE = {"status": "failed_known", "reason_code": "remote_service_update_failed"}
HEALTH_FAILURE = {"status": "failed_known", "reason_code": "remote_health_failed"}


class _HealthWindow(Contract):
    status: Literal["succeeded"]
    health_started_at: UtcTimestamp
    health_finished_at: UtcTimestamp
    health_samples: int = Field(strict=True, ge=2, le=1000)


def _receipt(deployment, step, grant_id, outcome):
    return {"operation_id": deployment.operation_id, "plan_digest": deployment.plan_digest,
        "step_id": step.step_id, "input_digest": step.input_digest, "grant_id": grant_id,
        "outcome": outcome, "evidence_digest": delivery_digest(outcome)}


def record_completed(directory, deployment, step, grant_id, outcome):
    receipt = _receipt(deployment, step, grant_id, outcome)
    with operation_directory(deployment.operation_id, directory) as descriptor:
        with new_file(descriptor, step.kind + "-completed.json") as stream:
            stream.write(json.dumps(receipt, separators=(",", ":")).encode("utf-8"))
        os.fsync(descriptor)


def query_completed(directory, deployment, step, grant_id):
    try:
        with operation_directory(deployment.operation_id, directory) as descriptor:
            with regular_at(descriptor, step.kind + "-completed.json", 4096, readonly=True) as stream:
                receipt = json.load(stream)
        outcome = receipt["outcome"]
        if receipt != _receipt(deployment, step, grant_id, outcome):
            return None
        if step.kind == "runtime_input_check":
            expected = {"status": "succeeded", "configuration_digest": delivery_digest(deployment.plan.configuration)}
            return outcome if outcome == expected else None
        if step.step_id == "service_update":
            return outcome if outcome in ({"status": "succeeded"}, SERVICE_FAILURE) else None
        if outcome == HEALTH_FAILURE:
            return outcome
        window = _HealthWindow.model_validate(outcome)
        duration = window.health_finished_at - window.health_started_at
        if (duration.total_seconds() >= deployment.plan.health_window_seconds
                and window.health_finished_at <= datetime.now(UTC)):
            return outcome
    except (OSError, ArtifactContentError, RemoteError, ValueError, KeyError, TypeError):
        # 缺失、残缺或与原许可不符的回执不能证明检查已完成。
        return None
