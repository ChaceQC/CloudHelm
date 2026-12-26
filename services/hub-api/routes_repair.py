"""核对线上版本来源（支持混合版本按受影响服务定位）并管理故障关联的多次修复任务。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from modules.operations.repair import (
    list_repairs,
    quick_start_repair,
    read_repair,
    read_repair_source,
    request_repair,
)
from packages.contracts.common.primitives import Identifier
from packages.contracts.operations.repair import (
    IncidentRepair,
    IncidentRepairList,
    QuickRepairRequest,
    RepairSource,
    RequestRepair,
)
from .auth import get_runtime
from .requests import strict_body
from .routes_resources import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(prefix="/api/projects/{project_id}/incidents/{incident_id}", tags=["operations"])


@router.get("/repair-source", response_model=RepairSource, name="operations.repair_source")
def repair_source(
    request: Request,
    project_id: Identifier,
    incident_id: Identifier,
    actor: ControlActor,
    services: Annotated[list[str] | None, Query()] = None,
):
    runtime = get_runtime(request)
    return read_repair_source(
        runtime.pools.control,
        runtime.agents.engineering_registration,
        actor,
        project_id,
        incident_id,
        target_services=tuple(services or ()),
    )


@router.get("/repair", response_model=IncidentRepair | None, name="operations.repair")
def repair(request: Request, project_id: Identifier, incident_id: Identifier, actor: ControlActor):
    return read_repair(get_runtime(request).pools.control, actor, project_id, incident_id)


@router.get("/repairs", response_model=IncidentRepairList, name="operations.list_repairs")
def repairs(request: Request, project_id: Identifier, incident_id: Identifier, actor: ControlActor):
    return list_repairs(get_runtime(request).pools.control, actor, project_id, incident_id)


@router.post("/repair", status_code=201, response_model=IncidentRepair, name="operations.request_repair")
def create(
    request: Request,
    project_id: Identifier,
    incident_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: RequestRepair = Depends(strict_body(RequestRepair)),
):
    runtime = get_runtime(request)
    return request_repair(
        runtime.pools.normal,
        runtime.agents.engineering_registration,
        actor,
        project_id,
        incident_id,
        body,
        idempotency_key,
    )


@router.post(
    "/repair/quick-start",
    status_code=201,
    response_model=IncidentRepair,
    name="operations.quick_start_repair",
)
def quick_start(
    request: Request,
    project_id: Identifier,
    incident_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: QuickRepairRequest = Depends(strict_body(QuickRepairRequest)),
):
    runtime = get_runtime(request)
    return quick_start_repair(
        runtime.pools.normal,
        runtime.agents.engineering_registration,
        actor,
        project_id,
        incident_id,
        body,
        idempotency_key,
        dbos_client=runtime.client,
    )
