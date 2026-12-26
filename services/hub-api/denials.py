"""Persist safe denial facts after the failed application transaction has ended."""

import logging

from database.uow import UnitOfWork
from modules.identity.audit import record_denial

_LOGGER = logging.getLogger("cloudhelm.hub_api")
_DEPLOYED_APP_PROXY_METHODS = ("get", "head", "post", "put", "patch", "delete", "options")
_ACTIONS = {
    "actions.overview": "resource.read", "actions.link": "resource.read",
    "actions.dispatch": "actions.dispatch", "actions.refresh": "resource.read",
    "operations.probes": "resource.read", "operations.save_probe": "project.manage",
    "operations.trial": "project.manage", "operations.policy": "resource.read",
    "operations.save_policy": "project.manage", "operations.incidents": "resource.read",
    "operations.incident": "resource.read", "operations.respond": "incident.respond",
    "operations.evidence": "resource.read", "operations.investigation": "resource.read",
    "operations.start_investigation": "incident.respond",
    "maintenance.restarts.list": "resource.read",
    "maintenance.restarts.get": "resource.read",
    "maintenance.restarts.create": "maintenance.request",
    "maintenance.restarts.quick_approve": "maintenance.approve",
    "maintenance.restarts.approve": "maintenance.approve",
    "maintenance.backups.list": "resource.read",
    "maintenance.backups.create": "maintenance.request",
    "maintenance.backups.approve": "maintenance.approve",
    "maintenance.backups.delete": "maintenance.request",
    "maintenance.restores.list": "resource.read",
    "maintenance.restores.create": "maintenance.request",
    "maintenance.restores.approve": "maintenance.approve",
    "operations.repair_source": "resource.read", "operations.repair": "resource.read",
    "operations.request_repair": "incident.request", "operations.repair_progress": "resource.read",
    "operations.priority": "resource.read", "operations.approve_priority": "incident.approve",
    "operations.budgets": "resource.read", "operations.request_budget": "incident.request",
    "operations.decide_budget": "incident.approve",
    "operations.project.list": "operation.query", "operations.project.query": "operation.query",
    "delivery.releases.list": "resource.read",
    "delivery.release.create": "project.manage", "delivery.release.query": "resource.read",
    "delivery.environment.create": "project.manage", "delivery.environment.query": "resource.read",
    "delivery.environment.config_preview": "resource.read",
    "delivery.environments.list": "resource.read",
    "delivery.configuration.create": "project.manage", "delivery.configuration.query": "resource.read",
    "delivery.plans.list": "resource.read",
    "delivery.plan.create": "project.manage", "delivery.plan.prepare": "project.manage",
    "delivery.plan.rollback": "project.manage", "delivery.plan.query": "resource.read",
    "delivery.plan.approve": "deployment.approve", "delivery.plan.preflight": "deployment.approve",
    "delivery.plan.readiness": "deployment.approve", "delivery.plan.closeout": "deployment.approve",
    "delivery.operation.query": "resource.read", "delivery.operation.cancel": "deployment.approve",
    "delivery.maintenance.list": "resource.read", "delivery.maintenance.query": "resource.read",
    "delivery.maintenance.approve": "project.manage",
    "delivery.plan.application": "resource.read",
    **{f"delivery.plan.application.{method}": "resource.read" for method in _DEPLOYED_APP_PROXY_METHODS},
    **{f"delivery.plan.application.path.{method}": "resource.read" for method in _DEPLOYED_APP_PROXY_METHODS},
    "delivery.targets.list": "resource.read",
    "delivery.targets.tunnel": "resource.read", "delivery.targets.tunnel_reconnect": "project.manage",
    "final_check": "operation.request", "release_check": "project.manage", "check_status": "operation.query",
    "releases.source_acceptance.create": "project.manage",
    "releases.source_acceptance.query": "resource.read",
    "releases.source_acceptance.revoke": "project.manage",
    "releases.validation.start": "project.manage",
    "releases.validation.list": "resource.read",
    "releases.validation.query": "resource.read",
    "releases.validation.revoke": "project.manage",
    "releases.list": "resource.read",
    "releases.create": "project.manage",
    "releases.query": "resource.read",
    "releases.validity": "resource.read",
    "releases.revoke": "project.manage",
    "releases.delivery.start": "project.manage",
    "identity.current": "auth.authenticate",
    "projects.list": "resource.read", "projects.get": "resource.read",
    "projects.deployment_requirements": "project.manage",
    "repositories.list": "resource.read", "repositories.import": "project.manage",
    "repositories.get": "resource.read", "repositories.fetch": "project.manage",
    "repositories.operation": "project.manage",
    "repositories.pushes.list": "resource.read", "repositories.pushes.create": "project.manage",
    "repositories.push_config.get": "resource.read", "repositories.push_config.update": "project.manage",
    "source_revisions.list": "resource.read", "source_revisions.get": "resource.read",
    "builds.request": "project.manage", "builds.list": "resource.read", "builds.query": "resource.read",
    "git_credentials.create": "project.manage", "git_credentials.list": "resource.read",
    "git_credentials.revoke": "project.manage",
    "analyze_deployment": "project.manage", "list_analyses": "project.manage", "get_analysis": "project.manage",
    "cancel_deployment_analysis": "project.manage",
    "adopt_deployment": "project.manage", "project_task": "task.command",
    "projects.roles": "project.manage", "projects.rename": "project.manage",
    "projects.grant_role": "project.manage", "projects.revoke_role": "project.manage",
    "tasks.create": "task.command", "tasks.start": "task.command",
    "tasks.pause": "task.command", "tasks.resume": "task.command",
    "tasks.revise_work_plan": "task.command", "tasks.expand_plan": "task.command",
    "tasks.consolidate_plan": "task.command", "tasks.set_work_plan": "task.command",
    "tasks.transfer_path": "task.command",
    "tasks.compose_candidates": "task.command",
    "tasks.complete": "task.command", "tasks.accept_work_item": "task.command", "tasks.cancel": "task.cancel",
    "tasks.reconcile": "operation.reconcile", "tasks.query": "resource.read",
    "tasks.report": "resource.read",
    "resources.list": "resource.read", "resources.query": "resource.read",
    "resources.reserve": "operation.request",
}


def store_identity_denial(request, error) -> None:
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is None:
        return
    actor = getattr(request.state, "actor", None)
    request_id = getattr(request.state, "request_id", "unassigned")
    route_name = getattr(request.scope.get("route"), "name", "")
    try:
        with UnitOfWork(runtime.pools.control) as uow:
            record_denial(
                uow, error=error, actor=actor,
                audit_session_id=actor.audit_session_id if actor else f"http-{request_id}",
                action=_ACTIONS.get(route_name, "auth.authenticate"),
            )
    except Exception:
        _LOGGER.error("identity_audit_unavailable request_id=%s", request_id)
