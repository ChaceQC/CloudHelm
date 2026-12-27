"""本地开发环境与候选预览共用的资源配额规格。"""

from __future__ import annotations

from packages.contracts.execution.resources import ResourceVector

RUNTIME_BYTES = 16 * 1024**2
ENVELOPE = ResourceVector(
    memory_mib=4096,
    cpu_millicores=3000,
    pids=512,
    disk_bytes=4 * 1024**3 + RUNTIME_BYTES,
    heavy_slots=1,
)
PREVIEW_ENVELOPE = ResourceVector.model_validate(ENVELOPE.model_dump() | {"preview_slots": 1})
