"""运维模块拥有探测、漂移、故障与通知数据。"""

from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, ForeignKey, String, Table, UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

probe_policies = Table("probe_policies", metadata,
    Column("policy_id", String(160), primary_key=True),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("source", String(24), nullable=False),
    Column("revision", BigInteger, nullable=False),
    Column("settings_json", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
           deferrable=True, initially="DEFERRED"), nullable=False),
    UniqueConstraint("binding_id", "source", "revision"),
)

probe_trials = Table("probe_trials", metadata,
    Column("trial_id", String(160), primary_key=True),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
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
    Column("change", String(24), nullable=False),
    Column("recipient_id", String(160), nullable=False),
    Column("status", String(24), nullable=False),
    Column("attempts", BigInteger, nullable=False, server_default="0"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("next_attempt_at", DateTime(timezone=True)),
    Column("delivered_at", DateTime(timezone=True)),
    Column("acknowledged_at", DateTime(timezone=True)),
    Column("acknowledged_by", String(160)),
    UniqueConstraint("incident_id", "change"),
)
