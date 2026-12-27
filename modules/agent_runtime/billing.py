"""Per-request supplier observations and versioned custom/snapshot price calculations."""

from decimal import Decimal, ROUND_CEILING, localcontext

from pydantic import TypeAdapter
from sqlalchemy import case, func, insert, select

from database.uow import UnitOfWork
from modules.tasks.command_support import lock_task_access
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import tasks
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.projects.deployment_tables import deployment_analyses
from modules.workflow.hooks import require_hook
from packages.contracts.agent.model_configs import (
    CustomModelPricing,
    CustomModelSpec,
    normalize_pricing_service_tier,
)
from packages.contracts.agent.model_usage import ModelUsageResult, ModelUsageScope, SafeIdentifier
from .billing_tables import agent_model_request_results
from .model_config_store import effective_request_options, load_binding_for_policy
from .tables import agent_model_requests, agent_runs, agent_sessions

_EVIDENCE_REF = TypeAdapter(SafeIdentifier)
_COST_UNIT = Decimal("1e-12")


def _latest(column):
    return (select(column).where(
        agent_model_request_results.c.request_record_id == agent_model_requests.c.request_record_id,
    ).order_by(agent_model_request_results.c.revision.desc()).limit(1)
        .correlate(agent_model_requests).scalar_subquery())


def model_request_cost(budget_currency: str = "USD"):
    """Known cost, or the reservation plus any larger known bill in the Task currency."""
    currency = _latest(agent_model_request_results.c.billed_currency)
    billed = func.coalesce(case((currency == budget_currency, _latest(
        agent_model_request_results.c.billed_amount))), 0)
    calculated = _latest(agent_model_request_results.c.calculated_cost)
    return case((calculated.is_(None), func.greatest(agent_model_requests.c.reserved_cost, billed)),
                else_=func.greatest(calculated, billed))


def model_request_unknown():
    """Usage/calculated cost still needs reconciliation, even if a bill is known."""
    return _latest(agent_model_request_results.c.calculated_cost).is_(None)


def model_request_bound_exceeded():
    return func.coalesce(_latest(agent_model_request_results.c.reservation_bound_exceeded), False)


def _reservation_multiplier(pricing: CustomModelPricing, requested_tier: str | None) -> Decimal | None:
    """Return conservative reservation multiplier for a model/tier, or None when unpriced."""
    multipliers = pricing.service_tier_multipliers
    if not multipliers:
        return Decimal("1")
    req_tier = normalize_pricing_service_tier(requested_tier)
    if req_tier is None:
        return Decimal(multipliers["standard"]) if "standard" in multipliers else None
    if req_tier == "auto":
        return max(Decimal(val) for val in multipliers.values())
    if req_tier in multipliers:
        return Decimal(multipliers[req_tier])
    return None


def _observed_multiplier(
    pricing: CustomModelPricing, observed_tier: str | None, requested_tier: str | None,
) -> Decimal | None:
    """Return exact billing multiplier for an observed response, or None when tier is unpriced."""
    multipliers = pricing.service_tier_multipliers
    if not multipliers:
        return Decimal("1")
    obs_tier = normalize_pricing_service_tier(observed_tier)
    if obs_tier is not None:
        return Decimal(multipliers[obs_tier]) if obs_tier in multipliers else None
    req_tier = normalize_pricing_service_tier(requested_tier)
    if pricing.missing_cache_policy == "strict" or req_tier == "auto":
        return None
    if req_tier is not None and req_tier in multipliers:
        return Decimal(multipliers[req_tier])
    if req_tier is None and "standard" in multipliers:
        return Decimal(multipliers["standard"])
    return None


def minimum_reservation(
    model_spec: CustomModelSpec,
    body_bytes: int,
    max_output_tokens: int,
    *,
    service_tier: str | None = None,
) -> Decimal | None:
    """Worst-case cost of one request, or None when the model or service tier is unpriced."""
    pricing = model_spec.pricing
    if pricing.basis == "free":
        return Decimal("0")
    if pricing.basis == "unpriced":
        return None
    multiplier = _reservation_multiplier(pricing, service_tier)
    if multiplier is None:
        return None
    # 自定义长上下文费率可能更低，比较两档总额后再按数据库精度向上取整。
    with localcontext(prec=48):
        maximum = Decimal(0)
        for tier in (pricing.short, pricing.long):
            if tier is None:
                continue
            rates = (tier.input_rate, tier.cached_input_rate, tier.cache_write_rate)
            input_rate = max(Decimal(rate) for rate in rates if rate is not None)
            amount = (body_bytes + 8192) * input_rate + max_output_tokens * Decimal(tier.output_rate)
            maximum = max(maximum, amount)
        return (maximum * multiplier / pricing.token_unit).quantize(_COST_UNIT, rounding=ROUND_CEILING)


