"""部署分析与采纳决定记录的同事务持久化原语。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import insert, update
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from modules.projects.deployment_tables import deployment_adoptions, deployment_analyses


def insert_deployment_analysis_in_uow(connection: Connection, values: dict[str, Any]) -> None:
    """在调用方事务内写入一条部署分析记录。"""
    require_transaction(connection)
    connection.execute(insert(deployment_analyses).values(**values))


def update_deployment_analysis_result_in_uow(
    connection: Connection,
    *,
    analysis_id: str,
    handoff_json: dict[str, Any],
    evidence_json: dict[str, Any],
    output_ref_json: dict[str, Any],
) -> None:
    """只读部署分析成功后，在调用方事务内写入交接结论、证据和输出引用。"""
    require_transaction(connection)
    connection.execute(
        update(deployment_analyses)
        .where(deployment_analyses.c.analysis_id == analysis_id)
        .values(
            handoff_json=handoff_json,
            evidence_json=evidence_json,
            output_ref_json=output_ref_json,
        )
    )


def insert_deployment_adoption_in_uow(connection: Connection, values: dict[str, Any]) -> None:
    """在调用方事务内写入一条部署分析采纳决定记录。"""
    require_transaction(connection)
    connection.execute(insert(deployment_adoptions).values(**values))
