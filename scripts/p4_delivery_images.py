"""离线准备本机便签演练用的 OCI 归档。所有变化都留在临时目录。"""

import io
import json
import tarfile
from importlib import import_module
from pathlib import Path

from packages.contracts.p1.build_records import build_artifact_record
from packages.contracts.p1.development_environment import POSTGRES_MANIFEST
from packages.contracts.p1.migration_chain import read_notes_title_revision
from packages.contracts.p1.workspace_git import content_digest

images = import_module("services.dev-runner.artifact_environment_images")
SOURCES = {
    "backend": ("cloudhelm-reference-backend:p0.2-r1", "sha256:dc924d57fc9c8221372326e377b59cdb78f9c606689a0cddda6dab726fbe8294"),
    "frontend": ("cloudhelm-reference-frontend:p0.2-r1", "sha256:251cbc7dffc8d8f0c842227fecde2637544208c38215e98c28f525ec68e7cafb"),
    "postgres": ("postgres:16.13", POSTGRES_MANIFEST),
}
TITLE_INDEX = b'''from alembic import op

revision = "0003_notes_title"
down_revision = "0002_add_updated_at_index"


def upgrade():
    op.create_index("ix_notes_title", "notes", ["title", "id"], unique=False)


def downgrade():
    op.drop_index("ix_notes_title", table_name="notes")
'''
TITLE_REVISION = read_notes_title_revision(TITLE_INDEX)


def _variant(store, directory, base, files):
    """在单平台镜像上增加一层，避免污染本机 BuildKit 缓存或修改已有标签。"""
    layer = io.BytesIO()
    with tarfile.open(fileobj=layer, mode="w") as output:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            output.addfile(entry, io.BytesIO(data))

    path = directory / "variant.tar"
    with store.open_archive(base.storage_id) as raw, tarfile.open(fileobj=raw) as source, \
            images._new_file(path) as stream, tarfile.open(fileobj=stream, mode="w") as target:
        def write(name, data):
            images._tar_member(target, name, len(data), io.BytesIO(data))

        def blob(media_type, data):
            digest = content_digest(data)
            write("blobs/sha256/" + digest[7:], data)
            return {"mediaType": media_type, "digest": digest, "size": len(data)}

        def encode(data):
            return json.dumps(data, separators=(",", ":")).encode("utf-8")

        manifest = json.load(source.extractfile("blobs/sha256/" + base.manifest_digest[7:]))
        config = json.load(source.extractfile("blobs/sha256/" + base.config_digest[7:]))
        for descriptor in manifest["layers"]:
            name = "blobs/sha256/" + descriptor["digest"][7:]
            images._tar_member(target, name, descriptor["size"], source.extractfile(name))
        added = blob("application/vnd.oci.image.layer.v1.tar", layer.getvalue())
        manifest["layers"].append(added)
        config["rootfs"]["diff_ids"].append(added["digest"])
        config["history"].append({"created_by": "CloudHelm P4 local drill"})
        manifest["config"] = blob(images.OCI_CONFIG, encode(config))
        descriptor = blob(images.OCI_MANIFEST, encode(manifest))
        descriptor["platform"] = {"os": "linux", "architecture": "amd64"}
        write("oci-layout", b'{"imageLayoutVersion":"1.0.0"}')
        write("index.json", encode({"schemaVersion": 2, "mediaType": images.OCI_INDEX, "manifests": [descriptor]}))
    artifact = build_artifact_record(base.role, store.publish(path))
    path.unlink()
    return artifact


def initial_images(docker, store, directory):
    original = {}
    for role, (tag, digest) in SOURCES.items():
        descriptor = json.loads(docker.command("image", "inspect", "--platform=linux/amd64", tag,
            "--format", "{{json .Descriptor}}"))
        if descriptor["digest"] != digest:
            raise RuntimeError(f"本机 {role} 镜像与演练版本不符")
        source, target = directory / "source.tar", directory / "single.tar"
        docker.command("image", "save", "--platform=linux/amd64", tag, "--output", str(source), timeout=120)
        images._filtered_export(source, target, {key: descriptor[key] for key in ("mediaType", "digest", "size")})
        original[role] = build_artifact_record(role, store.publish(target))
        source.unlink()
        target.unlink()
    return original


def prepare(docker, store, directory):
    original = initial_images(docker, store, directory)

    models = Path("examples/standalone-project/backend/app/models.py").read_bytes()
    models = models.replace(b'"updated_at"),)', b'"updated_at"), Index("ix_notes_title", "title", "id"))')
    assert b'Index("ix_notes_title"' in models
    backend = _variant(store, directory, original["backend"], {
        "app/app/models.py": models, "app/migrations/versions/0003_notes_title.py": TITLE_INDEX,
    })
    index = "usr/share/nginx/html/index.html"
    html = docker.command("run", "--rm", "--pull=never", "--network=none", "--entrypoint=cat",
        SOURCES["frontend"][0], "/" + index)
    assert b"</title>" in html
    versions = [tuple(original.values())]
    for label in (b"0003", b"0003-r2"):
        frontend = _variant(store, directory, original["frontend"], {
            index: html.replace(b"</title>", b" " + label + b"</title>"),
        })
        versions.append((backend, frontend, original["postgres"]))
    return versions
