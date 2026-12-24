"""通用开发环境语言探测、依赖缓存路径与基础规则。"""

from __future__ import annotations

PROFILE_CONTAINER = "container-dev-r1"
PROFILE_COMPOSE = "compose-dev-r1"
SUPPORTED_PROFILES = frozenset({PROFILE_CONTAINER, PROFILE_COMPOSE})
GENERIC_DEV_SERVICE = "dev"

LANGUAGE_DETECTION_RULES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("go.mod",), "go", "golang:1.23"),
    (("Cargo.toml",), "rust", "rust:1.83"),
    (("package.json",), "node", "node:22"),
    (("pyproject.toml", "requirements.txt", "setup.py", "Pipfile"), "python", "python:3.12"),
    (("pom.xml", "build.gradle", "build.gradle.kts"), "java", "eclipse-temurin:21"),
    (("composer.json",), "php", "php:8.3-cli"),
    (("Gemfile",), "ruby", "ruby:3.3"),
)
DEFAULT_ECOSYSTEM = "generic"
DEFAULT_DEV_IMAGE = "alpine:3.20"

LOCKFILE_ECOSYSTEMS: dict[str, str] = {
    "uv.lock": "python",
    "poetry.lock": "python",
    "requirements.txt": "python",
    "package-lock.json": "node",
    "pnpm-lock.yaml": "node",
    "yarn.lock": "node",
    "bun.lockb": "node",
    "bun.lock": "node",
    "go.sum": "go",
    "Cargo.lock": "rust",
    "gradle.lockfile": "java",
    "composer.lock": "php",
    "Gemfile.lock": "ruby",
}

ECOSYSTEM_CACHE_CONFIG: dict[str, tuple[str, str, dict[str, str]]] = {
    "python": ("uv", "/cache/uv", {"UV_CACHE_DIR": "/cache/uv", "PIP_CACHE_DIR": "/cache/uv/pip"}),
    "uv": ("uv", "/cache/uv", {"UV_CACHE_DIR": "/cache/uv", "PIP_CACHE_DIR": "/cache/uv/pip"}),
    "pip": ("uv", "/cache/uv", {"UV_CACHE_DIR": "/cache/uv", "PIP_CACHE_DIR": "/cache/uv/pip"}),
    "node": (
        "npm",
        "/cache/npm",
        {
            "npm_config_cache": "/cache/npm",
            "PNPM_STORE_DIR": "/cache/npm/pnpm",
            "YARN_CACHE_FOLDER": "/cache/npm/yarn",
        },
    ),
    "npm": ("npm", "/cache/npm", {"npm_config_cache": "/cache/npm"}),
    "pnpm": ("npm", "/cache/npm", {"PNPM_STORE_DIR": "/cache/npm/pnpm", "npm_config_cache": "/cache/npm"}),
    "yarn": ("npm", "/cache/npm", {"YARN_CACHE_FOLDER": "/cache/npm/yarn", "npm_config_cache": "/cache/npm"}),
    "bun": ("npm", "/cache/npm", {"BUN_INSTALL_CACHE_DIR": "/cache/npm/bun"}),
    "go": ("gomod", "/cache/gomod", {"GOMODCACHE": "/cache/gomod", "GOCACHE": "/cache/gomod/gocache"}),
    "rust": ("cargo", "/cache/cargo", {"CARGO_HOME": "/cache/cargo"}),
    "cargo": ("cargo", "/cache/cargo", {"CARGO_HOME": "/cache/cargo"}),
    "java": ("maven", "/cache/maven", {"MAVEN_CONFIG": "/cache/maven", "GRADLE_USER_HOME": "/cache/maven/gradle"}),
    "maven": ("maven", "/cache/maven", {"MAVEN_CONFIG": "/cache/maven"}),
    "gradle": ("maven", "/cache/maven", {"GRADLE_USER_HOME": "/cache/maven/gradle"}),
    "php": ("composer", "/cache/composer", {"COMPOSER_CACHE_DIR": "/cache/composer"}),
    "ruby": ("bundler", "/cache/bundler", {"BUNDLE_PATH": "/cache/bundler"}),
    "dotnet": ("nuget", "/cache/nuget", {"NUGET_PACKAGES": "/cache/nuget"}),
    "generic": ("generic", "/cache/generic", {}),
}


def cache_config_for_ecosystem(ecosystem: str) -> tuple[str, str, dict[str, str]]:
    return ECOSYSTEM_CACHE_CONFIG.get(ecosystem.lower(), ECOSYSTEM_CACHE_CONFIG["generic"])
