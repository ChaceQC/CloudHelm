"""Independent development Runner daemon: one outbound polling process without database access.

Run with `python -B -m services.dev-runner.runner_agent --config <file> [--once]`.
Output is one JSON line per changed status and never contains the token.
"""

import argparse
import json
import threading
import time

from pydantic import Field

from modules.execution.engineering_registry import EngineeringRegistration, EngineeringRegistry
from packages.contracts.common.primitives import Contract
from packages.contracts.execution.protocol import DEVELOPMENT_BACKEND, STORAGE_BACKEND

from .resource_cli import read_registration_file
from .resource_host import HostConfiguration
from .runner_build import run_session
from .runner_checks import run_check
from .runner_host_channel import HostChannel
from .runner_hub_channel import CHANNEL_ERROR_ACTIONS, HubChannel, RunnerHubError
from .runner_sessions import BuildSession, RunnerHost, check_submission, discover, failure_code


class AgentConfiguration(Contract):
    hub_url: str = Field(min_length=1, max_length=2048)
    token_file: str = Field(min_length=1, max_length=4096)
    ca_file: str | None = Field(default=None, min_length=1, max_length=4096)
    registration_file: str = Field(min_length=1, max_length=4096)
    poll_seconds: int = Field(default=5, strict=True, ge=1, le=300)


def compose(configuration: AgentConfiguration):
    """Bind the Hub channel to the two executors this host is registered for."""
    entries = read_registration_file(configuration.registration_file, HostConfiguration).registrations
    process = [entry.runner for entry in entries if entry.runner.backend == DEVELOPMENT_BACKEND]
    backing = [entry.runner for entry in entries if entry.runner.backend == STORAGE_BACKEND
               and process and entry.runner.storage == process[0].storage]
    if len(process) != 1 or len(backing) != 1 or any(entry.pool != entries[0].pool for entry in entries):
        raise ValueError("runner_registration_unsupported")
    hub = HubChannel(configuration.hub_url, configuration.token_file, verify=configuration.ca_file or True)
    registry = EngineeringRegistry(EngineeringRegistration(storage=process[0].storage))
    channel = HostChannel(process[0], network_gate=lambda reservation_id: hub.check_gate(host.binding(), reservation_id))
    host = RunnerHost(hub, registry, process[0], backing[0], channel, HostChannel(backing[0]))
    return Agent(host, entries)


