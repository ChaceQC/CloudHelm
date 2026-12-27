"""多语言代码符号索引，用于快速定位仓库结构。"""

from __future__ import annotations

import ast
import re

from modules.common.text_safety import secret_context_path
from modules.common.errors import WorkspaceFileError
from modules.common.safe_paths import directory_at


_JS_SYMBOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("class", re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)")),
    ("interface", re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][A-Za-z0-9_$]*)")),
    ("type", re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=")),
    ("function", re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)")),
    ("const", re.compile(r"^\s*export\s+(?:const|let)\s+([A-Za-z_$][A-Za-z0-9_$]*)")),
)

_GO_SYMBOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("func", re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[|\()")),
    ("type", re.compile(r"^type\s+([A-Za-z_][A-Za-z0-9_]*)\s+")),
)

_RUST_SYMBOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("fn", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(?:const\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("struct", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?struct\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("enum", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?enum\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("trait", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:unsafe\s+)?trait\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("impl", re.compile(r"^\s*(?:unsafe\s+)?impl(?:<[^>]*>)?\s+([A-Za-z_][A-Za-z0-9_:]*(?:\s+for\s+[A-Za-z_][A-Za-z0-9_:]*)?)")),
)

_JVM_SYMBOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("class", re.compile(r"^\s*(?:(?:public|private|protected|internal|abstract|final|sealed|open|data|static)\s+)*class\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("interface", re.compile(r"^\s*(?:(?:public|private|protected|internal|sealed|fun)\s+)*interface\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("record", re.compile(r"^\s*(?:(?:public|private|protected|final|static)\s+)*record\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("enum", re.compile(r"^\s*(?:(?:public|private|protected|internal)\s+)*enum(?:\s+class)?\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("object", re.compile(r"^\s*(?:(?:public|private|protected|internal|data)\s+)*object\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("fun", re.compile(r"^\s*(?:(?:public|private|protected|internal|override|suspend|inline|open|abstract|final)\s+)*fun\s+(?:<[^>]+>\s*)?([A-Za-z_][A-Za-z0-9_.]*)\s*\(")),
)

_C_CSHARP_SYMBOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("class", re.compile(r"^\s*(?:(?:public|private|protected|internal|abstract|sealed|static|partial)\s+)*class\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("interface", re.compile(r"^\s*(?:(?:public|private|protected|internal|partial)\s+)*interface\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("record", re.compile(r"^\s*(?:(?:public|private|protected|internal|sealed|readonly|partial)\s+)*record(?:\s+(?:class|struct))?\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("struct", re.compile(r"^\s*(?:(?:public|private|protected|internal|readonly|partial|typedef)\s+)*struct\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("enum", re.compile(r"^\s*(?:(?:public|private|protected|internal|typedef)\s+)*enum(?:\s+class)?\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("func", re.compile(r"^(?:static\s+|inline\s+|extern\s+)?(?:const\s+)?[A-Za-z_][A-Za-z0-9_:*&<>\s]*\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^;]*\)\s*(?:const\s*)?\{")),
)


def _python_symbols(text: str, max_symbols: int) -> list[dict]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [{"kind": "syntax_error", "name": "<unparseable>", "line": 1}]
    symbols: list[dict] = []
    for node in tree.body:
        if len(symbols) >= max_symbols:
            break
        if isinstance(node, ast.ClassDef):
            methods = [
                child.name for child in node.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            ][:12]
            symbols.append({"kind": "class", "name": node.name, "line": node.lineno, "methods": methods})
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [arg.arg for arg in node.args.args][:8]
            entry = {
                "kind": "async_def" if isinstance(node, ast.AsyncFunctionDef) else "def",
                "name": node.name, "line": node.lineno, "args": args,
            }
            if node.decorator_list:
                entry["decorators"] = len(node.decorator_list)
            symbols.append(entry)
    return symbols


def _pattern_symbols(
    text: str,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
    max_symbols: int,
) -> list[dict]:
    symbols: list[dict] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if len(symbols) >= max_symbols:
            break
        for kind, pattern in patterns:
            match = pattern.match(line)
            if match:
                symbols.append({"kind": kind, "name": match.group(1), "line": lineno})
                break
    return symbols


def extract_file_symbols(path: str, text: str, *, max_symbols: int = 24) -> list[dict]:
    lower = path.lower()
    if lower.endswith(".py"):
        return _python_symbols(text, max_symbols)
    if lower.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")):
        return _pattern_symbols(text, _JS_SYMBOL_PATTERNS, max_symbols)
    if lower.endswith(".go"):
        return _pattern_symbols(text, _GO_SYMBOL_PATTERNS, max_symbols)
    if lower.endswith(".rs"):
        return _pattern_symbols(text, _RUST_SYMBOL_PATTERNS, max_symbols)
    if lower.endswith((".java", ".kt", ".kts")):
        return _pattern_symbols(text, _JVM_SYMBOL_PATTERNS, max_symbols)
    if lower.endswith((".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".cs")):
        return _pattern_symbols(text, _C_CSHARP_SYMBOL_PATTERNS, max_symbols)
    return []


def build_repo_map(files: int, request, observed, base: dict, *, safe_text_fn, append_page_fn) -> dict:
    entries = observed.manifest.files
    if request.path and not any(entry.path == request.path for entry in entries):
        with directory_at(files, request.path):
            pass
    result = {
        **base, "path": request.path, "offset": request.offset, "files": [],
        "total_matched_files": 0, "truncated": True, "next_offset": request.offset,
    }
    matched = [
        entry for entry in entries
        if not secret_context_path(entry.path)
        and (not request.path or entry.path == request.path or entry.path.startswith(request.path + "/"))
    ]
    result["total_matched_files"] = len(matched)
    for entry in matched[request.offset:]:
        symbols: list[dict] = []
        note = None
        try:
            text = safe_text_fn(files, entry)
            symbols = extract_file_symbols(entry.path, text, max_symbols=request.max_symbols_per_file)
        except WorkspaceFileError as error:
            if error.code in {"workspace_code_file_too_large", "workspace_code_not_text"}:
                note = error.code
            else:
                raise
        item = {
            "path": entry.path, "digest": entry.content_digest, "size_bytes": entry.size_bytes,
            "symbols": symbols, **({"note": note} if note else {}),
        }
        if not append_page_fn(result, "files", item, request.max_files):
            return result
    result.update(truncated=False, next_offset=None)
    return result
