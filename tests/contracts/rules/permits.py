"""Permit time bounds, first acceptance and current gate checks."""

from pydantic import BaseModel, ValidationError

from packages.contracts.deployments.permits import (
    ONLINE_RATE_MARGIN_PPM,
    ONLINE_READ_ERROR_US,
    ONLINE_SAMPLE_ERROR_US,
    ONLINE_TIME_DOMAIN,
    PermitBinding,
    PermitGate,
    PlanStep,
    StepPermit,
    TimeMapping,
    accept_grant,
    check_start,
    time_bounds,
)

DIGEST = "sha256:" + "a" * 64


def _changed(model: BaseModel, **updates):
    return type(model).model_validate(model.model_dump() | updates)


def _reject(action, reason: str) -> None:
    try:
        action()
    except (ValueError, ValidationError) as error:
        if reason in str(error):
            return
        raise AssertionError(f"unexpected rejection: {reason}") from error
    raise AssertionError(f"missing rejection: {reason}")


def run_checks() -> dict[str, bool]:
    binding = PermitBinding(
        operation_id="op", plan_digest=DIGEST, step_id="step", input_digest=DIGEST,
        executor_instance="executor", hub_incarnation="hub", generation=1,
        environment_execution_id="execution", environment_config_revision_id="config",
        expected_environment_revision_id="state", control_revision=1, authorization_revision=1,
        predecessor_results_digest=DIGEST, actual_state_digest=DIGEST,
    )
    mapping = TimeMapping(
        time_epoch="epoch", mapping_id="sample", mapping_epoch="mapping", clock_continuity_id="clock",
        hub_incarnation="hub", executor_instance="executor", channel_binding_id="channel",
        sample_nonce="0" * 32, sent_mono_us=0, received_mono_us=100000,
        hub_sample_us=1000000, hub_sample_error_us=ONLINE_SAMPLE_ERROR_US,
        local_read_error_us=ONLINE_READ_ERROR_US, relative_rate_ppm=ONLINE_RATE_MARGIN_PPM,
    )
    grant = StepPermit(grant_id="grant", binding=binding, time_epoch="epoch",
                       channel_binding_id="channel", mapping_epoch="mapping", clock_continuity_id="clock",
                       issued_at=1000000, expires_at=31000000)
    gate = PermitGate(
        binding=binding, time_epoch="epoch", mapping_epoch="mapping", clock_continuity_id="clock",
        channel_binding_id="channel", now_mono_us=200000,
        authenticated=True, obtained_online=True, authorized=True,
        prerequisites_met=True, resources_reserved=True, step_known_unstarted=True,
        other_grants_closed=True, maintenance_active=False,
    )
    assert time_bounds(mapping, gate.now_mono_us) == (1099796, 1200407)
    assert grant.time_domain == mapping.time_domain == ONLINE_TIME_DOMAIN
    accepted = accept_grant(grant, mapping, gate)
    start_gate = _changed(gate, now_mono_us=300000)
    check_start(accepted, mapping, start_gate)
    _, expires_at = time_bounds(mapping, start_gate.now_mono_us)
    expiring = accept_grant(_changed(grant, expires_at=expires_at), mapping, gate)
    _reject(lambda: check_start(expiring, mapping, start_gate), "GRANT_TIME_WINDOW")
    _reject(lambda: check_start(accepted, mapping, _changed(gate, time_epoch="stale")), "TIME_BINDING_STALE")
    late = _changed(gate, now_mono_us=gate.now_mono_us + 5000000)
    _reject(lambda: check_start(accepted, mapping, late), "FIRST_ACCEPTANCE_WINDOW")

    _reject(lambda: _changed(grant, time_domain="hub-monotonic-us-v1"), "literal_error")
    _reject(lambda: _changed(mapping, time_domain="hub-monotonic-us-v1"), "literal_error")
    _reject(lambda: _changed(mapping, support_evidence_digest=DIGEST), "extra_forbidden")

    prepare_step = PlanStep(
        step_id="database_prepare",
        kind="database_prepare",
        input_ref="database_prepare",
        input_digest=DIGEST,
        preconditions_digest=DIGEST,
        postconditions_digest=DIGEST,
        max_runtime_seconds=180,
        stop_mode="database_transaction_boundary",
        result_query_ref="database_prepare",
    )
    assert prepare_step.kind == "database_prepare"
    _reject(lambda: _changed(prepare_step, max_runtime_seconds=181), "UNSUPPORTED_STEP_BOUNDARY")
    return {
        "conservative_clock_bounds_and_first_acceptance_window": True,
        "stale_time_epoch_closes_start": True,
        "expiry_equality_closes_start": True,
        "legacy_domain_and_proof_rejected": True,
        "database_prepare_step_boundary": True,
    }
