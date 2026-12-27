"""Focused development check for safe paths and a real bare-Git file view."""

import os
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from modules.agent_runtime.source_context import read_source_context
from modules.integration.git_merge import MergeGitStore
from modules.workspaces import candidate_git
from modules.common.git_objects import GitObjectStore, managed_repository_slot, read_commit_files
from modules.common.safe_paths import PrivateRoot, directory_at, read_regular, write_new_file
from modules.common.errors import WorkspaceFileError
from modules.workspaces.workfiles import WorkfileStore
from modules.workspaces.workspace_views import observe
from packages.contracts.agent.runtime import ContextSourceRead
from packages.contracts.projects.sources import make_source_revision_id
from packages.contracts.workspaces.candidates import CandidateFreezeSpec, workspace_runtime_scope_id
from packages.contracts.workspaces.git import RegisteredGitSource, WorkspaceBinding

_FIXTURE_ENV = {
    "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
    "HOME": "/nonexistent", "XDG_CONFIG_HOME": "/nonexistent",
    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_AUTHOR_NAME": "CloudHelm fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "CloudHelm fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_AUTHOR_DATE": "2026-10-15T00:00:00Z", "GIT_COMMITTER_DATE": "2026-10-15T00:00:00Z",
}


def _git(repository: Path, *arguments: str, data: bytes | None = None) -> str:
    result = subprocess.run(
        ["/usr/bin/git", f"--git-dir={repository}", *arguments], input=data,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_FIXTURE_ENV,
        cwd="/", timeout=10, check=False,
    )
    if result.returncode:
        raise RuntimeError("fixture_git_failed")
    return result.stdout.decode("utf-8").strip()


def _tree(repository: Path, files: dict) -> str:
    entries = []
    ordered = sorted(
        files.items(),
        key=lambda item: (item[0] + ("/" if isinstance(item[1], dict) else "")).encode("utf-8"),
    )
    for name, value in ordered:
        if isinstance(value, dict):
            mode, oid = "40000", _tree(repository, value)
        else:
            mode, data = value
            if mode == "160000":
                oid = data
            else:
                oid = _git(repository, "hash-object", "-w", "--stdin", data=data)
        entries.append(mode.encode() + b" " + name.encode("utf-8") + b"\0" + bytes.fromhex(oid))
    return _git(repository, "hash-object", "--literally", "-t", "tree", "-w", "--stdin",
                data=b"".join(entries))


def _commit(repository: Path, tree: str, parent: str | None = None) -> str:
    parent_arg = ("-p", parent) if parent else ()
    return _git(repository, "commit-tree", tree, *parent_arg, data=b"controlled fixture\n")


def _reject(checks: list[str], label: str, code: str, call) -> None:
    try:
        call()
    except WorkspaceFileError as error:
        if error.code != code:
            raise AssertionError(f"{label}: expected {code}, got {error.code}") from None
    else:
        raise AssertionError(f"{label}: rejection missing")
    checks.append(label)


def _safe_paths(root: Path, checks: list[str]) -> None:
    boundary = root / "boundary"
    boundary.mkdir(mode=0o700)
    outside = root / "outside.txt"
    outside.write_bytes(b"outside")
    (boundary / "linked").symlink_to(outside)
    (boundary / "linked-dir").symlink_to(root, target_is_directory=True)
    os.mkfifo(boundary / "fifo", 0o600)
    os.link(outside, boundary / "hardlink")
    (boundary / "large").write_bytes(b"four")

    storage = PrivateRoot(boundary)
    try:
        with storage.exclusive() as directory:
            for path in ("../outside.txt", ".git/config", "a\\b"):
                _reject(checks, f"path:{path}", "workspace_path_invalid",
                        lambda path=path: write_new_file(directory, path, b"forbidden"))
            _reject(checks, "symlink-file", "storage_not_service_owned",
                    lambda: read_regular(directory, "linked", 32))
            _reject(checks, "symlink-directory", "storage_path_unavailable",
                    lambda: read_regular(directory, "linked-dir/outside.txt", 32))
            _reject(checks, "fifo", "storage_not_service_owned",
                    lambda: read_regular(directory, "fifo", 32))
            _reject(checks, "hardlink", "storage_hardlink_forbidden",
                    lambda: read_regular(directory, "hardlink", 32))
            _reject(checks, "read-limit", "storage_file_too_large",
                    lambda: read_regular(directory, "large", 3))
            write_new_file(directory, "nested/valid.txt", b"UTF-8: \xe4\xb8\xad\xe6\x96\x87")
            assert read_regular(directory, "nested/valid.txt", 32).startswith(b"UTF-8:")
        assert outside.read_bytes() == b"outside"
    finally:
        storage.close()


