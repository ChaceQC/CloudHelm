"""在本轮隔离部署上读入口和服务身份，只在测试库首装后写入一条便签。"""

from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path

from packages.contracts.p1.migration_chain import REFERENCE_HEAD


def inspect_services(docker, deployment, ids):
    plan = deployment.plan
    health = plan.step_inputs["health_verify"]
    port, = plan.normalized_spec.services[health["entry_service"]].ports
    for role, container in ids.items():
        actual = docker.inspect(container)
        assert actual["Image"] == plan.step_inputs["service_update"]["expected_loaded_image_ids"][role]
        assert actual["State"]["Running"]

    def request(path, data=None):
        with closing(HTTPConnection("127.0.0.1", port.published, timeout=5)) as client:
            if data:
                client.request("POST", path, json.dumps(data), {"Content-Type": "application/json"})
            else:
                client.request("GET", path)
            with client.getresponse() as response:
                assert response.status == (201 if data else 200)
                return response.read().decode("utf-8") if path == "/" else json.load(response)

    if health["database_revision"] is None:
        assert request("/api/status") == {"status": "ok"}
        container = docker.inspect(ids["api"])
        if plan.recovery_of:
            assert container["Image"] == docker.inspect(ids["web"])["Image"]
            assert plan.expected_state.services.keys() == {"api"}
        return dict(api=ids["api"], web=ids["web"], started=container["State"]["StartedAt"], version=request("/"))
    db = ids[health["database_service"]]
    expected = {"title": "第五批存量记录", "body": plan.binding.installation_id}
    if health["database_revision"] == REFERENCE_HEAD:
        assert request("/api/notes") == []
        request("/api/notes", expected)
    note, = request("/api/notes")
    assert expected.items() <= note.items()
    sql = ("SELECT version_num, xmin, to_regclass('public.ix_notes_title') IS NOT NULL, "
           "(SELECT count(*) FROM cloudhelm_delivery.operations) FROM public.alembic_version")
    revision, xmin, index, operations = docker.command("exec", db, "psql", "-X", "-U", "reference_owner", "-d",
        "reference_notes", "-At", "-c", sql).decode("utf-8").strip().split("|")
    assert revision == health["database_revision"]
    if plan.recovery_of:
        calls = Path("upgrade.calls").read_text(encoding="utf-8").splitlines()
        assert calls == ["execute " + plan.recovery_of, "query " + plan.recovery_of]
        assert plan.step_inputs["service_update"]["downtime_services"] == ["web"]
        assert plan.expected_state.services["api"].operation_id == plan.recovery_of
        assert docker.inspect(ids["api"])["Config"]["Labels"]["cloudhelm.operation"] == plan.recovery_of
        assert docker.inspect(ids["web"])["Config"]["Labels"]["cloudhelm.operation"] == deployment.operation_id
    else:
        calls = []
    return dict(database=db, revision=revision, notes=1, note_id=note["id"], xmin=xmin,
                title_index=index == "t", operations=int(operations), migration_calls=calls)
