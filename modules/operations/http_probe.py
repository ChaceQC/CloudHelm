"""从当前机器的便签入口读取一次，只返回状态、耗时和检查结果。"""

import asyncio
import json
from time import monotonic

import httpx

from packages.contracts.p1.probes import ProbeResult, ProbeSettings

_MAX_BYTES = 64 * 1024
_EXTERNAL_PORT = 58092


def run_probe(settings: ProbeSettings, *, port: int | None = None) -> ProbeResult:
    if settings.source == "external_http":
        port = _EXTERNAL_PORT
    elif port is None:
        raise ValueError("internal_probe_port_required")
    return asyncio.run(_read(settings, port))


async def _read(settings: ProbeSettings, port: int) -> ProbeResult:
    url = f"http://127.0.0.1:{port}{settings.path}"
    started = monotonic()
    status = None

    def result(reason):
        return ProbeResult(status_code=status, duration_ms=int((monotonic() - started) * 1000),
                           passed=reason == "ok", reason=reason)

    try:
        # 连接、响应头和整个正文共用一次超时，持续少量发数据也不能延长等待。
        async with (
            asyncio.timeout(settings.timeout_seconds),
            httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=None) as client,
            client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response,
        ):
            if not 100 <= response.status_code <= 599:
                return result("invalid_response")
            status = response.status_code
            if status != 200:
                return result("http_status")
            if int(response.headers.get("content-length", "0")) > _MAX_BYTES:
                return result("too_large")
            body = bytearray()
            async for block in response.aiter_raw():
                if len(body) + len(block) > _MAX_BYTES:
                    return result("too_large")
                body.extend(block)
            data = json.loads(body.decode("utf-8"))
    except (TimeoutError, httpx.TimeoutException):
        return result("timeout")
    except (OSError, httpx.NetworkError):
        return result("unreachable")
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError):
        return result("invalid_response")

    if settings.check == "note_id":
        passed = isinstance(data, dict) and type(data.get("id")) is int and data["id"] == settings.note_id
    elif settings.expected_ids is not None:
        passed = isinstance(data, list) and len(data) == 2 and all(
            isinstance(note, dict) and type(note.get("id")) is int and note["id"] == expected
            for note, expected in zip(data, settings.expected_ids)
        )
    else:
        passed = data == {"status": "ok" if settings.check == "health" else "ready"}
    return result("ok" if passed else "assertion_failed")
