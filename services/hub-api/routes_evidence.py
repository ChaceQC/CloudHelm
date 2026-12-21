"""查看指定项目和服务的近期运行证据。"""

from typing import Annotated

from fastapi import APIRouter, Path, Request

from database.uow import UnitOfWork
from modules.delivery.deployment_application import delivery_context
from modules.operations.evidence import read_window
from packages.contracts.p0.decision_common import Identifier
from packages.contracts.p1.evidence import EvidenceWindow, Service
from .auth import get_runtime
from .routes_resources import ControlActor

router = APIRouter(prefix="/api/projects/{project_id}", tags=["operations"])


@router.get("/environments/{binding_id}/evidence/{service}/{minutes}/{end_epoch}",
            response_model=EvidenceWindow, name="operations.evidence")
def evidence(request: Request, project_id: Identifier, binding_id: Identifier, service: Service,
             minutes: Annotated[int, Path(ge=1, le=120)],
             end_epoch: Annotated[int, Path(ge=0, le=253402300799)], actor: ControlActor):
    with UnitOfWork(get_runtime(request).pools.control) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        return read_window(uow.connection, project_id, binding_id, service, minutes, end_epoch)
