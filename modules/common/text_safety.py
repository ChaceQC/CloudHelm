"""通用敏感路径识别与文本脱敏工具，不依赖数据库或业务会话状态。"""

from __future__ import annotations

import math
import re

_REDACTED = "[REDACTED]"
_LINE_BREAKS = "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?"
    r"(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
    re.IGNORECASE,
)
_URL_CREDENTIALS = re.compile(
    r"\b(?P<scheme>[a-z][a-z0-9+.-]*://)(?P<userinfo>[^\s/\"'<>]+)@(?P<host>\[[0-9a-fA-F:]+\]|[^\s/\"'<>:?#]+)",
    re.IGNORECASE,
)
_LOCAL_CONTAINER_HOST_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_LOCAL_HOST_SUFFIXES = (".local", ".internal", ".example", ".localhost", ".invalid", ".test")
BARE_SECRET_TOKEN_RE = re.compile(
    r"(?:\b(?:Bearer|Basic)[ \t]+[A-Za-z0-9._~+/=-]{12,}"
    r"|\bsk-[A-Za-z0-9_-]{12,}"
    r"|\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}"
    r"|\bgithub_pat_[A-Za-z0-9_]{20,}"
    r"|\bglpat-[A-Za-z0-9_-]{16,}"
    r"|\bAIza[0-9A-Za-z_-]{20,}"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\bxox[baprs]-[0-9A-Za-z-]{10,}"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})",
    re.IGNORECASE,
)
_ASSIGNMENT = re.compile(
    r"(?<![\w.-])[\"']?(?P<key>(?=[\w.-]*(?:secret|token|password|passwd|credential|"
    r"api[_-]?key|private[_-]?key|access[_-]?key|authorization))[a-z_][\w.-]*)[\"']?[ \t]*(?P<op>[:=])[ \t]*",
    re.IGNORECASE,
)
_NON_SECRET_KEY_SUFFIXES = (
    "_tokens", "_count", "_unit", "_limit", "_length", "_revision", "_id", "_ids",
    "_ref", "_refs", "_name", "_path", "_file", "_env", "_mode", "_ready", "_status",
    "_type", "_kind", "_header", "_headers", "_algorithm", "_policy", "_field",
    "_required", "_enabled", "_hint", "_mask", "_digest", "_envelope", "_label", "_title",
    "_summary", "_error", "_code", "_url", "_uri", "_endpoint", "_scope", "_version",
)
_NON_SECRET_KEY_PREFIXES = ("has_", "is_", "allow_", "require_", "max_", "min_", "num_", "total_")
_SAFE_QUOTED_LITERALS = frozenset({
    "", "[redacted]", "redacted", "***", "string", "password", "secret", "token",
    "secret_store", "authorization", "none", "null", "true", "false",
})
_TYPE_OR_CODE_WORDS = frozenset({
    "str", "string", "int", "integer", "float", "number", "bool", "boolean", "bytes",
    "any", "unknown", "void", "never", "object", "dict", "list", "tuple", "set",
    "none", "null", "undefined", "true", "false", "secretstr", "identifier", "safeidentifier",
    "optional", "annotated", "literal", "union", "field", "column", "mapped",
})
_QUOTED_VALUE = re.compile(r"""^(?P<quote>["'])(?P<inner>(?:\\.|(?!(?P=quote)).)*)(?P=quote)""")
_PLACEHOLDER_LITERAL = re.compile(r"^(?:\$\{[^}]+\}|\$[A-Za-z_][A-Za-z0-9_]*|<[^<>]{1,64}>|\*{3,}|x{4,})$", re.IGNORECASE)
_ENV_UNQUOTED_VALUE = re.compile(r"^[A-Za-z0-9._~+/=!@#$%^&*:-]{6,}$")
_PLAIN_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SOURCE_CODE_EXTENSIONS = (
    ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".css", ".scss", ".less", ".html", ".htm", ".vue", ".svelte",
    ".rs", ".go", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs",
    ".rb", ".php", ".sql", ".md", ".rst",
)
_ENV_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template", ".env.schema"})
_SECRET_CONFIG_EXTENSIONS = (".json", ".yaml", ".yml", ".toml", ".ini", ".conf", ".cfg", ".properties", ".env", ".txt")
_SECRET_CONFIG_FILE_RE = re.compile(r"(?:secret|credential|private[_-]?key|service[_-]?account)")


