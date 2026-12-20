"""可选的异机演练。只用 SFTP 传送本轮 age 密文，身份和清单摘要留在本地。"""

from contextlib import contextmanager
import os
import subprocess
import time
from uuid import uuid4


@contextmanager
def offsite(vault):
    target = os.environ.get("P4_SFTP_TARGET")
    if not target:
        yield lambda: None
        return
    windows = os.environ.get("P4_SFTP_CLIENT") == "windows"
    client = "sftp.exe" if windows else "sftp"
    local = subprocess.check_output(["wslpath", "-m", vault], encoding="utf-8").strip() if windows else str(vault)
    remote = "/var/tmp/cloudhelm-p4-" + uuid4().hex
    files = sorted(vault.glob("*.age"))
    assert files

    def batch(lines):
        subprocess.run([client, "-q", "-b", "-", "-oStrictHostKeyChecking=yes", "-oIdentitiesOnly=yes",
                        "-oConnectTimeout=10", "-oServerAliveInterval=10",
                        "-i", os.environ["P4_SFTP_IDENTITY_FILE"], "--", target],
                       input="\n".join(lines) + "\n", encoding="utf-8", stdout=subprocess.DEVNULL, check=True)

    def download():
        started = time.monotonic()
        batch([f'get {remote}/{p.name} "{local}/{p.name}"' for p in files])
        print("取回密文（秒）", round(time.monotonic() - started, 3), flush=True)

    started = time.monotonic()
    batch([f"mkdir {remote}", f"chmod 700 {remote}"])
    print("本轮 SFTP 目录", remote, flush=True)
    batch([f'put "{local}/{p.name}" {remote}/{p.name}' for p in files])
    print("已上传密文", sum(p.stat().st_size for p in files), "字节，耗时（秒）",
          round(time.monotonic() - started, 3), flush=True)
    for path in files:
        path.unlink()
    # 上传或取回中断时保留远端原件。只有取回并核对成功才删除。
    yield download
    batch([*(f"rm {remote}/{p.name}" for p in files), f"rmdir {remote}"])
