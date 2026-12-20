"""P4 连续发布的三个便签任务。每次只生成该任务负责的文件。"""

from dataclasses import dataclass

from packages.contracts.p1.migration_chain import NOTES_TITLE_HEAD, NOTES_TITLE_PATH, REFERENCE_HEAD


@dataclass(frozen=True)
class ReleaseVersion:
    key: str
    title: str
    goal: str
    database_revision: str
    profiles: tuple[str | None, ...]
    paths: dict[str, str]


VERSIONS = (
    ReleaseVersion(
        key="initial", title="完善便签首版的使用提示",
        goal="说明如何新增第一条便签，并在连接失败时提示用户检查网络。",
        database_revision=REFERENCE_HEAD, profiles=(None,),
        paths={"empty": "frontend/src/App.tsx", "network": "frontend/src/api.ts"},
    ),
    ReleaseVersion(
        key="migration", title="给便签添加标题索引",
        goal="保留已有便签和更新时间索引，在 ORM 和数据库迁移中增加标题索引。",
        database_revision=NOTES_TITLE_HEAD, profiles=("migration-initial", "migration-revised"),
        paths={"orm": "backend/app/models.py", "migration": NOTES_TITLE_PATH},
    ),
    ReleaseVersion(
        key="frontend", title="统一便签页的标题",
        goal="将浏览器标签页标题和首页一级标题都改为“我的便签”。",
        database_revision=NOTES_TITLE_HEAD, profiles=("copy-initial",),
        paths={"tab": "frontend/index.html", "heading": "frontend/src/App.tsx"},
    ),
)


def edits(version: ReleaseVersion, base: dict[str, bytes], profile: str | None) -> dict[str, tuple[str, str]]:
    """提交候选时用导入的源码，核对队首合并结果时用上一次发布的源码。"""
    paths = version.paths
    if profile is None:
        page = base[paths["empty"]].decode("utf-8")
        api = base[paths["network"]].decode("utf-8")
        return {
            "empty": ("空列表提示如何新增第一条便签。", page.replace(
                "还没有便签，使用上方表单新增一条。", "还没有便签。填写标题，点击“新增便签”即可保存第一条。")),
            "network": ("连接失败时提示用户检查网络。", api.replace(
                "无法连接到服务，请检查服务状态后重试。", "无法连接到便签服务，请检查网络连接后重试。")),
        }
    if profile == "copy-initial":
        tab = base[paths["tab"]].decode("utf-8")
        page = base[paths["heading"]].decode("utf-8")
        return {
            "tab": ("将标签页标题改为“我的便签”。", tab.replace("<title>便签参照</title>", "<title>我的便签</title>")),
            "heading": ("将首页一级标题改为“我的便签”。", page.replace("<h1>便签</h1>", "<h1>我的便签</h1>")),
        }

    columns = '"title", "id"' if profile == "migration-revised" else '"title"'
    old = 'Index("ix_notes_updated_at", "updated_at"),'
    orm = base[paths["orm"]].decode("utf-8").replace(old, f'{old} Index("ix_notes_title", {columns}),')
    migration = f'''"""Index notes by title."""

from alembic import op

revision = "{NOTES_TITLE_HEAD}"
down_revision = "{REFERENCE_HEAD}"


def upgrade() -> None:
    op.create_index("ix_notes_title", "notes", [{columns}])


def downgrade() -> None:
    op.drop_index("ix_notes_title", table_name="notes")
'''
    return {
        "orm": (f"在 NoteRecord 中为 {columns} 声明非唯一索引 ix_notes_title。", orm),
        "migration": (f"在 0002 后新增 0003，为 {columns} 建非唯一索引 ix_notes_title。", migration),
    }
