"""P5 本机 HTTPS 演练接收端。仅监听回环地址，不代替值班人员确认。"""

import argparse
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ConfigDict, Field

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p1.resource_protocol import canonical_digest
from scripts.stack_runtime_io import ensure_remote_tls


DrillId = Annotated[Identifier, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")]


class Notification(Contract):
    model_config = ConfigDict(strict=True)

    schema_revision: Literal["p5-drill-notification-r1"]
    notification_id: DrillId
    project_id: DrillId
    environment_id: DrillId
    incident_id: DrillId
    recipient_id: DrillId
    severity: Literal["warning", "critical"]
    change: Literal["opened", "escalated", "resolved", "closed"]


class Delivery(Contract):
    notification_id: DrillId
    status: Literal["received"] = "received"
    received_at: datetime
    request_count: int


def _lookup(db: sqlite3.Connection, notification_id: str, digest: str | None = None) -> Delivery:
    row = db.execute(
        "SELECT request_digest, received_at, request_count FROM notifications WHERE notification_id = ?",
        (notification_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "未收到这条通知")
    stored_digest, received_at, count = row
    if digest is not None and stored_digest != digest:
        raise HTTPException(409, "通知 ID 已使用，内容与首次接收时不一致")
    return Delivery(notification_id=notification_id, received_at=received_at, request_count=count)


def create_app(directory: Path) -> FastAPI:
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.stat()
    if directory.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("请为接收端提供当前用户的私有临时目录")
    database = directory / "notifications.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS notifications (
            notification_id TEXT PRIMARY KEY, request_digest TEXT NOT NULL,
            received_at TEXT NOT NULL, request_count INTEGER NOT NULL DEFAULT 1
        )""")

    app = FastAPI(openapi_url=None, redirect_slashes=False)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "通知格式有误"}, status_code=422)

    @app.post("/notifications", status_code=201)
    def receive(notification: Notification, response: Response) -> Delivery:
        digest = canonical_digest(notification.model_dump(mode="json"))
        with closing(sqlite3.connect(database)) as db, db:
            # 同一通知只存一次，另记匹配的请求数，便于发现发送端重复投递。
            db.execute(
                """INSERT INTO notifications (notification_id, request_digest, received_at)
                   VALUES (?, ?, ?) ON CONFLICT (notification_id) DO UPDATE SET request_count = request_count + 1
                   WHERE request_digest = excluded.request_digest""",
                (notification.notification_id, digest, datetime.now(UTC).isoformat()),
            )
            delivery = _lookup(db, notification.notification_id, digest)
            if delivery.request_count > 1:
                response.status_code = 200
            return delivery

    @app.get("/notifications/{notification_id}")
    def lookup(notification_id: DrillId) -> Delivery:
        with closing(sqlite3.connect(database)) as db:
            return _lookup(db, notification_id)

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True, help="本轮私有目录，重启时沿用")
    parser.add_argument("--port", type=int, default=58093)
    args = parser.parse_args()
    receiver = create_app(args.directory)
    tls = ensure_remote_tls(SimpleNamespace(tls_dir=args.directory, remote_tls_san_hosts=(), instance_name="p5-drill"))
    uvicorn.run(receiver, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False,
                ssl_certfile=tls["server_cert"], ssl_keyfile=tls["server_key"])