def _is_no_charge_result(result: ModelUsageResult | None) -> bool:
    if result is None or result.no_charge_reason is None:
        return False
    return not _has_usage(result.usage) and not (result.billed_amount is not None and result.billed_amount > 0)


def _merge(old: ModelUsageResult | None, incoming: ModelUsageResult) -> ModelUsageResult:
    if old is None:
        return incoming
    old_has_usage = _has_usage(old.usage)
    inc_has_usage = _has_usage(incoming.usage)
    old_positive_bill = old.billed_amount is not None and old.billed_amount > 0
    inc_positive_bill = incoming.billed_amount is not None and incoming.billed_amount > 0
    if (old_has_usage or old_positive_bill) and incoming.no_charge_reason is not None:
        raise TaskBoundaryError("model_result_conflict")
    merged, addition = old.model_dump(), incoming.model_dump()
    if _is_no_charge_result(old) and (inc_has_usage or inc_positive_bill):
        # 后续对账补录真实用量或正数账单时，推翻此前的无用量免计费推定。
        merged["no_charge_reason"] = None
    for field, value in addition.items():
        if value is None:
            continue
        if field == "usage":
            if not any(count is not None for count in value.values()):
                continue
            if merged[field] is not None:
                for name, count in value.items():
                    if count is not None:
                        if merged[field][name] is not None and merged[field][name] != count:
                            raise TaskBoundaryError("model_result_conflict")
                        merged[field][name] = count
            else:
                merged[field] = value
        elif merged[field] is not None and merged[field] != value:
            raise TaskBoundaryError("model_result_conflict")
        else:
            merged[field] = value
    return ModelUsageResult.model_validate(merged)


def _model_matches(expected: str, observed: str | None, match_mode: str) -> bool:
    if match_mode == "any":
        return True
    if observed is None:
        return False
    if match_mode == "exact":
        return observed == expected
    return (observed == expected or observed.startswith(expected + "-")
            or observed.startswith(expected + ":") or observed.endswith("/" + expected))


def _has_usage(usage) -> bool:
    if usage is None:
        return False
    return any(
        value is not None
        for value in (
            usage.input_tokens,
            usage.cached_input_tokens,
            usage.cache_write_tokens,
            usage.output_tokens,
        )
    )


