"""P4-15 在构建节点用收件人公钥加密已停写的 OCI 制品库。"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def seal_file(source: Path, archive: Path, recipient: bytes) -> None:
    """直接加密业务快照，解密后保留文件原文。"""
    with archive.open("xb") as output:
        subprocess.run(["age", "-e", "-R", "-", source], input=recipient, stdout=output,
                       stderr=subprocess.DEVNULL, check=True)


def main():
    from scripts.p4_backup_drill import _run
    from scripts.p4_encrypted_backup import seal_backup

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifacts", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("code_ref")
    args = parser.parse_args()
    os.umask(0o077)
    recipient = sys.stdin.buffer.read().strip()
    if not recipient.startswith(b"age1") or b"\n" in recipient:
        parser.error("请从标准输入提供一行 age 收件人公钥。")
    with TemporaryDirectory(dir=args.work) as stage:
        backup = Path(stage) / "backup"
        result = _run("oci", backup, "--artifacts", args.artifacts, "--executor-id", "p4-node-builder",
                      "--code-ref", args.code_ref, "--freeze-id", "images-written", "--escrow-id", "p4-offsite")
        # age 的标准输入留给 tar 流，公钥文件随本轮明文备份一起清理。
        public_key = Path(stage) / "recipient"
        public_key.write_bytes(recipient)
        seal_backup(backup, args.work / "images.age", public_key, public=True)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
