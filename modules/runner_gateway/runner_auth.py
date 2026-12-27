"""Pool-bound executor authentication for independent development Runners.

The token names one host resource pool. Every message additionally names the
executor and generation it speaks for; a Remote Agent credential never matches.
"""

import hashlib
import re

from pydantic import SecretStr
from sqlalchemy import func, insert, select

from database.readiness import assert_schema_ready, require_maintenance_role
from modules.common.errors import ResourceError
from modules.execution.registry import insert_runner_credential_in_uow, lock_pool, read_runner
from modules.execution.tables import resource_runner_credentials, resource_runners
from packages.contracts.execution.protocol import PoolRegistration, RunnerRegistration
from packages.contracts.nodes.runner_channel import RunnerBinding

TOKEN_PATTERN = r"chru1_[A-Za-z0-9_-]{43}"


class RunnerChannelError(ResourceError):
    """A fixed diagnostic; never carries stored rows, tokens or driver text."""

    def __init__(self, code, *, status_code=409):
        super().__init__(code)
        self.status_code = status_code


class RegisteredRunner:
    """An executor on another host: its receipts arrive over the channel and are never queried."""

    def __init__(self, registration: RunnerRegistration):
        self.registration = registration

    def query(self, reservation_id):
        raise OSError("runner_receipt_arrives_over_channel")


def _digest(token):
    if not isinstance(token, SecretStr) or not re.fullmatch(TOKEN_PATTERN, token.get_secret_value()):
        raise RunnerChannelError("runner_authentication_failed", status_code=401)
    return hashlib.sha256(token.get_secret_value().encode("ascii")).digest()


def enroll_runner(uow, *, credential_id, host_resource_pool_id, token: SecretStr, expires_at):
    """Maintenance only. The pool and its Runners must already be registered."""
    require_maintenance_role(uow.connection)
    lock_pool(uow, host_resource_pool_id)
    insert_runner_credential_in_uow(
        uow.connection,
        credential_id=credential_id,
        host_resource_pool_id=host_resource_pool_id,
        token_digest=_digest(token),
        expires_at=expires_at,
    )


def authenticate_runner(uow, token, binding: RunnerBinding) -> tuple[dict, RunnerRegistration]:
    """Return the credential and the current registration the message is bound to."""
    row = uow.connection.execute(select(resource_runner_credentials).where(
        resource_runner_credentials.c.token_digest == _digest(token),
    ).with_for_update(read=True)).mappings().one_or_none()
    now = uow.connection.scalar(select(func.clock_timestamp()))
    if row is None or row["revoked"] or now >= row["expires_at"]:
        raise RunnerChannelError("runner_authentication_failed", status_code=401)
    assert_schema_ready(uow.connection)
    try:
        registration = read_runner(uow, binding.executor_instance_id)
    except ValueError:
        raise RunnerChannelError("runner_pool_scope_mismatch", status_code=403) from None
    if registration.host_resource_pool_id != row["host_resource_pool_id"]:
        raise RunnerChannelError("runner_pool_scope_mismatch", status_code=403)
    if registration.resource_generation != binding.resource_generation:
        raise RunnerChannelError("runner_executor_stale")
    return dict(row), registration


def read_enrollment(uow, credential) -> tuple[PoolRegistration, tuple[RunnerRegistration, ...]]:
    """The registrations this credential may speak for, for the Runner to compare locally."""
    pool = lock_pool(uow, credential["host_resource_pool_id"])
    rows = uow.connection.execute(select(resource_runners.c.registration_json).where(
        resource_runners.c.host_resource_pool_id == credential["host_resource_pool_id"],
    ).order_by(resource_runners.c.executor_instance_id).limit(65)).scalars().all()
    if not rows or len(rows) > 64:
        raise RunnerChannelError("runner_pool_scope_mismatch", status_code=403)
    return pool, tuple(RunnerRegistration.model_validate(row) for row in rows)
