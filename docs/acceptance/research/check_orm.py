"""P09.C 在候选后端容器里读取实际 ORM 和 Alembic 定义。"""

import sys

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.schema import CreateIndex

from app.models import NoteRecord


if ScriptDirectory.from_config(Config("alembic.ini")).get_heads() != ["0003_notes_title"]:
    raise SystemExit("迁移终点不符合要求")

columns = {"initial": "title", "revised": "title, id"}[sys.argv[1]]
for name, keys in (("ix_notes_updated_at", "updated_at"), ("ix_notes_title", columns)):
    indexes = [index for index in NoteRecord.__table__.indexes if index.name == name]
    if len(indexes) != 1:
        raise SystemExit("ORM 中缺少所需索引或索引重名")
    sql = str(CreateIndex(indexes[0]).compile(dialect=dialect()))
    if sql not in (f"CREATE INDEX {name} ON notes ({keys})", f"CREATE INDEX {name} ON notes USING btree ({keys})"):
        raise SystemExit("ORM 索引定义不符合要求")
print("orm_ok")