def _is_secret_bearing_key(key: str) -> bool:
    normalized = key.casefold().replace("-", "_")
    if normalized in {"tokens", "max_tokens", "prompt_tokens", "completion_tokens", "input_tokens", "output_tokens"}:
        return False
    if normalized.startswith(_NON_SECRET_KEY_PREFIXES) or normalized.endswith(_NON_SECRET_KEY_SUFFIXES):
        return False
    return True


def _is_secret_quoted_literal(inner: str) -> bool:
    stripped = inner.strip()
    if stripped.casefold() in _SAFE_QUOTED_LITERALS:
        return False
    if _PLACEHOLDER_LITERAL.fullmatch(stripped):
        return False
    return True


def _redact_assignment_line(body: str) -> tuple[str, bool]:
    for match in _ASSIGNMENT.finditer(body):
        key = match.group("key")
        if not _is_secret_bearing_key(key):
            continue
        rhs = body[match.end():]
        stripped = rhs.strip()
        if not stripped:
            continue
        if match.group("op") == ":" and re.fullmatch(r"[|>][+-]?", stripped.split("#", 1)[0].strip()):
            return body[:match.end()] + _REDACTED, True

        quoted = _QUOTED_VALUE.match(stripped)
        if quoted:
            if _is_secret_quoted_literal(quoted.group("inner")):
                return body[:match.end()] + _REDACTED, False
            continue

        if match.group("op") == ":" and "=" in stripped:
            eq_idx = body.find("=", match.end())
            if eq_idx != -1:
                after_eq = body[eq_idx + 1:].strip()
                q_default = _QUOTED_VALUE.match(after_eq)
                if q_default and _is_secret_quoted_literal(q_default.group("inner")):
                    prefix_end = eq_idx + 1 + (len(body[eq_idx + 1:]) - len(body[eq_idx + 1:].lstrip(" \t")))
                    return body[:prefix_end] + _REDACTED, False
            continue

        head = stripped.split("#", 1)[0].split("//", 1)[0].strip().rstrip(",;)}")
        if not head or head[0] in "{[(<$" or head.startswith("${"):
            continue
        first_token = re.split(r"[\s|,\[\]()=?:;]+", head, maxsplit=1)[0].casefold()
        if first_token in _TYPE_OR_CODE_WORDS:
            continue
        if "(" in head or "." in head or "[" in head or "=>" in head:
            continue
        if _PLAIN_IDENTIFIER.fullmatch(head):
            prefix_before_key = body[:match.start()].strip()
            if prefix_before_key or match.group("op") == "=" and (" " in body[match.start():match.end()]):
                continue
            if not any(ch.isdigit() for ch in head):
                continue
        if _ENV_UNQUOTED_VALUE.fullmatch(head) and not _PLACEHOLDER_LITERAL.fullmatch(head):
            if head.isdigit():
                continue
            return body[:match.end()] + _REDACTED, False
    return body, False


def _shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    length = len(value)
    counts: dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    return -sum((count / length) * math.log2(count / length) for count in counts.values())


def _is_local_or_placeholder_host(host: str) -> bool:
    normalized = host.strip().rstrip(".").casefold()
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    if normalized in {"localhost", "127.0.0.1", "0.0.0.0", "::1", "::"} or normalized.startswith("127."):
        return True
    if any(normalized.endswith(suffix) for suffix in _LOCAL_HOST_SUFFIXES):
        return True
    return bool(_LOCAL_CONTAINER_HOST_RE.fullmatch(normalized))


def _is_placeholder_secret_part(value: str) -> bool:
    stripped = value.strip()
    if not stripped:
        return True
    if stripped.casefold() in {"[redacted]", "redacted"}:
        return True
    return bool(_PLACEHOLDER_LITERAL.fullmatch(stripped))


