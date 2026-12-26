"""Focused contract rule checks; no InputSet freezing or product acceptance."""

import ast
import importlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CHECKS = ("identity", "resources", "task", "permits", "preview")


def check() -> dict:
    if not __debug__:
        raise RuntimeError("CONTRACT_CHECKS_REQUIRE_ASSERTIONS_ENABLED")
    sources = sorted(
        path for path in ROOT.joinpath("packages/contracts").rglob("*.py")
        if "__pycache__" not in path.parts
    )
    sources.extend(ROOT / f"tests/contracts/rules/{name}.py" for name in CHECKS)
    sources.append(Path(__file__))
    for path in sources:
        ast.parse(path.read_text(encoding="utf-8"), filename=path.relative_to(ROOT).as_posix())

    groups = {}
    for name in CHECKS:
        results = importlib.import_module(f"tests.contracts.rules.{name}").run_checks()
        if not results or any(result is not True for result in results.values()):
            raise AssertionError(f"DECISION_CHECK_FAILED: {name}")
        groups[name] = results
    return {"method_revision": "contracts-rules-check-r1", "groups": groups}


if __name__ == "__main__":
    print(json.dumps(check(), ensure_ascii=False, indent=2, sort_keys=True))
