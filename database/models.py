"""Explicit registration of the current business tables, without service startup."""

from importlib import import_module

from sqlalchemy import MetaData

from database.metadata import metadata

TABLE_MODULES = (
    "database.tables", "database.commands", "modules.sync.tables", "modules.workflow.tables",
    "modules.identity.tables", "modules.projects.tables", "modules.collaboration.tables",
    "modules.collaboration.fact_tables",
    "modules.collaboration.message_tables",
    "modules.collaboration.proposal_tables",
    "modules.repositories.tables", "modules.projects.deployment_tables",
    "modules.workspaces.tables",
    "modules.sandboxes.development_tables", "modules.builds.tables", "modules.artifacts.tables", "modules.releases.tables",
    "modules.execution.tables",
    "modules.execution.operation_index",
    "modules.delivery.deployment_tables",
    "modules.delivery.secret_tables",
    "modules.delivery.remote_tables",
    "modules.builds.runner_tables",
    "modules.agent_runtime.tables",
    "modules.agent_runtime.billing_tables", "modules.agent_runtime.operation_tables",
    "modules.agent_runtime.model_config_tables",
    "modules.integration.tables",
    "modules.integration.actions_tables",
    "modules.workspaces.handoff_tables",
    "modules.integration.merge_tables",
    "modules.integration.human_test_tables",
    "modules.sandboxes.preview_access_tables",
    "modules.sandboxes.preview_environment_tables",
    "modules.operations.tables",
    "modules.operations.response_tables",
    "modules.operations.evidence_tables",
    "modules.operations.investigation_tables",
    "modules.operations.repair_tables",
    "modules.operations.priority_tables",
    "modules.operations.budget_tables",
    "modules.maintenance.tables",
)


def load_business_metadata() -> MetaData:
    """Load declarations only; no configuration, connections, DDL or migrations."""
    for module in TABLE_MODULES:
        import_module(module)
    return metadata
