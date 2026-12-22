"""在 Worker 运行期间，从已核实的线上 A 准备维护分支候选 C。"""

from types import SimpleNamespace

from modules.agent_runtime.task_entry import TaskAgentApplication
from modules.integration.git_merge import MergeGitStore
from packages.contracts.p1.repair import IncidentRepair
from packages.contracts.p1.task_requests import StartTaskRequest
from scripts.p4_release_candidates import develop_candidates
from scripts.p4_release_project import guard
from scripts.p4_release_versions import SEARCH_REPAIR


def start_repair(task, repair: IncidentRepair):
    assert repair.project_id == task.project_id and repair.source.original_task_id == task.task_id
    commit = repair.source.source_commit
    assert task.app.report(task.actor, task.task_id).basis.integrated_source_ref.revision == commit
    source = task.source.model_copy(update={"target_branch": repair.maintenance_branch})
    with task.eng.registry.admit(0) as root, task.eng._git(root, task.project_id, repair.task_id) as git:
        assert MergeGitStore(git).current_tip(source) == commit

    view = task.app.query(task.actor, repair.task_id)
    assert view.state == "draft", view.state
    assert view.declaration.source_ref.revision == commit
    started = task.app.start(task.actor, repair.task_id, StartTaskRequest(**guard(view)),
                             idempotency_key="p5-start-repair")
    assert started.status_code == 202, started.body.code
    task.client.retrieve_workflow(started.body.workflow_id).get_result()

    # 只延迟模型工作流。预算演练在本进程登记请求，开发会话只登记工作区。
    def defer_model(connection, options, run_id):
        assert options["queue_name"] == "models"
        return task.client.enqueue_in_transaction(connection, dict(options, delay_seconds=600), run_id)

    delayed = SimpleNamespace(enqueue_in_transaction=defer_model, cancel_workflow=task.client.cancel_workflow)
    current = SimpleNamespace(**vars(task))
    current.task_id, current.start, current.version = repair.task_id, started.body, SEARCH_REPAIR
    current.source, current.base_commit, current.worker_running = source, commit, True
    current.agents = TaskAgentApplication(task.pools.normal, task.pools.control, delayed)
    return current


def prepare_repair(current, agents):
    prepared = develop_candidates(current, current.version)
    current.agents = agents
    return prepared
