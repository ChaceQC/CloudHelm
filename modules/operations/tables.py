"""运维模块拥有探测、漂移、故障、可配置通知渠道与通知投递数据。"""

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index,
    LargeBinary, String, Table, UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

probe_policies = Table("probe_policies", metadata,
    Column("policy_id", String(160), primary_key=True),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("probe_key", String(160), nullable=False, server_default="default"),
    Column("source", String(24), nullable=False),
    Column("revision", BigInteger, nullable=False),
    Column("settings_json", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
           deferrable=True, initially="DEFERRED"), nullable=False),
    UniqueConstraint("binding_id", "probe_key", "revision", name="uq_probe_policies_binding_key_rev"),
)

probe_schedules = Table("probe_schedules", metadata,
    Column("policy_id", String(160), ForeignKey("cloudhelm.probe_policies.policy_id"), primary_key=True),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("probe_key", String(160), nullable=False),
    Column("source", String(24), nullable=False),
    Column("enabled", Boolean, nullable=False, server_default="true"),
    Column("interval_seconds", BigInteger, nullable=False),
    Column("executor_instance", String(160), nullable=True),
    Column("generation", BigInteger, nullable=True),
    Column("last_sequence", BigInteger, nullable=False, server_default="0"),
    Column("next_scheduled_at", DateTime(timezone=True), nullable=True),
    Column("inflight_sequence", BigInteger, nullable=True),
    Column("inflight_scheduled_at", DateTime(timezone=True), nullable=True),
    Column("inflight_expires_at", DateTime(timezone=True), nullable=True),
    Column("last_scheduled_at", DateTime(timezone=True), nullable=True),
    Column("last_observed_at", DateTime(timezone=True), nullable=True),
    Column("last_received_at", DateTime(timezone=True), nullable=True),
    Column("last_gap_at", DateTime(timezone=True), nullable=True),
    Column("last_gap_reason", String(64), nullable=True),
    Column("last_sampler_error", String(256), nullable=True),
    Column("consecutive_gaps", BigInteger, nullable=False, server_default="0"),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)
Index("ix_probe_schedules_due", probe_schedules.c.source, probe_schedules.c.enabled, probe_schedules.c.next_scheduled_at)
Index("ix_probe_schedules_binding_key", probe_schedules.c.binding_id, probe_schedules.c.probe_key)

probe_trials = Table("probe_trials", metadata,
    Column("trial_id", String(160), primary_key=True),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("probe_key", String(160), nullable=False, server_default="default"),
    Column("source", String(24), nullable=False),
    Column("settings_json", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("result_json", JSONB),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
           deferrable=True, initially="DEFERRED"), nullable=False),
)
Index("ix_probe_trials_binding", probe_trials.c.binding_id, probe_trials.c.source, probe_trials.c.created_at)

