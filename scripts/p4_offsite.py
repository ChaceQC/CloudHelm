"""可选的异机演练。只用 SFTP 传送本轮 age 密文，身份和清单摘要留在本地。"""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
from uuid import uuid4

RECONNECTS = 3


def prefix_digest(path, size):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while size:
            block = stream.read(min(size, 1024 * 1024))
            if not block:
                raise ValueError("本地密文短于已传部分。")
            digest.update(block)
            size -= len(block)
    return digest.hexdigest()


class Transfer:
    def __init__(self, remote):
        if not re.fullmatch(r"/var/tmp/cloudhelm-p4-[a-z0-9-]+", remote):
            raise ValueError("只接受本轮演练的私有 SFTP 目录。")
        self.remote = remote
        self.windows = os.environ.get("P4_SFTP_CLIENT") == "windows"
        self.args = ["-oStrictHostKeyChecking=yes", "-oIdentitiesOnly=yes", "-oBatchMode=yes",
                     "-oConnectTimeout=10", "-oServerAliveInterval=10", "-i", os.environ["P4_SFTP_IDENTITY_FILE"],
                     "--", os.environ["P4_SFTP_TARGET"]]

    def batch(self, lines):
        client = "sftp.exe" if self.windows else "sftp"
        subprocess.run([client, "-q", "-R", "4", "-b", "-", *self.args],
                       input="\n".join(lines) + "\n", encoding="utf-8", stdout=subprocess.DEVNULL,
                       stderr=subprocess.PIPE, check=True)

    def transfer(self, path: Path, *, download=False, expected=None):
        if not re.fullmatch(r"[a-z]+(?:\.tar)?\.age", path.name):
            raise ValueError("只传输演练密文。")
        local = subprocess.check_output(["wslpath", "-m", path], encoding="utf-8").strip() if self.windows else str(path)
        if any(c in local for c in '\r\n"'):
            raise ValueError("密文路径无效。")
        remote = f"{self.remote}/{path.name}"
        ssh = "ssh.exe" if self.windows else "ssh"
        if not download:
            size = path.stat().st_size
            expected = size, prefix_digest(path, size)
        for attempt in range(RECONNECTS + 1):
            try:
                # 每次重连先读实际长度，不凭上一次发送的字节数判断断点。
                offset = path.stat().st_size if download and path.exists() else 0
                read = f"head -c {offset}" if download else "cat"
                command = (f"if test -f {remote}; then stat -c %s {remote}; "
                           f"{read} {remote} | sha256sum; fi")
                result = subprocess.run([ssh, *self.args, command], capture_output=True, encoding="utf-8", check=True)
                info = result.stdout.split()
                if not download:
                    offset = int(info[0]) if info else 0
                if download and (not info or int(info[0]) != expected[0]):
                    raise ValueError("远端密文缺失或大小不符。")
                if offset > expected[0] or offset and prefix_digest(path, offset) != info[1]:
                    raise ValueError("断点与原密文不符，保留两端文件。")
                print("已核对", path.name, offset, "/", expected[0], flush=True)
                if offset < expected[0]:
                    if download:
                        self.batch([f'{"reget" if offset else "get"} {remote} "{local}"'])
                    else:
                        self.batch([f'{"reput" if offset else "put"} "{local}" {remote}'])
                if download:
                    actual = path.stat().st_size, prefix_digest(path, path.stat().st_size)
                else:
                    result = subprocess.run([ssh, *self.args, f"stat -c %s {remote}; sha256sum {remote}"],
                                            capture_output=True, encoding="utf-8", check=True)
                    length, digest, _ = result.stdout.split()
                    actual = int(length), digest
                if actual != expected:
                    raise ValueError("传输后密文大小或摘要不匹配。")
                print("下载核对通过" if download else "上传核对通过", path.name, actual[0], flush=True)
                return actual
            except subprocess.CalledProcessError as error:
                if attempt == RECONNECTS or error.returncode != 255 or any(
                        message in error.stderr.lower() for message in ("permission denied", "host key verification failed")):
                    raise
                print("连接中断，准备重新连接", attempt + 1, "/", RECONNECTS, flush=True)
                time.sleep(2)


@contextmanager
def offsite(vault):
    target = os.environ.get("P4_SFTP_TARGET")
    if not target:
        yield lambda: None
        return
    remote = "/var/tmp/cloudhelm-p4-" + uuid4().hex
    client = Transfer(remote)
    files = sorted(vault.glob("*.age"))
    assert files

    def download():
        started = time.monotonic()
        for path in files:
            client.transfer(path, download=True, expected=checks[path])
        print("取回密文（秒）", round(time.monotonic() - started, 3), flush=True)

    started = time.monotonic()
    print("本轮 SFTP 目录", remote, flush=True)
    client.batch([f"mkdir {remote}", f"chmod 700 {remote}"])
    checks = {path: client.transfer(path) for path in files}
    # 清除本地密文前记下远端路径和校验值，进程退出后仍能核对下载断点。
    record = {path.name: {"size": size, "sha256": digest} for path, (size, digest) in checks.items()}
    (vault / "transfer.json").write_text(json.dumps({"remote": remote, "files": record}), encoding="utf-8")
    print("已上传密文", sum(p.stat().st_size for p in files), "字节，耗时（秒）",
          round(time.monotonic() - started, 3), flush=True)
    for path in files:
        path.unlink()
    # 上传或取回中断时保留远端原件。只有取回并核对成功才删除。
    yield download
    client.batch([*(f"rm {remote}/{p.name}" for p in files), f"rmdir {remote}"])
