"""Worker-only DBOS registration; parameters and checkpoints contain bounded facts."""

from datetime import datetime

from dbos import DBOS, WorkflowSerializationFormat

from .registration import WORKFLOW_NAME
from .wait_timeout import mark_reply_timeouts

_application = None
REPLY_TIMEOUT_WORKFLOW = "agent_runtime.reply_timeouts.v1"


@DBOS.step(name="agent_runtime.advance.apply.v1", retries_allowed=False)
def _advance(run_id: str):
    return _application.advance_session(run_id)


@DBOS.workflow(name=WORKFLOW_NAME, serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def advance_session(run_id: str):
    return _advance(run_id)


@DBOS.step(name="agent_runtime.reply_timeouts.apply.v1", retries_allowed=False)
def _mark_reply_timeouts() -> int:
    return mark_reply_timeouts(_application.engine)


@DBOS.workflow(name=REPLY_TIMEOUT_WORKFLOW, serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def reply_timeouts(scheduled_at: datetime, context) -> int:
    return _mark_reply_timeouts()


def register_agent_workflows(application):
    global _application
    _application = application
