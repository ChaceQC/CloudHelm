"""Public HTTP boundary projections, distinct from internal authorization objects."""

from typing import Literal

from pydantic import Field

from packages.contracts.common.primitives import Contract, Identifier

API_SCHEMA_REVISION = "hub-api-r40"


class ApiErrorResponse(Contract):
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    message: str | None = Field(default=None, max_length=256)
    hint: str | None = Field(default=None, max_length=512)
    blocking_object_ids: tuple[Identifier, ...] = Field(default=(), max_length=128)


class Liveness(Contract):
    status: Literal["alive"] = "alive"
