"""Read-side resolution of versioned global/project model configs and presets.

Project-scoped configurations always take precedence over global configurations
when selecting the effective default, while cross-project access is forbidden.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection

from modules.collaboration.errors import TaskBoundaryError
from packages.contracts.agent.model_configs import (
    ApiProtocol,
    AuthMode,
    CustomModelSpec,
    EffectiveModelSelection,
    ModelConfigCatalogView,
    ModelConfigView,
    ModelRequestOptions,
)
from .model_config_presets import official_model_presets
from .model_config_tables import model_config_defaults, model_config_revisions, model_config_secrets
from .model_secrets import decrypt_api_key, secret_store_configured


@dataclass(frozen=True, slots=True)
class ResolvedModelBinding:
    config_id: str
    config_revision: str
    scope_kind: str
    project_id: str | None
    api_protocol: ApiProtocol
    base_url: str
    auth_mode: AuthMode
    secret_version_id: str | None
    request_options: ModelRequestOptions
    model: CustomModelSpec
    price_revision: str


def resolve_effective_run_options(
    binding: ResolvedModelBinding,
    *,
    reasoning_effort: str | None = None,
    service_tier: str | None = None,
) -> tuple[str | None, str | None]:
    """Resolve effective reasoning_effort and service_tier (explicit > model > config)."""
    effective_effort = (
        reasoning_effort
        if reasoning_effort is not None
        else (
            binding.model.default_reasoning_effort
            if binding.model.default_reasoning_effort is not None
            else binding.request_options.reasoning_effort
        )
    )
    effective_tier = (
        service_tier
        if service_tier is not None
        else (
            binding.model.default_service_tier
            if binding.model.default_service_tier is not None
            else binding.request_options.service_tier
        )
    )
    return effective_effort, effective_tier


def effective_request_options(binding: ResolvedModelBinding, policy: Any = None) -> ModelRequestOptions:
    """Combine binding defaults with immutable RunPolicy overrides for outbound dispatch."""
    policy_effort = None
    policy_tier = None
    if policy is not None:
        if isinstance(policy, dict):
            policy_effort = policy.get("reasoning_effort")
            policy_tier = policy.get("service_tier")
        else:
            policy_effort = getattr(policy, "reasoning_effort", None)
            policy_tier = getattr(policy, "service_tier", None)
    eff_effort, eff_tier = resolve_effective_run_options(
        binding, reasoning_effort=policy_effort, service_tier=policy_tier,
    )
    return binding.request_options.model_copy(update={
        "reasoning_effort": eff_effort,
        "service_tier": eff_tier,
    })


def scope_key_for(project_id: str | None) -> str:
    return "global" if project_id is None else f"project:{project_id}"


def make_price_revision(config_id: str, revision: int) -> str:
    candidate = f"custom:{config_id}:r{revision}"
    if len(candidate) <= 80:
        return candidate
    digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:12]
    prefix = config_id[:44]
    return f"custom:{prefix}:{digest}:r{revision}"[:80]


def _parse_models(models_json: Any) -> tuple[CustomModelSpec, ...]:
    return tuple(CustomModelSpec.model_validate(item) for item in models_json)


def _row_to_view(
    row: dict[str, Any],
    *,
    key_hint: str | None,
    has_active_secret: bool,
    is_scope_default: bool,
) -> ModelConfigView:
    auth_mode = row["auth_mode"]
    return ModelConfigView(
        config_id=row["config_id"],
        revision=row["revision"],
        scope_kind=row["scope_kind"],
        project_id=row["project_id"],
        display_name=row["display_name"],
        api_protocol=row["api_protocol"],
        base_url=row["base_url"],
        auth_mode=auth_mode,
        has_secret=has_active_secret if auth_mode == "secret_store" else False,
        secret_version_id=row["secret_version_id"],
        key_hint=key_hint if auth_mode == "secret_store" else None,
        request_options=ModelRequestOptions.model_validate(row["request_options_json"] or {}),
        models=_parse_models(row["models_json"]),
        default_model_name=row["default_model_name"],
        price_revision=row["price_revision"],
        enabled=row["enabled"],
        is_scope_default=is_scope_default,
        is_effective_default=False,
        created_at=row["created_at"],
    )


def _load_secret_metadata(connection: Connection, secret_ids: list[str]) -> dict[str, tuple[str, bool]]:
    if not secret_ids:
        return {}
    s = model_config_secrets.c
    rows = connection.execute(select(s.secret_version_id, s.key_hint, s.status).where(
        s.secret_version_id.in_(secret_ids),
    )).mappings().all()
    return {row["secret_version_id"]: (row["key_hint"], row["status"] == "active") for row in rows}


def _latest_scope_rows(connection: Connection, *, scope_kind: str, project_id: str | None) -> list[dict[str, Any]]:
    r = model_config_revisions.c
    scope_filter = (
        and_(r.scope_kind == "global", r.project_id.is_(None))
        if scope_kind == "global"
        else and_(r.scope_kind == "project", r.project_id == project_id)
    )
    latest = select(
        r.config_id, func.max(r.revision).label("max_revision"),
    ).where(scope_filter).group_by(r.config_id).subquery()
    rows = connection.execute(
        select(model_config_revisions).join(
            latest,
            and_(r.config_id == latest.c.config_id, r.revision == latest.c.max_revision),
        ).where(r.deleted_at.is_(None)).order_by(r.created_at.desc(), r.config_id.asc()).limit(64)
    ).mappings().all()
    return [dict(row) for row in rows]


def _default_config_id(connection: Connection, scope_key: str) -> str | None:
    return connection.scalar(select(model_config_defaults.c.config_id).where(
        model_config_defaults.c.scope_key == scope_key,
    ))


def _binding_from_row(row: dict[str, Any], model_name: str | None = None) -> ResolvedModelBinding:
    models = _parse_models(row["models_json"])
    target_name = model_name or row["default_model_name"]
    matched = next((item for item in models if item.model_id == target_name), None)
    if matched is None:
        raise TaskBoundaryError("agent_model_configuration_unsupported")
    return ResolvedModelBinding(
        config_id=row["config_id"],
        config_revision=str(row["revision"]),
        scope_kind=row["scope_kind"],
        project_id=row["project_id"],
        api_protocol=row["api_protocol"],
        base_url=row["base_url"],
        auth_mode=row["auth_mode"],
        secret_version_id=row["secret_version_id"],
        request_options=ModelRequestOptions.model_validate(row["request_options_json"] or {}),
        model=matched,
        price_revision=row["price_revision"],
    )


def _pick_effective_default(
    project_configs: list[ModelConfigView],
    global_configs: list[ModelConfigView],
) -> EffectiveModelSelection | None:
    enabled_project = [item for item in project_configs if item.enabled]
    for item in enabled_project:
        if item.is_scope_default:
            return EffectiveModelSelection(
                config_id=item.config_id, revision=item.revision, scope_kind="project",
                project_id=item.project_id, model_name=item.default_model_name,
                reason="project_explicit_default",
            )
    if enabled_project:
        first = enabled_project[0]
        return EffectiveModelSelection(
            config_id=first.config_id, revision=first.revision, scope_kind="project",
            project_id=first.project_id, model_name=first.default_model_name,
            reason="project_latest_enabled",
        )
    enabled_global = [item for item in global_configs if item.enabled]
    for item in enabled_global:
        if item.is_scope_default:
            return EffectiveModelSelection(
                config_id=item.config_id, revision=item.revision, scope_kind="global",
                project_id=None, model_name=item.default_model_name,
                reason="global_explicit_default",
            )
    if enabled_global:
        first = enabled_global[0]
        return EffectiveModelSelection(
            config_id=first.config_id, revision=first.revision, scope_kind="global",
            project_id=None, model_name=first.default_model_name,
            reason="global_latest_enabled",
        )
    return None


def read_catalog_in_uow(
    connection: Connection,
    *,
    project_id: str | None = None,
    can_manage_global: bool = False,
    can_manage_project: bool = False,
) -> ModelConfigCatalogView:
    global_rows = _latest_scope_rows(connection, scope_kind="global", project_id=None)
    project_rows = (
        _latest_scope_rows(connection, scope_kind="project", project_id=project_id)
        if project_id is not None else []
    )
    secret_ids = [
        row["secret_version_id"]
        for row in (*global_rows, *project_rows)
        if row["secret_version_id"] is not None
    ]
    secrets_meta = _load_secret_metadata(connection, secret_ids)
    global_default_id = _default_config_id(connection, "global")
    project_default_id = _default_config_id(connection, scope_key_for(project_id)) if project_id is not None else None

    global_views = [
        _row_to_view(
            row,
            key_hint=secrets_meta.get(row["secret_version_id"], (None, False))[0],
            has_active_secret=secrets_meta.get(row["secret_version_id"], (None, False))[1],
            is_scope_default=row["config_id"] == global_default_id,
        )
        for row in global_rows
    ]
    project_views = [
        _row_to_view(
            row,
            key_hint=secrets_meta.get(row["secret_version_id"], (None, False))[0],
            has_active_secret=secrets_meta.get(row["secret_version_id"], (None, False))[1],
            is_scope_default=row["config_id"] == project_default_id,
        )
        for row in project_rows
    ]
    effective = _pick_effective_default(project_views, global_views)

    def _mark(items: list[ModelConfigView]) -> tuple[ModelConfigView, ...]:
        return tuple(
            item.model_copy(update={"is_effective_default": bool(
                effective and effective.config_id == item.config_id
            )})
            for item in items
        )

    return ModelConfigCatalogView(
        project_id=project_id,
        can_manage_global=can_manage_global,
        can_manage_project=can_manage_project,
        secret_store_ready=secret_store_configured(),
        project_configs=_mark(project_views),
        global_configs=_mark(global_views),
        effective_default=effective,
        official_presets=official_model_presets(),
    )


def _assert_secret_active_if_needed(connection: Connection, row: dict[str, Any]) -> None:
    if row["auth_mode"] != "secret_store":
        return
    status = connection.scalar(select(model_config_secrets.c.status).where(
        model_config_secrets.c.secret_version_id == row["secret_version_id"],
    ))
    if status != "active":
        raise TaskBoundaryError("agent_model_secret_unavailable")


def resolve_selection_in_uow(
    connection: Connection,
    project_id: str,
    *,
    model_config_id: str | None = None,
    model_name: str | None = None,
) -> ResolvedModelBinding:
    """Resolve the exact database-stored configuration and model for a new Agent Session."""
    if model_config_id is not None:
        r = model_config_revisions.c
        row = connection.execute(
            select(model_config_revisions)
            .where(r.config_id == model_config_id)
            .order_by(r.revision.desc())
            .limit(1)
        ).mappings().one_or_none()
        if row is None or row["deleted_at"] is not None:
            raise TaskBoundaryError("agent_model_configuration_not_found", status_code=404)
        if not row["enabled"]:
            raise TaskBoundaryError("agent_model_configuration_disabled")
        if row["scope_kind"] == "project" and row["project_id"] != project_id:
            raise TaskBoundaryError("agent_model_configuration_unsupported")
        _assert_secret_active_if_needed(connection, dict(row))
        return _binding_from_row(dict(row), model_name=model_name)

    catalog = read_catalog_in_uow(connection, project_id=project_id)
    if model_name is not None:
        for group in (catalog.project_configs, catalog.global_configs):
            enabled_group = [cfg for cfg in group if cfg.enabled]
            ordered = sorted(enabled_group, key=lambda item: (not item.is_scope_default,))
            for cfg in ordered:
                if any(m.model_id == model_name for m in cfg.models):
                    return resolve_selection_in_uow(
                        connection, project_id, model_config_id=cfg.config_id, model_name=model_name,
                    )
        raise TaskBoundaryError("agent_model_configuration_unsupported")

    effective = catalog.effective_default
    if effective is None:
        raise TaskBoundaryError("agent_model_configuration_not_configured", status_code=422)
    return resolve_selection_in_uow(
        connection, project_id, model_config_id=effective.config_id, model_name=effective.model_name,
    )


def load_binding_for_policy(
    connection: Connection,
    policy: Any,
    *,
    project_id: str | None = None,
    require_enabled: bool = False,
) -> ResolvedModelBinding:
    """Load the exact immutable model revision pinned by a RunPolicy."""
    config_id = policy["model_config_id"] if isinstance(policy, dict) else policy.model_config_id
    config_revision = policy["model_config_revision"] if isinstance(policy, dict) else policy.model_config_revision
    model_name = policy["model_name"] if isinstance(policy, dict) else policy.model_name
    secret_ref = policy.get("secret_version_ref") if isinstance(policy, dict) else policy.secret_version_ref

    if not str(config_revision).isdigit():
        raise TaskBoundaryError("agent_model_configuration_unsupported")
    r = model_config_revisions.c
    row = connection.execute(select(model_config_revisions).where(
        r.config_id == config_id, r.revision == int(config_revision),
    )).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("agent_model_configuration_unsupported")
    if require_enabled and (row["deleted_at"] is not None or not row["enabled"]):
        raise TaskBoundaryError("agent_model_configuration_disabled")
    if project_id is not None and row["scope_kind"] == "project" and row["project_id"] != project_id:
        raise TaskBoundaryError("agent_model_configuration_unsupported")
    if secret_ref is not None:
        ref_id = secret_ref["object_id"] if isinstance(secret_ref, dict) else secret_ref.object_id
        ref_rev = secret_ref["revision"] if isinstance(secret_ref, dict) else secret_ref.revision
        if row["auth_mode"] == "secret_store" and (
            ref_id != row["config_id"] or ref_rev != row["secret_version_id"]
        ):
            raise TaskBoundaryError("agent_model_configuration_unsupported")
    return _binding_from_row(dict(row), model_name=model_name)


def resolve_worker_api_key(connection: Connection, binding: ResolvedModelBinding):
    """Resolve outbound API key exclusively inside the worker right before HTTP dispatch."""
    from pydantic import SecretStr

    if binding.auth_mode == "none":
        return SecretStr("cloudhelm-no-auth")
    if binding.auth_mode == "secret_store":
        if not binding.secret_version_id:
            raise TaskBoundaryError("agent_model_secret_unavailable")
        s = model_config_secrets.c
        row = connection.execute(select(model_config_secrets).where(
            s.secret_version_id == binding.secret_version_id,
        )).mappings().one_or_none()
        if (row is None or row["status"] != "active"
                or row["scope_kind"] != binding.scope_kind
                or row["project_id"] != binding.project_id
                or row["config_id"] != binding.config_id):
            raise TaskBoundaryError("agent_model_secret_unavailable")
        return decrypt_api_key(
            algorithm=row["algorithm"],
            nonce=bytes(row["nonce"]),
            ciphertext=bytes(row["ciphertext"]),
            tag=bytes(row["tag"]),
            scope_kind=row["scope_kind"],
            project_id=row["project_id"],
            config_id=row["config_id"],
            secret_version_id=row["secret_version_id"],
        )
    raise TaskBoundaryError("agent_model_configuration_unsupported")
