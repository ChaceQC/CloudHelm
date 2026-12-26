"""开发会话通过当前 Run 收发消息，回复与等待唤醒共用一个事务。"""

from graphlib import CycleError, TopologicalSorter

from pydantic_ai.exceptions import CallDeferred
from sqlalchemy import select
from sqlalchemy.engine import Connection

from database.uow import UnitOfWork
from modules.collaboration import messages
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.message_tables import agent_messages
from modules.collaboration.tables import task_wait_conditions, tasks, work_items
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.tasks.messages import SendMessage
from .admission import current_run
from .operation_tables import agent_operation_waits


def check_reply_cycle(connection, task_id, question_id):
    """任务已加锁，检查加上本次提问后是否有人在等自己。"""
    wait, condition = agent_operation_waits.c, task_wait_conditions.c
    pending = select(wait.operation_id).join(task_wait_conditions).where(
        condition.task_id == task_id, condition.state == "waiting", wait.continuation_run_id.is_(None))
    message = agent_messages.c
    answered = select(message.correlation_id).where(message.task_id == task_id, message.kind == "answer")
    pairs = connection.execute(select(message.sender_session_id, message.recipient_session_id).where(
        message.task_id == task_id, message.kind == "question", message.message_id.not_in(answered),
        (message.message_id == question_id) | message.message_id.in_(pending)))
    graph = TopologicalSorter()
    for sender, recipient in pairs:
        graph.add(sender, recipient)
    try:
        graph.prepare()
    except CycleError as error:
        raise TaskBoundaryError("agent_wait_cycle", object_ids=tuple(error.args[1][:-1])) from None


def require_inbox_access(connection: Connection, request: RuntimeStartRequest, *, question_id: str | None = None) -> None:
    """读取收件箱和恢复等待时，都按任务当前的分工核对会话归属。"""
    incoming, spec = request.runtime_input, request.context.work_item_spec
    assignment = spec.assignment if spec else None
    if request.policy.role != "developer" or assignment is None or assignment.key == "integration":
        raise TaskBoundaryError("agent_message_participants_invalid")

    item = work_items.c
    current = select(item.work_item_id).join(tasks, tasks.c.task_id == item.task_id).where(
        item.task_id == incoming.task_id, item.declaration_id == tasks.c.declaration_id,
        item.work_item_id == request.context.work_item_id, item.owner_session_id == incoming.session_id,
        item.state.not_in(("accepted", "failed", "cancelled")),
        item.run_requirements_json["assignment"] == assignment.model_dump(mode="json"))
    if question_id is not None:
        question = agent_messages.c
        current = current.join(agent_messages, question.task_id == item.task_id).where(
            question.message_id == question_id, question.sender_session_id == incoming.session_id,
            question.plan_revision == assignment.plan_revision,
            question.contract_revision == assignment.contract_revision)
    if connection.scalar(current) is None:
        if question_id is not None:
            raise TaskBoundaryError("agent_question_not_found", status_code=404)
        raise TaskBoundaryError("agent_message_participants_invalid")


class InboxGateway:
    def __init__(self, engine, client, *, engineering_registration=None, preview_installation=None):
        self.engine, self.client = engine, client
        self.engineering_registration = engineering_registration
        self.preview_installation = preview_installation

    def send_message(self, run_id, query: SendMessage):
        from modules.collaboration.agent_waits import notify_operation_in_uow

        with UnitOfWork(self.engine) as uow:
            # 已经开始处理的回复在暂停期间也可以入库，续接仍需任务恢复。
            task, _, _, request, _ = current_run(uow, run_id, receiving_reply=query.reply_to is not None)
            message = messages.send_message_in_uow(uow, request, query)
            if message.kind == "answer" and task["state"] == "active":
                notify_operation_in_uow(uow, self.client, message.correlation_id,
                    engineering_registration=self.engineering_registration,
                    preview_installation=self.preview_installation)
            return message.model_dump(mode="json")

    def read_inbox(self, run_id):
        with UnitOfWork(self.engine) as uow:
            _, _, _, request, _ = current_run(uow, run_id)
            require_inbox_access(uow.connection, request)
            incoming = request.runtime_input
            inbox = messages.read_inbox(uow.connection, incoming.task_id, incoming.session_id, deliver=True)
            return [message.model_dump(mode="json") for message in inbox]

    def mark_processed(self, run_id, message_id: str):
        with UnitOfWork(self.engine) as uow:
            _, _, _, request, _ = current_run(uow, run_id)
            require_inbox_access(uow.connection, request)
            incoming = request.runtime_input
            message = messages.mark_processed(uow.connection, incoming.task_id, incoming.session_id, message_id)
            return message.model_dump(mode="json")

    def await_answer(self, run_id, question_id: str):
        with UnitOfWork(self.engine) as uow:
            _, _, _, request, _ = current_run(uow, run_id)
            require_inbox_access(uow.connection, request, question_id=question_id)
            incoming = request.runtime_input
            answer = messages.read_answer(uow.connection, incoming.task_id, incoming.session_id,
                                          question_id, process=True)
        if answer is None:
            raise CallDeferred(metadata={"operation_id": question_id})
        return answer.model_dump(mode="json")
