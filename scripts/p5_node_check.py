"""P5-01a 在目标机检查第三版便签。仅 p5-seed 可以补写演练数据。"""

from contextlib import redirect_stdout
from io import StringIO

from packages.contracts.p1.migration_chain import NOTES_TITLE_HEAD
from scripts.p4_delivery_check import database_facts, request
from scripts.p4_integrated import check_frontend

TEST_NOTE = {"title": "P5 读取检查", "body": "这是一条专用测试便签。"}
MISSING_ID = 2_147_483_647


def seed_notes() -> int:
    notes = request("/api/notes")
    for payload in ({"title": "采购清单", "body": "牛奶、面包"},
                    {"title": "周末计划", "body": "去图书馆还书"}, TEST_NOTE):
        if any(payload.items() <= row.items() for row in notes):
            continue
        note = request("/api/notes", payload, 201)
        assert payload.items() <= note.items()
        notes.append(note)
    return next(row["id"] for row in notes if TEST_NOTE.items() <= row.items())


def check_notes(docker, deployment, *, seed: bool, note_id: int | None):
    plan = deployment.plan
    config = plan.configuration.configuration.config_revision_id
    services = {}
    for artifact in deployment.manifest.artifacts:
        role = artifact.role
        actual = docker.inspect(f"{plan.binding.namespace}-{role}")
        state, labels = actual["State"], actual["Config"]["Labels"]
        assert state["Status"] == "running" and state["Pid"] > 0
        assert actual["Image"] == plan.step_inputs["service_update"]["expected_loaded_image_ids"][role]
        assert labels["cloudhelm.configuration"] == config
        # 连续升级会沿用最初的 PostgreSQL 容器，保留它自己的来源。
        if role != "postgres":
            assert labels["cloudhelm.operation"] == deployment.operation_id
        services[role] = dict(state=state["Status"], pid=state["Pid"], container_id=actual["Id"],
            loaded_image_id=actual["Image"], manifest_digest=artifact.manifest_digest,
            config_digest=artifact.config_digest, operation_id=labels["cloudhelm.operation"],
            release_id=labels["cloudhelm.release"], config_revision_id=labels["cloudhelm.configuration"])

    revision, xmin, oid = database_facts(docker, plan.binding.namespace)
    assert revision == plan.step_inputs["health_verify"]["database_revision"] == NOTES_TITLE_HEAD
    with redirect_stdout(StringIO()):
        check_frontend("我的便签", "我的便签")
    assert request("/health") == {"status": "ok"}
    assert request("/ready") == {"status": "ready"}
    if seed:
        note_id = seed_notes()
    note = request(f"/api/notes/{note_id}")
    assert type(note["id"]) is int and note["id"] == note_id and TEST_NOTE.items() <= note.items()
    assert request(f"/api/notes/{MISSING_ID}", status=404) == {"detail": "note not found"}
    return dict(**plan.binding.model_dump(), operation_id=deployment.operation_id, release_id=plan.release_id,
        config_revision_id=config, services=services, database_revision=revision, xmin=xmin, index_oid=oid,
        note_id=note["id"], missing_note_id=MISSING_ID, home=200, health=200, ready=200, note=200, missing_note=404)
