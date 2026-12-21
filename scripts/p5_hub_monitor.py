"""从独立进程探测 Hub API，直接向本机 HTTPS 演练接收端报告停机和恢复。"""

import argparse
import asyncio
from datetime import UTC, datetime
import json
from pathlib import Path
import time
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field

from modules.operations.webhook import deliver, lookup, webhook_configured


class MonitorState(BaseModel):
    active_id: str | None = None
    pending: list[tuple[str, Literal["opened", "resolved"]]] = Field(default_factory=list)

    def save(self, path: Path) -> None:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(self.model_dump_json(), encoding="utf-8")
        temporary.replace(path)


async def api_alive(port: int) -> bool:
    url = f"http://127.0.0.1:{port}/health/live"
    try:
        async with (
            asyncio.timeout(3),
            httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=None) as client,
            client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response,
        ):
            if response.status_code != 200:
                return False
            body = bytearray()
            async for block in response.aiter_raw():
                if len(body) + len(block) > 1024:
                    return False
                body.extend(block)
            return json.loads(body) == {"status": "alive"}
    except (OSError, httpx.HTTPError, ValueError):
        return False


def check_once(api_port: int, state: MonitorState, path: Path) -> None:
    alive = asyncio.run(api_alive(api_port))
    now = datetime.now(UTC).isoformat()
    if not alive and state.active_id is None:
        state.active_id = f"hub-api-{uuid4().hex}"
        state.pending.append((state.active_id, "opened"))
        state.save(path)
        print(now, "Hub API 存活检查失败", state.active_id, flush=True)
    elif alive and state.active_id is not None:
        print(now, "Hub API 恢复响应", state.active_id, flush=True)
        state.pending.append((state.active_id, "resolved"))
        state.active_id = None
        state.save(path)

    # 先保存编号再联系接收端。上次中断或响应丢失时，只有查明没收到才能重发。
    if state.pending:
        incident_id, change = state.pending[0]
        notification_id = f"{incident_id}-{change}"
        received = lookup(notification_id)
        if received == "missing":
            received = deliver(notification_id, project_id="cloudhelm-platform", environment_id="hub-api",
                               incident_id=incident_id, recipient_id="platform-oncall", severity="critical",
                               change=change)
        if received == "unknown":
            print(now, "通知待核对", notification_id, flush=True)
            return
        state.pending.pop(0)
        state.save(path)
        print(received.isoformat(), "接收端已收到", notification_id, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-port", type=int, default=19080, help="本机 Hub 或到 Hub 的回环转发端口")
    parser.add_argument("--interval", type=int, default=10, help="每轮检查后等待的秒数")
    parser.add_argument("--directory", type=Path, required=True, help="本监测进程专用的状态目录，重启时沿用")
    args = parser.parse_args()
    if not 1 <= args.api_port <= 65535 or args.interval < 1:
        parser.error("请指定有效端口和至少 1 秒的检查间隔")
    if not webhook_configured():
        parser.error("请用 CLOUDHELM_WEBHOOK_CA_FILE 指向演练接收端的公开 CA 证书")
    args.directory.mkdir(mode=0o700, exist_ok=True)
    path = args.directory / f"hub-{args.api_port}.json"
    state = MonitorState()
    if path.exists():
        state = MonitorState.model_validate_json(path.read_text(encoding="utf-8"))
    print(datetime.now(UTC).isoformat(), "开始监测 Hub API，回环端口", args.api_port, flush=True)
    while True:
        check_once(args.api_port, state, path)
        time.sleep(args.interval)
