"""Maintenance enrollment of an independent Runner credential; the token is never printed."""

import json
import os
import re
import stat
from datetime import UTC, datetime, timedelta

from pydantic import SecretStr

from database.connection import create_engine_from_settings
from database.settings import load_database_settings
from database.uow import DatabaseFailure, UnitOfWork
from modules.identity.cli import SafeArgumentParser
from modules.runner_gateway.runner_auth import TOKEN_PATTERN, enroll_runner

_IDENTIFIER = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}"


def read_token_file(path) -> SecretStr:
    """A private regular file of the caller; its content only ever becomes a digest."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        state = os.fstat(fd)
        if (not stat.S_ISREG(state.st_mode) or state.st_mode & 0o077 or state.st_nlink != 1
                or state.st_uid != os.getuid() or state.st_size > 256):
            raise ValueError("runner_token_file_not_private")
        value = os.read(fd, 257).decode("ascii", errors="replace").strip()
    finally:
        os.close(fd)
    if not re.fullmatch(TOKEN_PATTERN, value):
        raise ValueError("runner_token_file_invalid")
    return SecretStr(value)


def _expiry(value):
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("runner_credential_expiry_invalid") from None
    if moment.tzinfo is None or moment.utcoffset() != timedelta(0) or moment <= datetime.now(UTC):
        raise ValueError("runner_credential_expiry_invalid")
    return moment.astimezone(UTC)


def main(argv=None):
    parser = SafeArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("enroll",))
    parser.add_argument("--credential-id", required=True)
    parser.add_argument("--pool-id", required=True)
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--expires-at", required=True, help="UTC ISO 8601 instant in the future.")
    arguments = parser.parse_args(argv)
    engine = None
    try:
        if os.name != "posix":
            raise ValueError("runner_linux_maintenance_required")
        if not all(re.fullmatch(_IDENTIFIER, item) for item in (arguments.credential_id, arguments.pool_id)):
            raise ValueError("runner_credential_identity_invalid")
        expires_at, token = _expiry(arguments.expires_at), read_token_file(arguments.token_file)
        engine = create_engine_from_settings(load_database_settings("migrator"), purpose="maintenance")
        with UnitOfWork(engine) as uow:
            enroll_runner(uow, credential_id=arguments.credential_id, host_resource_pool_id=arguments.pool_id,
                          token=token, expires_at=expires_at)
        print(json.dumps({"status": "enrolled", "credential_id": arguments.credential_id,
                          "host_resource_pool_id": arguments.pool_id, "expires_at": expires_at.isoformat()}))
        return 0
    except Exception as failure:
        # A duplicate credential or token digest surfaces as a refused write, never as stored values.
        code = str(failure) if type(failure) in {ValueError, DatabaseFailure} else "runner_enrollment_unavailable"
        if code == "database_operation_failed":
            code = "runner_enrollment_conflict"
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code):
            code = "runner_enrollment_rejected"
        print(json.dumps({"status": "rejected", "code": code}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
