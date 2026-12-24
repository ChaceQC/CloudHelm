"""在临时 PostgreSQL 中核对便签升级、原操作查询与索引缺失。"""

from importlib import import_module
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory

from sqlalchemy import URL, create_engine, text

from packages.contracts.p1.migration_chain import (
    NOTES_TITLE_HEAD, NOTES_TITLE_PATH, REFERENCE_CHAIN, REFERENCE_HEAD, read_notes_title_revision,
)
from packages.contracts.p1.workspace_git import content_digest
from scripts.p1.database_fixture import database_fixture
from scripts.p4_release_versions import VERSIONS, edits

migration = import_module("services.remote-agent.migration")
read_private = import_module("services.remote-agent.channel").read_private


def check():
    root = Path("examples/standalone-project")
    version = VERSIONS[1]
    model = version.paths["orm"]
    raw = edits(version, {model: (root / model).read_bytes()}, "migration-revised")["migration"][1].encode()
    title = read_notes_title_revision(raw)
    with database_fixture(port=55643, initialize=False) as fixture, TemporaryDirectory() as temp:
        directory = Path(temp)
        for item in REFERENCE_CHAIN:
            (directory / Path(item.path).name).write_bytes((root / item.path).read_bytes())
        (directory / Path(title.path).name).write_bytes(raw)
        url = URL.create("postgresql+psycopg", username="cloudhelm_fixture_admin", host="127.0.0.1",
            database="cloudhelm", port=fixture.port,
            password=read_private(fixture.runtime_dir / "bootstrap_password").decode("utf-8"))
        first = dict(operation_id="first", installation_id="installation", database_instance_id="trial-store",
            input_digest=content_digest(b"first"), target_database_revision=REFERENCE_HEAD, expected_revision=None,
            migration_chain=[revision.model_dump() for revision in REFERENCE_CHAIN], reference_schema=True,
            application_identity="reference_app", application_password=token_urlsafe(32), query_only=False)
        assert migration.execute(url, first, directory=directory)["status"] == "succeeded"
        engine = create_engine(url, hide_parameters=True)
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO notes(title,body) VALUES ('升级前', '保留正文')"))
        upgrade = first | dict(operation_id="upgrade", expected_revision=REFERENCE_HEAD, input_digest=title.digest,
            migration_chain=[*first["migration_chain"], title.model_dump()], target_database_revision=NOTES_TITLE_HEAD)
        assert migration.execute(url, upgrade | {"database_instance_id": "other"}, directory=directory)["status"] == "unknown"
        migration.execute(url, upgrade, directory=directory)
        query = upgrade | {"query_only": True}
        result = migration.execute(url, query)
        assert result["status"] == "succeeded" and result["postchecks"] == migration.POSTCHECKS
        with engine.begin() as conn:
            assert conn.execute(text("SELECT title,body FROM notes")).one() == ("升级前", "保留正文")
            assert conn.scalar(text("SELECT count(*) FROM cloudhelm_delivery.operations")) == 2
            conn.execute(text("DROP INDEX public.ix_notes_title"))
        engine.dispose()
        assert migration.execute(url, query)["status"] == "unknown"
    print("跨实例拒绝、存量升级、原操作查询和标题索引缺失检查通过。")


if __name__ == "__main__":
    check()
