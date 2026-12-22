"""只向本轮站点构建盘导入公开缓存中的 BuildKit、Node 和 Nginx。"""

from io import BytesIO
import json
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory

from modules.execution.docker_endpoint import use_socket
from scripts.p4_release_host import runner


def warm_site(tools, state, socket, uid):
    tool = runner("toolchain")
    with TemporaryDirectory(dir=state) as temp, use_socket(socket):
        work = Path(temp)
        # 同一份公开缓存还有便签的基础镜像，只取 BuildKit 的清单、配置和层。
        archive = work / "builder.tar"
        with tarfile.open(tools / "bases.tar") as source, tarfile.open(archive, "w") as output:
            index = json.load(source.extractfile("index.json"))
            item, = [value for value in index["manifests"] if value["digest"] == tool.TOOLCHAIN_DIGEST]
            index["manifests"] = [item]
            raw = json.dumps(index).encode("utf-8")
            entry = tarfile.TarInfo("index.json")
            entry.size = len(raw)
            output.addfile(entry, BytesIO(raw))
            manifest = json.load(source.extractfile("blobs/sha256/" + item["digest"][7:]))
            paths = ["blobs/sha256/" + value["digest"][7:] for value in (item, manifest["config"], *manifest["layers"])]
            for name in ("oci-layout", *paths):
                output.addfile(source.getmember(name), source.extractfile(name))
        subprocess.run([tools / "bin/ctr", "-a", socket.parent / "containerd.sock", "-n", "cloudhelm-development",
                        "images", "import", "--no-unpack", "--digests", archive], stdout=subprocess.DEVNULL, check=True)
        client = tool.DockerClient.create(work)
        reference = tool.TOOLCHAIN_TAG + "@" + tool.TOOLCHAIN_DIGEST
        observed = client.run("image", "inspect", "--format", "{{.Id}}", reference)
        assert observed.stdout.strip() == tool.TOOLCHAIN_DIGEST
    seeds = state / "engineering-seeds"
    subprocess.run(["mkdir", "-m", "700", seeds], user=uid, group=uid, extra_groups=(), check=True)
    subprocess.run(["cp", "-R", tools / "seeds/engineering-seeds/frontend-images", seeds],
                   user=uid, group=uid, extra_groups=(), check=True)