def _calculate_custom(
    result: ModelUsageResult, start: dict, model_spec: CustomModelSpec, *, requested_tier: str | None = None,
):
    """Calculate cost using the pinned model spec from the immutable config revision."""
    pricing = model_spec.pricing
    usage = result.usage
    if _is_no_charge_result(result):
        details = {
            "currency": start["context"]["budget_currency"],
            "pricing_basis": pricing.basis,
            "no_charge_reason": result.no_charge_reason,
            "amounts": {"uncached_input": "0", "cached_input": "0", "cache_write": "0", "output": "0"},
        }
        return details, Decimal("0")
    if pricing.basis == "unpriced":
        return None, None
    if pricing.basis == "free":
        if usage is None or usage.input_tokens is None:
            return None, None
        details = {
            "currency": start["context"]["budget_currency"],
            "pricing_basis": "free",
            "context_class": "short",
            "service_tier": result.service_tier,
            "amounts": {"uncached_input": "0", "cached_input": "0", "cache_write": "0", "output": "0"},
        }
        return details, Decimal("0")

    model = start["policy"]["model_name"]
    if (start["context"]["budget_currency"] != pricing.currency
            or not _model_matches(model, result.response_model, model_spec.response_model_match)
            or usage is None or usage.input_tokens is None):
        return None, None
    multiplier = _observed_multiplier(pricing, result.service_tier, requested_tier)
    if multiplier is None:
        return None, None
    if (usage.input_tokens > model_spec.context_window_tokens
            or (usage.output_tokens is not None and (
                usage.output_tokens > model_spec.max_output_tokens
                or usage.input_tokens + usage.output_tokens > model_spec.context_window_tokens))):
        return None, None

    if (pricing.long_context_threshold_tokens is not None and pricing.long is not None
            and usage.input_tokens > pricing.long_context_threshold_tokens):
        context_class, tier_rates = "long", pricing.long
    else:
        context_class, tier_rates = "short", pricing.short
    if tier_rates is None:
        return None, None

    unit = Decimal(pricing.token_unit)
    if pricing.missing_cache_policy == "strict":
        uncached = None
        if usage.cached_input_tokens is not None and usage.cache_write_tokens is not None:
            uncached = usage.input_tokens - usage.cached_input_tokens - usage.cache_write_tokens
            if uncached < 0:
                return None, None
        cached_rate = Decimal(tier_rates.cached_input_rate) if tier_rates.cached_input_rate is not None else None
        write_rate = Decimal(tier_rates.cache_write_rate) if tier_rates.cache_write_rate is not None else None
        amounts = {
            "uncached_input": (Decimal(uncached) * Decimal(tier_rates.input_rate) * multiplier / unit) if uncached is not None else None,
            "cached_input": (Decimal(usage.cached_input_tokens) * cached_rate * multiplier / unit)
            if usage.cached_input_tokens is not None and cached_rate is not None else None,
            "cache_write": (Decimal(usage.cache_write_tokens) * write_rate * multiplier / unit)
            if usage.cache_write_tokens is not None and write_rate is not None else None,
            "output": (Decimal(usage.output_tokens) * Decimal(tier_rates.output_rate) * multiplier / unit)
            if usage.output_tokens is not None else None,
        }
    else:
        cached_count = (usage.cached_input_tokens
                        if usage.cached_input_tokens is not None and tier_rates.cached_input_rate is not None else 0)
        write_count = (usage.cache_write_tokens
                       if usage.cache_write_tokens is not None and tier_rates.cache_write_rate is not None else 0)
        uncached = usage.input_tokens - cached_count - write_count
        if uncached < 0:
            return None, None
        amounts = {
            "uncached_input": Decimal(uncached) * Decimal(tier_rates.input_rate) * multiplier / unit,
            "cached_input": (Decimal(cached_count) * Decimal(tier_rates.cached_input_rate) * multiplier / unit)
            if cached_count and tier_rates.cached_input_rate is not None else Decimal("0"),
            "cache_write": (Decimal(write_count) * Decimal(tier_rates.cache_write_rate) * multiplier / unit)
            if write_count and tier_rates.cache_write_rate is not None else Decimal("0"),
            "output": (Decimal(usage.output_tokens) * Decimal(tier_rates.output_rate) * multiplier / unit)
            if usage.output_tokens is not None else None,
        }

    details = {
        "currency": pricing.currency,
        "pricing_basis": pricing.basis,
        "missing_cache_policy": pricing.missing_cache_policy,
        "context_class": context_class,
        "service_tier": result.service_tier,
        "service_tier_multiplier": str(multiplier),
        "other_charges": "0",
        "other_charges_basis": "custom_function_tools_only",
        "amounts": {name: str(amount) if amount is not None else None for name, amount in amounts.items()},
    }
    total = sum(amounts.values(), Decimal(0)) if all(value is not None for value in amounts.values()) else None
    return details, total


def _lock_billing_owner(uow, source, actor, scope):
    """结算和请求预留锁同一行。迟到的用量只记在原请求上，人工补录另查当前权限。"""
    if scope is not None and any(source[key] != getattr(scope, key) for key in (
        "task_id", "analysis_id", "incident_id", "session_id", "run_id",
    )):
        raise TaskBoundaryError("model_reconciliation_scope_mismatch")
    if source["task_id"]:
        if scope is None:
            return uow.connection.execute(select(tasks.c.project_id).where(
                tasks.c.task_id == source["task_id"]).with_for_update()).scalar_one()
        task, authorization = lock_task_access(uow, actor, scope.task_id, "task.command")
        if (scope.control_revision != task["control_revision"]
                or scope.input_validity_revision != task["input_validity_revision"]):
            raise TaskBoundaryError("model_reconciliation_scope_stale")
        project_id = task["project_id"]
    else:
        project_id = source["start_json"]["context"]["project_id"]
        if source["analysis_id"]:
            action = "project.manage"
        else:
            action = "incident.respond"
        if scope is not None:
            resource = AuthoritativeResource(project_id, "project", project_id)
            authorization = authorize_current(uow, actor, resource, action)
        if source["analysis_id"]:
            owner = deployment_analyses.c
            uow.connection.execute(select(owner.project_id).where(
                owner.analysis_id == source["analysis_id"], owner.project_id == project_id,
            ).with_for_update()).scalar_one()
        else:
            require_hook("operations.lock_investigation_for_billing")(
                uow.connection, source["incident_id"], project_id,
            )
    if scope is not None and scope.permission_revision != authorization.envelope.permission_revision:
        raise TaskBoundaryError("model_reconciliation_scope_stale")
    return project_id


