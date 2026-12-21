"""机外只读代理仅登记给一个环境，地址由运维端的 SSH 转发决定。"""

import os


def external_binding_id() -> str | None:
    return os.environ.get("CLOUDHELM_NOTES_PROBE_BINDING_ID") or None