class Agent:
    def __init__(self, host: RunnerHost, entries):
        self.host, self.entries = host, tuple(entries)
        self.sessions, self.refused, self.enrolled = None, {}, False
        self._build, self._check = None, None

    def enroll(self) -> None:
        """The Hub's registrations must equal the local ones before any hand-off is taken."""
        for entry in self.entries:
            enrollment = self.host.hub.hello(self.host.binding(entry.runner))
            if enrollment.pool != entry.pool or entry.runner not in enrollment.runners:
                raise RunnerHubError("runner_enrollment_mismatch")
        self.enrolled = True

    def building(self) -> bool:
        return self._build is not None and self._build.is_alive()

    def checking(self) -> bool:
        return self._check is not None and self._check.is_alive()

    def wait_job(self) -> None:
        for worker in (self._build, self._check):
            if worker is not None:
                worker.join()

    def _offer(self, storage, submission) -> None:
        operation_id = submission.record.operation_id
        try:
            check_submission(self.host, submission)
            session = self.sessions.get(operation_id) or BuildSession(self.host, submission)
            if session.submission != submission:
                raise ValueError("runner_dispatch_identity_conflict")
            session.persist(storage)
        except ValueError as error:
            self.refused[operation_id] = failure_code(error)  # Named as known, so later hand-offs are not starved.
            return
        self.sessions[operation_id] = session

    def _start_next(self, storage) -> None:
        """先启动最久没有尝试的构建，空闲时再领取一轮验收。"""
        if self.building() or self.checking():
            return
        waiting = [session for session in self.sessions.values() if session.startable(storage)]
        if waiting:
            session = min(waiting, key=lambda item: item.attempts)
            session.attempts = max(item.attempts for item in self.sessions.values()) + 1
            self._build = threading.Thread(target=run_session, args=(session,), daemon=True,
                                           name="cloudhelm-runner-build")
            self._build.start()
        elif (job := self.host.hub.next_check(self.host.binding())) is not None:
            self._check = threading.Thread(target=run_check, args=(self.host, job), daemon=True,
                                           name="cloudhelm-runner-check")
            self._check.start()

    def run_once(self, *, start=True) -> dict:
        """每轮先登记、轮询、处理停止请求和补报，再启动至多一个构建或验收任务。"""
        if not self.enrolled:
            self.enroll()
        hub, issue = self.host.hub, None
        with self.host.registry.pin() as storage:
            if self.sessions is None:
                self.sessions = discover(self.host, storage)
            result = hub.poll(self.host.binding(), [*self.sessions, *self.refused][:64])
            if result.submission is not None:
                self._offer(storage, result.submission)
            for operation_id in result.closed_operation_ids:
                session = self.sessions.get(operation_id)
                if session is None:
                    continue
                try:
                    session.finish(storage)
                except Exception as error:
                    issue = issue or (operation_id, error)  # Still known; the read-back is asked again.
                else:
                    del self.sessions[operation_id]
            stops = {stop.operation_id: stop for stop in result.stops}
            for operation_id, session in self.sessions.items():
                try:
                    if operation_id in stops:
                        session.request_stop(storage, stops[operation_id])
                    session.report(storage)
                except Exception as error:
                    # Facts stay in the journal and ledger; the next round sends them under the same identity.
                    issue = issue or (operation_id, error)
            if start:
                self._start_next(storage)
        status = {"status": "polling", "sessions": len(self.sessions),
                  "building": self.building(), "checking": self.checking()}
        if issue is None:
            # A refused hand-off or a build thread's last failure is shown until it is resolved.
            issue = next(iter(self.refused.items()), None) or next(
                ((key, session.failure) for key, session in self.sessions.items() if session.failure), None)
        if issue is not None:
            status |= _diagnostic(issue[1]) | {"operation_id": issue[0]}
        return status

    def step(self, **options) -> dict:
        try:
            return self.run_once(**options)
        except RunnerHubError as error:
            # Registration is compared again before the next hand-off is taken.
            self.enrolled = False
            return _diagnostic(error)
        except Exception as error:
            return {"status": "local_state_unavailable", "code": failure_code(error)}


def _diagnostic(failure) -> dict:
    """Fixed status, code and maintenance action for an error or an already fixed category."""
    code = failure if isinstance(failure, str) else failure_code(failure)
    action = CHANNEL_ERROR_ACTIONS.get(code)
    waiting = {"check_registration": "waiting_enrollment", "reconnect": "waiting_hub"}
    return ({"status": waiting.get(action, "needs_reconciliation"), "code": code}
            | ({} if action is None else {"action": action}))


def main() -> None:
    parser = argparse.ArgumentParser(description="CloudHelm independent development Runner")
    parser.add_argument("--config", required=True)
    parser.add_argument("--once", action="store_true", help="advance one round and settle what it started")
    arguments = parser.parse_args()
    agent = None
    try:
        try:
            configuration = read_registration_file(arguments.config, AgentConfiguration)
            agent = compose(configuration)
        except Exception as error:
            code = failure_code(error) if type(error) is ValueError else "runner_agent_configuration_unavailable"
            raise SystemExit(json.dumps({"status": "rejected", "code": code})) from None
        previous = None
        while True:
            result = agent.step()
            if arguments.once and (agent.building() or agent.checking()):
                agent.wait_job()
                result = agent.step(start=False)
            line = json.dumps(result, sort_keys=True)
            if line != previous:
                print(line, flush=True)
                previous = line
            if arguments.once:
                return
            time.sleep(configuration.poll_seconds)
    finally:
        if agent is not None:
            agent.host.hub.close()


if __name__ == "__main__":
    main()
