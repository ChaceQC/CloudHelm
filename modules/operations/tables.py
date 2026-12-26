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

probe_samples = Table("probe_samples", metadata,
    Column("policy_id", String(160), ForeignKey("cloudhelm.probe_policies.policy_id"), primary_key=True),
    Column("sequence", BigInteger, primary_key=True),
    Column("executor_instance", String(160)),
    Column("generation", BigInteger),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column("received_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("result_json", JSONB, nullable=False),
    Column("passed", Boolean, nullable=False),
)

drift_records = Table("drift_records", metadata,
    Column("drift_id", String(160), primary_key=True),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("observation_id", String(160), ForeignKey("cloudhelm.delivery_target_observations.observation_id"), nullable=False),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column("value_json", JSONB, nullable=False),
)

incidents = Table("incidents", metadata,
    Column("incident_id", String(160), primary_key=True),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("group_key", String(160), nullable=False),
    Column("status", String(24), nullable=False),
    Column("opened_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("value_json", JSONB, nullable=False),
)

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
    UniqueConstraint("incident_id", "change", "channel_id", name="uq_notification_outbox_incident_change_channel"),
)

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
