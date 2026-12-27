"""控制面连接池上的项目同步事件轮询入口。"""

from database.uow import UnitOfWork
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.sync.dispatch import dispatch_pending, public_stream_id, read_batch, stream_head
from modules.sync.errors import SyncBoundaryError


class SyncApplication:
    def __init__(self, engine, epoch):
        self.engine, self.epoch = engine, epoch

    def poll(self, actor, project_id, stream_id, after, permission_revision):
        with UnitOfWork(self.engine) as uow:
            decision = authorize_current(
                uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read",
            )
            if decision.envelope.permission_revision != permission_revision:
                raise SyncBoundaryError("authorization_changed", status_code=409)
            head = stream_head(uow.connection, project_id, lock=True)
            if (stream_id != public_stream_id(head, self.epoch)
                    or not head["retained_from"] <= after <= head["last_cursor"]):
                raise SyncBoundaryError("snapshot_required", status_code=409)
            dispatch_pending(uow.connection, head)
            return read_batch(uow.connection, project_id, head, self.epoch, after)
