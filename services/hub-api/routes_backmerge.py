"""按项目读取故障关联的全部修复任务、上线发布与回合并进度。"""

from fastapi import APIRouter, Request

from modules.operations.backmerge_queries import repair_progress
from packages.contracts.common.primitives import Identifier
from packages.contracts.operations.repair import IncidentRepairProgress
from .auth import get_runtime
from .routes_resources import ControlActor

router = APIRouter(prefix="/api/projects/{project_id}", tags=["operations"])


@router.get(
    "/incidents/{incident_id}/repair-progress",
    response_model=IncidentRepairProgress,
    name="operations.repair_progress",
)
def progress(request: Request, project_id: Identifier, incident_id: Identifier, actor: ControlActor):
    return repair_progress(get_runtime(request).pools.control, actor, project_id, incident_id)