probe_samples = Table("probe_samples", metadata,
    Column("policy_id", String(160), ForeignKey("cloudhelm.probe_policies.policy_id"), primary_key=True),
    Column("sequence", BigInteger, primary_key=True),
    Column("executor_instance", String(160)),
    Column("generation", BigInteger),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column("received_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("result_json", JSONB, nullable=False),
    Column("passed", Boolean, nullable=False),
    Column("scheduled_at", DateTime(timezone=True), nullable=True),
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column("gap_before", Boolean, nullable=False, server_default="false"),
    Column("gap_reason", String(64), nullable=True),
    Column("sampler_error", String(256), nullable=True),
)
Index("ix_probe_samples_received_at", probe_samples.c.received_at)

drift_records = Table("drift_records", metadata,
    Column("drift_id", String(160), primary_key=True),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("observation_id", String(160), ForeignKey("cloudhelm.delivery_target_observations.observation_id"), nullable=False),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column("value_json", JSONB, nullable=False),
)
Index("ix_drift_records_binding", drift_records.c.binding_id, drift_records.c.observed_at)

incidents = Table("incidents", metadata,
    Column("incident_id", String(160), primary_key=True),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("group_key", String(160), nullable=False),
    Column("status", String(24), nullable=False),
    Column("opened_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("last_observed_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("previous_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), nullable=True),
    Column("acknowledged_at", DateTime(timezone=True), nullable=True),
    Column("acknowledged_by", String(160), nullable=True),
    Column("value_json", JSONB, nullable=False),
)
Index("ix_incidents_binding_group", incidents.c.binding_id, incidents.c.group_key, incidents.c.opened_at)
Index("ix_incidents_previous", incidents.c.previous_id)
Index("ix_incidents_project_page", incidents.c.project_id, incidents.c.updated_at, incidents.c.incident_id)

notification_channels = Table("notification_channels", metadata,
    Column("channel_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id")),
    Column("name", String(80), nullable=False),
    Column("channel_type", String(24), nullable=False),
    Column("config_json", JSONB, nullable=False),
    Column("secret_sha256", String(71)),
    Column("enabled", Boolean, nullable=False, server_default="true"),
    Column("created_by", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(
        "channel_type IN ('webhook', 'slack', 'feishu', 'dingtalk', 'wecom', 'email_smtp')",
        name="channel_type",
    ),
    CheckConstraint("secret_sha256 IS NULL OR secret_sha256 ~ '^sha256:[0-9a-f]{64}$'", name="secret_sha256"),
)
Index("ix_notification_channels_project_binding", notification_channels.c.project_id, notification_channels.c.binding_id)

notification_channel_secret_payloads = Table("notification_channel_secret_payloads", metadata,
    Column(
        "channel_id",
        String(160),
        ForeignKey("cloudhelm.notification_channels.channel_id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("ciphertext", LargeBinary, nullable=False),
    CheckConstraint("octet_length(ciphertext) BETWEEN 54 AND 16437", name="ciphertext_bounded"),
)

notification_policies = Table("notification_policies", metadata,
    Column("policy_id", String(160), primary_key=True),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("revision", BigInteger, nullable=False),
    Column("settings_json", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
           deferrable=True, initially="DEFERRED"), nullable=False),
    UniqueConstraint("binding_id", "revision"),
)

notification_outbox = Table("notification_outbox", metadata,
    Column("notification_id", String(160), primary_key=True),
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), nullable=False),
    Column("policy_id", String(160), ForeignKey("cloudhelm.notification_policies.policy_id"), nullable=False),
    Column("policy_revision", BigInteger, nullable=False, server_default="1"),
    Column("channel_id", String(160), nullable=False, server_default="default"),
    Column("change", String(24), nullable=False),
    Column("recipient_id", String(160), nullable=False),
    Column("status", String(24), nullable=False),
    Column("attempts", BigInteger, nullable=False, server_default="0"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("next_attempt_at", DateTime(timezone=True)),
    Column("delivered_at", DateTime(timezone=True)),
    Column("acknowledged_at", DateTime(timezone=True)),
    Column("acknowledged_by", String(160)),
    Column("suppression_reason", String(64), nullable=True),
    Column("silence_until", DateTime(timezone=True), nullable=True),
    Column("escalation_reason", String(64), nullable=True),
    Column("escalated_from_id", String(160), ForeignKey("cloudhelm.notification_outbox.notification_id"), nullable=True),
    Column("last_attempt_at", DateTime(timezone=True), nullable=True),
    Column("last_status_code", BigInteger, nullable=True),
    Column("last_detail", String(512), nullable=True),
    Column("message_detail", String(512), nullable=True),
    Column("channel_message_ref", String(256), nullable=True),
    Column("reconciliation_status", String(32), nullable=False, server_default="none"),
    Column("manual_resolved_by", String(160), nullable=True),
    Column("manual_resolved_at", DateTime(timezone=True), nullable=True),
    Column("manual_resolution_note", String(512), nullable=True),
    UniqueConstraint("incident_id", "change", "channel_id", name="uq_notification_outbox_incident_change_channel"),
    CheckConstraint(
        "suppression_reason IS NULL OR suppression_reason IN "
        "('silenced', 'cooldown', 'incident_recovered', 'incident_acknowledged', 'channel_disabled')",
        name="suppression_reason",
    ),
    CheckConstraint(
        "status <> 'suppressed' OR suppression_reason IS NOT NULL",
        name="suppressed_requires_reason",
    ),
)
Index("ix_notification_due", notification_outbox.c.next_attempt_at)

notification_attempts = Table("notification_attempts", metadata,
    Column("attempt_id", String(160), primary_key=True),
    Column(
        "notification_id",
        String(160),
        ForeignKey("cloudhelm.notification_outbox.notification_id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("attempt_no", BigInteger, nullable=False),
    Column("kind", String(24), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Column("outcome", String(32), nullable=False),
    Column("status_code", BigInteger, nullable=True),
    Column("detail", String(512), nullable=True),
    Column("external_ref", String(256), nullable=True),
    Column("actor_id", String(160), nullable=True),
    UniqueConstraint("notification_id", "attempt_no", name="uq_notification_attempts_no"),
)
Index("ix_notification_attempts_notification", notification_attempts.c.notification_id, notification_attempts.c.attempt_no)
Index("ix_notification_attempts_started_at", notification_attempts.c.started_at)

deployment_monitoring_observations = Table("deployment_monitoring_observations", metadata,
    Column("operation_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("delivery_id", String(160), ForeignKey("cloudhelm.project_deliveries.delivery_id")),
    Column("plan_id", String(160), ForeignKey("cloudhelm.deployment_plans.plan_id"), nullable=False),
    Column("release_id", String(160), ForeignKey("cloudhelm.releases.release_id"), nullable=False),
    Column("executor_instance", String(160), nullable=False),
    Column("generation", BigInteger, nullable=False),
    Column("confirmed_at", DateTime(timezone=True), nullable=False),
    Column("status", String(32), nullable=False),
    Column("reason_code", String(160)),
    Column("value_json", JSONB, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("passed_at", DateTime(timezone=True)),
    CheckConstraint("status IN ('pending_first_sample', 'passed', 'failed', 'gap')", name="status"),
    CheckConstraint("generation BETWEEN 1 AND 9007199254740991", name="generation"),
    CheckConstraint(
        "jsonb_typeof(value_json) = 'object' AND octet_length(value_json::text) <= 65536",
        name="bounded_payload",
    ),
)
Index(
    "ix_deployment_monitoring_observations_binding",
    deployment_monitoring_observations.c.binding_id,
    deployment_monitoring_observations.c.confirmed_at.desc(),
)
Index(
    "ix_deployment_monitoring_observations_delivery",
    deployment_monitoring_observations.c.delivery_id,
)
