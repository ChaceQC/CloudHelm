"""Installation model settings and the worker-side provider binding.

The endpoint and key file are read by the worker only. The model name is a
non-secret setting shared with the API, which fixes it in each new Session.
Credentials never enter durable arguments.
"""

import os
import re
import stat
from dataclasses import dataclass

from pydantic import SecretStr

from modules.collaboration.errors import TaskBoundaryError

MODEL_CONFIG_ID = "default-responses"
MODEL_CONFIG_REVISION = "1"
DEFAULT_MODEL_NAME = "gpt-6-luna"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
MODEL_NAME_ENV = "CLOUDHELM_AGENT_MODEL_NAME"
BASE_URL_ENV = "CLOUDHELM_AGENT_MODEL_BASE_URL"
KEY_FILE_ENV = "CLOUDHELM_AGENT_MODEL_KEY_FILE"
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}")


def configured_model_name():
    """An unset name selects the default; a set but malformed name is rejected."""
    name = os.environ.get(MODEL_NAME_ENV, DEFAULT_MODEL_NAME)
    if _MODEL_NAME.fullmatch(name) is None:
        raise TaskBoundaryError("agent_model_configuration_invalid")
    return name


@dataclass(frozen=True, repr=False)
class RuntimeProvider:
    base_url: str
    key_file: str
    config_id: str = MODEL_CONFIG_ID
    config_revision: str = MODEL_CONFIG_REVISION
    model_name: str = DEFAULT_MODEL_NAME

    def check(self, policy):
        secret = policy.secret_version_ref
        if (policy.model_config_id != self.config_id or policy.model_config_revision != self.config_revision
                or policy.model_name != self.model_name or policy.max_output_tokens > 128000
                or secret is not None and (secret.object_id != self.config_id or secret.revision != self.config_revision)):
            raise TaskBoundaryError("agent_model_configuration_unsupported")

    def api_key(self):
        descriptor = os.open(self.key_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(descriptor, "r", encoding="utf-8") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_size > 4096):
                raise TaskBoundaryError("agent_credential_file_invalid")
            return SecretStr(source.read().strip())


def configured_provider():
    path = os.environ.get(KEY_FILE_ENV)
    if path is None:
        return None
    return RuntimeProvider(os.environ.get(BASE_URL_ENV, DEFAULT_BASE_URL), path,
                           model_name=configured_model_name())