def _is_high_entropy_url_secret(userinfo: str) -> bool:
    if BARE_SECRET_TOKEN_RE.search(userinfo):
        return True
    secret = userinfo.split(":", 1)[1] if ":" in userinfo else userinfo
    if _is_placeholder_secret_part(secret):
        return False
    entropy = _shannon_entropy(secret)
    if len(secret) >= 24 and entropy >= 3.5:
        return True
    if len(secret) >= 16:
        classes = (
            any(ch.islower() for ch in secret)
            + any(ch.isupper() for ch in secret)
            + any(ch.isdigit() for ch in secret)
            + any(not ch.isalnum() for ch in secret)
        )
        if classes >= 3 and entropy >= 3.6:
            return True
    return False


def _is_sensitive_url_credential(match: re.Match[str]) -> bool:
    userinfo = match.group("userinfo")
    host = match.group("host")
    secret = userinfo.split(":", 1)[1] if ":" in userinfo else userinfo
    if _is_placeholder_secret_part(secret):
        return False
    if _is_high_entropy_url_secret(userinfo):
        return True
    return not _is_local_or_placeholder_host(host)


def safe_context_text(text: str) -> str:
    """脱敏文本中的私钥、URL 凭据、令牌与密钥赋值，保持原有行边界不变。"""
    text = _PRIVATE_KEY.sub(
        lambda match: _REDACTED + "".join(char for char in match.group() if char in _LINE_BREAKS),
        text,
    )
    text = _URL_CREDENTIALS.sub(
        lambda match: (
            f"{match.group('scheme')}[REDACTED]@{match.group('host')}"
            if _is_sensitive_url_credential(match)
            else match.group(0)
        ),
        text,
    )
    text = BARE_SECRET_TOKEN_RE.sub(_REDACTED, text)
    result = []
    continuation_indent = None
    continuation_first = False
    for line in text.splitlines(keepends=True):
        body = line.rstrip(_LINE_BREAKS)
        ending = line[len(body):]
        indent = len(body) - len(body.lstrip(" \t"))
        if continuation_indent is not None:
            if body.strip() and indent <= continuation_indent and not continuation_first:
                continuation_indent = None
            else:
                result.append((body[:indent] + _REDACTED if body.strip() else body) + ending)
                if body.strip():
                    continuation_first = False
                    if indent <= continuation_indent:
                        continuation_indent = None
                continue
        redacted_body, starts_block = _redact_assignment_line(body)
        if starts_block:
            continuation_indent = indent
            continuation_first = True
        result.append(redacted_body + ending)
    return "".join(result)


def safe_context_value(value):
    """递归对嵌套数据结构中的字符串字段执行文本脱敏。"""
    if isinstance(value, str):
        return safe_context_text(value)
    if isinstance(value, dict):
        return {key: safe_context_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe_context_value(item) for item in value]
    return value


def has_high_entropy_secret(text: str) -> bool:
    """检测私钥头、公网或高熵 URL 凭据及平台 Token，不误报本地占位连接串。"""
    if _PRIVATE_KEY.search(text) or BARE_SECRET_TOKEN_RE.search(text):
        return True
    return any(_is_sensitive_url_credential(match) for match in _URL_CREDENTIALS.finditer(text))


def secret_context_path(path: str) -> bool:
    """判断路径是否指向敏感凭据、私钥或真实环境变量文件。"""
    parts = path.casefold().split("/")
    leaf = parts[-1] if parts else ""
    for part in parts:
        if part in _ENV_TEMPLATES:
            continue
        if (
            part == ".env"
            or part.startswith(".env.")
            or part in {".ssh", ".gnupg", ".aws", ".kube", ".docker", ".netrc", ".npmrc", ".pypirc", ".git-credentials"}
            or part.startswith(("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"))
            or part.endswith((".pem", ".key", ".p12", ".pfx", ".ppk", ".der", ".jks", ".keystore", ".keytab"))
        ):
            return True
    if leaf.endswith(_SOURCE_CODE_EXTENSIONS):
        return False
    if leaf in {"credentials.json", "secrets.json", "secrets.yaml", "secrets.yml", "secrets.toml"}:
        return True
    if leaf.endswith(_SECRET_CONFIG_EXTENSIONS) and _SECRET_CONFIG_FILE_RE.search(leaf):
        return True
    return False