class RuntimeBilling:
    def __init__(self, engine):
        self.engine = engine

    async def record(self, request_record_id: str, result: ModelUsageResult | dict) -> None:
        """Record a response to an already admitted HTTP attempt; never send a request."""
        self._store(request_record_id, ModelUsageResult.model_validate(result))

    async def reconcile(self, request_record_id: str, result: ModelUsageResult | dict, *,
                        actor, scope: ModelUsageScope | dict, evidence_ref: str) -> None:
        """Add late evidence under current authorization, including after cancellation."""
        self._store(_EVIDENCE_REF.validate_python(request_record_id), ModelUsageResult.model_validate(result), actor=actor,
                    scope=ModelUsageScope.model_validate(scope),
                    evidence_ref=_EVIDENCE_REF.validate_python(evidence_ref))

    def _store(self, request_record_id, incoming, *, actor=None, scope=None, evidence_ref=None):
        with UnitOfWork(self.engine) as uow:
            connection = uow.connection
            source = connection.execute(select(
                agent_sessions.c.task_id, agent_sessions.c.analysis_id, agent_sessions.c.incident_id,
                agent_sessions.c.session_id, agent_runs.c.run_id, agent_runs.c.start_json,
                agent_model_requests.c.reserved_cost,
            ).select_from(agent_model_requests.join(agent_runs).join(agent_sessions)).where(
                agent_model_requests.c.request_record_id == request_record_id)).mappings().one_or_none()
            if source is None:
                raise TaskBoundaryError("model_request_not_found")
            project_id = _lock_billing_owner(uow, source, actor, scope)
            previous = connection.execute(select(agent_model_request_results).where(
                agent_model_request_results.c.request_record_id == request_record_id,
            ).order_by(agent_model_request_results.c.revision.desc()).limit(1)).mappings().one_or_none()
            previous_revision = previous["price_revision"] if previous else None
            if (previous and evidence_ref is not None and previous["reconciliation_evidence_ref"] is not None
                    and previous["reconciliation_evidence_ref"] != evidence_ref):
                raise TaskBoundaryError("model_reconciliation_evidence_conflict")
            old = ModelUsageResult.model_validate(previous["result_json"]) if previous else None
            merged = _merge(old, incoming)
            if previous and scope is None and merged != old:
                raise TaskBoundaryError("model_reconciliation_required")
            if (previous and merged == old and
                    (evidence_ref is None or evidence_ref == previous["reconciliation_evidence_ref"])):
                return

            binding = load_binding_for_policy(
                connection, source["start_json"]["policy"], project_id=project_id,
            )
            if previous_revision not in (None, binding.price_revision):
                raise TaskBoundaryError("model_price_revision_mismatch")
            price_revision = binding.price_revision
            eff_opts = effective_request_options(binding, source["start_json"]["policy"])
            details, calculated = _calculate_custom(
                merged, source["start_json"], binding.model, requested_tier=eff_opts.service_tier,
            )
            reserved = source["reserved_cost"]
            if reserved and calculated is not None:
                calculated = calculated.quantize(_COST_UNIT, rounding=ROUND_CEILING)
            previous_was_no_charge = _is_no_charge_result(old)
            if (previous and previous["calculated_cost"] is not None
                    and previous["calculated_cost"] != calculated
                    and not previous_was_no_charge):
                raise TaskBoundaryError("model_result_conflict")
            exceeded = reserved > 0 and (
                (calculated is not None and calculated > reserved)
                or (merged.billed_currency == source["start_json"]["context"]["budget_currency"]
                    and merged.billed_amount > reserved)
            )
            connection.execute(insert(agent_model_request_results).values(
                request_record_id=request_record_id, revision=previous["revision"] + 1 if previous else 1,
                result_json=merged.model_dump(mode="json"), price_revision=price_revision,
                calculation_json=details, calculated_cost=calculated, billed_amount=merged.billed_amount,
                billed_currency=merged.billed_currency, reservation_bound_exceeded=exceeded,
                reconciliation_evidence_ref=evidence_ref or (previous["reconciliation_evidence_ref"] if previous else None),
            ))
