"""迁移完成后，为空库添加第一条便签。"""

import os

from sqlalchemy import create_engine, text

with create_engine(os.environ["DATABASE_URL"], hide_parameters=True).begin() as connection:
    connection.execute(text("""
        INSERT INTO notes (title, body)
        SELECT '欢迎使用便签', '可以在这里新建第一份签章草稿。'
        WHERE NOT EXISTS (SELECT 1 FROM notes)
    """))
