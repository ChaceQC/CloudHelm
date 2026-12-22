"""在新目录重建观星手册的三次 Git 提交。"""

import argparse
import os
import subprocess
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "examples" / "static-site"


def prepare(repo: Path) -> None:
    repo.mkdir(parents=True)
    site = repo / "site"
    (site / "src").mkdir(parents=True)
    for name in ("package.json", "package-lock.json", "build.mjs", "src/app.js", "src/edition.js"):
        text = (SOURCE / "site" / name).read_text(encoding="utf-8")
        (site / name).write_text(text, encoding="utf-8", newline="\n")
    home = (SOURCE / "site/src/index.html").read_text(encoding="utf-8")

    env = os.environ.copy()
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = "Handbook"
        env[f"GIT_{role}_EMAIL"] = "handbook@example.org"

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgSign=false", *args],
            cwd=repo, env=env, encoding="utf-8",
        ).strip()

    git("init", "--quiet", "--object-format=sha1", "--initial-branch=dev")
    for number, tag in enumerate(("v1", "broken", "v2"), start=1):
        html = home.replace("/app.js", "/missing.js") if tag == "broken" else home
        (site / "src/index.html").write_text(html, encoding="utf-8", newline="\n")
        if tag == "v2":
            edition = (SOURCE / "upgrade/edition.js").read_text(encoding="utf-8")
            (site / "src/edition.js").write_text(edition, encoding="utf-8", newline="\n")
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"2026-12-22T00:0{number}:00Z"
        git("add", "site")
        git("commit", "--quiet", "-m", f"handbook {tag}")
        git("tag", "--no-sign", tag)
        print(tag, git("rev-parse", "HEAD"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path, help="尚不存在的仓库目录")
    prepare(parser.parse_args().repository)
