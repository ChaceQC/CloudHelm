"""仓储层 JSONB 路径访问与契约解码辅助。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy import BigInteger, Boolean

ModelT = TypeVar("ModelT", bound=BaseModel)


def json_path(column: Any, *path: str) -> Any:
    """按路径依次定位 JSONB 子节点，集中管理字段路径表达式。"""
    expr = column
    for key in path:
        expr = expr[key]
    return expr


def json_text(column: Any, *path: str) -> Any:
    """按路径读取 JSONB 文本值。"""
    return json_path(column, *path).astext


def json_int(column: Any, *path: str) -> Any:
    """按路径读取 JSONB 整数值。"""
    return json_text(column, *path).cast(BigInteger)


def json_bool(column: Any, *path: str) -> Any:
    """按路径读取 JSONB 布尔值。"""
    return json_text(column, *path).cast(Boolean)


def decode_model(
    model_cls: type[ModelT],
    payload: Mapping[str, Any] | Any,
    *,
    error_code: str = "stored_object_invalid",
) -> ModelT:
    """统一将持久化 JSON 解码为契约模型。"""
    try:
        return model_cls.model_validate(payload)
    except (ValidationError, ValueError, TypeError):
        raise ValueError(error_code) from None