def _source(root: Path, object_format: str, checks: list[str]) -> None:
    repositories, views = root / "repositories", root / "views"
    repositories.mkdir(mode=0o700)
    views.mkdir(mode=0o700)
    source = RegisteredGitSource(
        project_id="project-fixture", source_id="source-fixture", source_revision=1,
        kind="managed_bare", target_branch="refs/heads/main", object_format=object_format,
        access_mode="read_write",
    )
    repository = repositories / managed_repository_slot(source)
    subprocess.run(
        ["/usr/bin/git", "init", "--bare", "--initial-branch=main", "--template=",
         f"--object-format={object_format}", str(repository)],
        env=_FIXTURE_ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=10, check=True,
    )
    repository.chmod(0o700)
    files = {
        "README.md": ("100644", b"original\r\n"),
        "src": {"main.py": ("100644", b"print('fixture')\n")},
        "run.sh": ("100755", b"#!/bin/sh\nexit 0\n"),
    }
    first = _commit(repository, _tree(repository, files))
    latest = _commit(repository, _tree(repository, {"later.txt": ("100644", b"later")}), first)
    _git(repository, "update-ref", "refs/heads/main", latest)

    git = GitObjectStore(repositories)
    store = None
    try:
        git.register_source(source)
        _reject(checks, "external-source", "git_external_source_unsupported",
                lambda: git.register_source(source.model_copy(update={"kind": "external"})))
        with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "invalid", "GIT_DIR": "/untrusted"}):
            tree = git.inspect_commit(source, first)
        assert tree.commit == first
        assert {entry.path for entry in tree.files} == {"README.md", "src/main.py", "run.sh"}

        with git.open_commit(source, first) as (tree, reader):
            readme = next(entry for entry in tree.files if entry.path == "README.md")
            assert reader(readme) == b"original\r\n"
        _reject(checks, "expired-reader", "git_file_scope_mismatch", lambda: reader(readme))

        outsider = _commit(repository, _tree(repository, {"orphan.txt": ("100644", b"orphan")}))
        _reject(checks, "outside-target", "git_commit_outside_target",
                lambda: git.inspect_commit(source, outsider))
        _reject(checks, "non-exact-commit", "git_object_format_mismatch",
                lambda: git.inspect_commit(source, "HEAD"))

        # 验证保活引用：写入 refs/cloudhelm/revisions/<source_revision_id> 后，即使分支强推覆盖历史，按旧版本仍可读原文件。
        first_rev_id = make_source_revision_id(source.source_id, first, source.source_prefix)
        retained_ref = git.retain_revision_ref(source, first_rev_id, first)
        assert retained_ref == f"refs/cloudhelm/revisions/{first_rev_id}"
        assert git.retain_revision_ref(source, first_rev_id, first) == retained_ref
        _reject(checks, "revision-ref-conflict", "git_revision_ref_conflict",
                lambda: git.retain_revision_ref(source, first_rev_id, latest))

        rewritten = _commit(repository, _tree(repository, {"rewritten.txt": ("100644", b"force-pushed\n")}))
        _git(repository, "update-ref", "refs/heads/main", rewritten)
        _reject(checks, "force-pushed-outside-target", "git_commit_outside_target",
                lambda: git.inspect_commit(source, first))
        with git.open_revision(source, first_rev_id, first) as (rev_tree, rev_reader):
            assert rev_tree.commit == first
            rev_readme = next(entry for entry in rev_tree.files if entry.path == "README.md")
            assert rev_reader(rev_readme) == b"original\r\n"
        _reject(checks, "revision-ref-mismatch", "git_revision_ref_mismatch",
                lambda: git.inspect_revision(source, first_rev_id, rewritten))
        _git(repository, "update-ref", "refs/heads/main", latest)
        checks.append("source-revision-retained-across-force-push")

        binding = WorkspaceBinding(
            workspace_id="workspace-one", project_id=source.project_id, task_id="task-fixture",
            work_item_id="item-fixture", owner_user_id="owner-fixture", source_id=source.source_id,
            source_revision=1, source_revision_id=first_rev_id, base_commit=first,
            workspace_revision=1, write_generation=1,
        )
        store = WorkfileStore(views, git, lambda operation_id: binding)
        receipt = store.materialize(binding, "materialize-one")
        location = views / receipt.storage_id / "files"
        assert store.materialize(binding, "materialize-one") == receipt
        assert store.query(binding, "materialize-one") == receipt
        assert not (location / ".git").exists()
        assert (location / "README.md").read_bytes() == b"original\r\n"
        assert os.stat(location / "run.sh").st_mode & 0o777 == 0o755
        (location / "README.md").write_bytes(b"later edit")
        assert store.query(binding, "materialize-one") == receipt
        checks.append("real-git-file-view-and-immutable-receipt")

        unsafe = (
            ({"link": ("120000", b"/outside")}, "git_entry_type_unsupported"),
            ({"sub": {"link": ("120000", b"../../outside")}}, "git_entry_type_unsupported"),
            ({"sub": {"link": ("120000", b"../.git/config")}}, "git_entry_type_unsupported"),
            ({"..": ("100644", b"escape")}, "git_path_unsupported"),
            ({".lfsconfig": ("100644", b"[lfs]\nurl = https://example.invalid\n")}, "git_extension_unsupported"),
            ({".gitattributes": ("100644", b"*.bin filter=lfs diff=lfs merge=lfs -text\n")}, "git_attributes_unsupported"),
            ({".gitattributes": ("100644", b"[attr]custom -diff\n")}, "git_attributes_unsupported"),
            ({".gitattributes": ("100644", b"*.txt ident\n")}, "git_attributes_unsupported"),
            ({"asset.bin": ("100644", b"version https://git-lfs.github.com/spec/v1\noid sha256:00\n")}, "git_lfs_unsupported"),
        )
        for index, (bad_files, error) in enumerate(unsafe):
            commit = _commit(repository, _tree(repository, bad_files), latest)
            _git(repository, "update-ref", "refs/heads/main", commit)
            _reject(checks, f"unsafe-git-tree-{index}", error,
                    lambda commit=commit: git.inspect_commit(source, commit))

        relaxed_files = {
            "README.md": ("100644", b"relaxed\n"),
            ".gitattributes": (
                "100644",
                b"*.png binary\n*.txt -binary eol=crlf\n*.py diff=python\n"
                b"package-lock.json merge=ours\ndist/* linguist-generated=true linguist-vendored\n"
                b"tests/* export-ignore\ndocs/* -export-ignore export-subst\n",
            ),
            ".gitmodules": ("100644", b'[submodule "vendor/lib"]\n\tpath = vendor/lib\n'),
            "docs": {"readme-link": ("120000", b"../README.md")},
            "vendor": {"lib": ("160000", first)},
        }
        relaxed = _commit(repository, _tree(repository, relaxed_files), latest)
        _git(repository, "update-ref", "refs/heads/main", relaxed)
        relaxed_rev_id = make_source_revision_id(source.source_id, relaxed, source.source_prefix)
        git.retain_revision_ref(source, relaxed_rev_id, relaxed)
        relaxed_tree = git.inspect_commit(source, relaxed)
        assert {entry.path for entry in relaxed_tree.files} == {"README.md", ".gitattributes", ".gitmodules"}
        binding_relaxed = binding.model_copy(
            update={"workspace_id": "workspace-relaxed", "source_revision_id": relaxed_rev_id, "base_commit": relaxed},
        )
        store_relaxed = WorkfileStore(views, git, lambda operation_id: binding_relaxed)
        try:
            relaxed_receipt = store_relaxed.materialize(binding_relaxed, "materialize-relaxed")
            relaxed_dir = views / relaxed_receipt.storage_id / "files"
            assert not (relaxed_dir / "docs").exists()
            assert not (relaxed_dir / "vendor").exists()
            assert (relaxed_dir / ".gitmodules").is_file()
            assert (relaxed_dir / ".gitattributes").is_file()
        finally:
            store_relaxed.close()
        checks.append("relaxed-gitattributes-symlink-submodule")

        _source_prefix_checks(root, object_format, checks)
    finally:
        if store is not None:
            store.close()
        git.close()


def _source_prefix_checks(root: Path, object_format: str, checks: list[str]) -> None:
    repositories, views = root / "mono-repositories", root / "mono-views"
    repositories.mkdir(mode=0o700)
    views.mkdir(mode=0o700)
    source = RegisteredGitSource(
        project_id="project-mono", source_id="source-mono", source_revision=1,
        kind="managed_bare", target_branch="refs/heads/main", source_prefix="apps/web",
        object_format=object_format, access_mode="read_write",
    )
    repository = repositories / managed_repository_slot(source)
    subprocess.run(
        ["/usr/bin/git", "init", "--bare", "--initial-branch=main", "--template=",
         f"--object-format={object_format}", str(repository)],
        env=_FIXTURE_ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=10, check=True,
    )
    repository.chmod(0o700)
    seed_sub = _commit(repository, _tree(repository, {"sub.txt": ("100644", b"sub\n")}))
    mono_files = {
        "README.md": ("100644", b"monorepo root\n"),
        "apps": {
            "web": {
                "index.ts": ("100644", b"export const version = 1;\n"),
                "src": {"ref": ("120000", b"../index.ts")},
            },
            "api": {"main.py": ("100644", b"print('api')\n")},
        },
        "vendor": {"sub": ("160000", seed_sub)},
    }
    base = _commit(repository, _tree(repository, mono_files))
    _git(repository, "update-ref", "refs/heads/main", base)

    git = GitObjectStore(repositories)
    store = None
    try:
        git.register_source(source)
        tree = git.inspect_commit(source, base)
        assert [entry.path for entry in tree.files] == ["index.ts"]

        ctx = read_source_context(
            git, source, base,
            (ContextSourceRead(path="index.ts", digest=tree.files[0].content_digest, purpose="source", start_line=1, max_lines=20),),
        )
        assert ctx["documents"][0]["path"] == "index.ts"
        assert "version = 1" in ctx["documents"][0]["content"]

        mono_rev_id = make_source_revision_id(source.source_id, base, source.source_prefix)
        git.retain_revision_ref(source, mono_rev_id, base)
        binding = WorkspaceBinding(
            workspace_id="workspace-mono", project_id=source.project_id, task_id="task-mono",
            work_item_id="item-mono", owner_user_id="owner-mono", source_id=source.source_id,
            source_revision=1, source_revision_id=mono_rev_id, base_commit=base,
            workspace_revision=1, write_generation=1,
        )
        store = WorkfileStore(views, git, lambda operation_id: binding)
        receipt = store.materialize(binding, "materialize-mono")
        ws_dir = views / receipt.storage_id / "files"
        (ws_dir / "index.ts").write_bytes(b"export const version = 2;\n")

        ws_root = PrivateRoot(views)
        try:
            with ws_root.exclusive() as vroot, directory_at(vroot, receipt.storage_id + "/files") as files_fd:
                obs = observe(files_fd)
                spec = CandidateFreezeSpec(
                    binding=binding, materialization_operation_id="materialize-mono",
                    candidate_id="cand-mono", expected_manifest_digest=obs.digest,
                    runtime_scope_id=workspace_runtime_scope_id(binding),
                )
                with git.candidate_repository(source, base) as (meta, _):
                    cand_commit = candidate_git.prepare(meta, source, files_fd, obs.manifest, spec, "freeze-mono")
                    candidate_git.retain(meta, "freeze-mono", cand_commit)
                    candidate_git.verify(meta, source, obs.manifest, spec, "freeze-mono", cand_commit)
                    _, full_files = read_commit_files(meta, cand_commit, "", time.monotonic() + 60)
                    assert {f.path for f in full_files} == {"README.md", "apps/web/index.ts", "apps/api/main.py"}
        finally:
            ws_root.close()

        # Advance sibling directory outside source_prefix on target branch -> clean merge!
        sibling_updated = {
            **mono_files,
            "apps": {**mono_files["apps"], "api": {"main.py": ("100644", b"print('api v2')\n")}},
        }
        main_v2 = _commit(repository, _tree(repository, sibling_updated), base)
        _git(repository, "update-ref", "refs/heads/main", main_v2)

        merge_store = MergeGitStore(git)
        prep = merge_store.prepare(source, "merge-mono-clean", cand_commit)
        assert prep.state == "prepared" and prep.integrated_commit is not None
        assert merge_store.query(source, "merge-mono-clean") == prep
        with git.integration_repository(source) as meta:
            _, merged_sub = read_commit_files(meta, prep.integrated_commit, source.source_prefix, time.monotonic() + 60)
            _, merged_all = read_commit_files(meta, prep.integrated_commit, "", time.monotonic() + 60)
            assert [f.path for f in merged_sub] == ["index.ts"]
            assert {f.path for f in merged_all} == {"README.md", "apps/web/index.ts", "apps/api/main.py"}

        # Conflict inside source_prefix -> conflict path stripped to workspace-relative path
        conflict_files = {
            **sibling_updated,
            "apps": {
                **sibling_updated["apps"],
                "web": {"index.ts": ("100644", b"export const version = 99;\n")},
            },
        }
        main_v3 = _commit(repository, _tree(repository, conflict_files), main_v2)
        _git(repository, "update-ref", "refs/heads/main", main_v3)
        conflict_prep = merge_store.prepare(source, "merge-mono-conflict", cand_commit)
        assert conflict_prep.state == "conflict"
        assert conflict_prep.conflict_paths == ("index.ts",)
        assert merge_store.query(source, "merge-mono-conflict") == conflict_prep
        checks.append("source-prefix-candidate-and-merge")
    finally:
        if store is not None:
            store.close()
        git.close()


def main() -> None:
    checks = []
    with tempfile.TemporaryDirectory(prefix="cloudhelm-workspace-git-") as temporary:
        root = Path(temporary)
        _safe_paths(root, checks)
        for object_format in ("sha1", "sha256"):
            fixture = root / object_format
            fixture.mkdir(mode=0o700)
            _source(fixture, object_format, checks)
    print(f"workspace Git and safe-path checks passed: {len(checks)} cases")


if __name__ == "__main__":
    main()
