"""P4-15 便签演练。源端停写后，在本轮独占的同一 Release 新库中恢复业务数据。"""

import os
from pathlib import Path


# 便签编号从 1 递增，删除最后一条或撤销插入后，下一编号可能大于 max(id) + 1。
_SNAPSHOT = """
    SELECT jsonb_build_object(
        'notes', COALESCE((SELECT jsonb_agg(n ORDER BY id) FROM
            (SELECT id, title, body, created_at, updated_at FROM public.notes) n), '[]'::jsonb),
        'next_id', last_value + is_called::int)
    FROM public.notes_id_seq
"""


def _psql(docker, namespace, sql):
    return docker.command("exec", "-i", namespace + "-postgres", "psql", "-XqAtw", "-U", "reference_owner",
        "-d", "reference_notes", "-v", "ON_ERROR_STOP=1", "--single-transaction", "-f", "-",
        input_bytes=("SET LOCAL TIME ZONE 'UTC';\n" + sql).encode("utf-8"))


def dump_notes(docker, namespace, directory: Path) -> None:
    data = _psql(docker, namespace, _SNAPSHOT + ";")
    with (directory / "notes.json").open("xb") as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(data)


def restore_notes(docker, namespace, directory: Path) -> None:
    # COPY 只接收一行十六进制数据，便签正文不会被 psql 当作命令执行。
    payload = (directory / "notes.json").read_bytes().hex()
    _psql(docker, namespace, f"""
        CREATE TEMP TABLE notes_backup (payload text);
        COPY notes_backup FROM STDIN;
{payload}
\\.
        DO $restore$
        DECLARE
            original jsonb := (SELECT convert_from(decode(payload, 'hex'), 'UTF8')::jsonb FROM notes_backup);
            next_id bigint := (original->>'next_id')::bigint;
        BEGIN
            IF EXISTS (SELECT FROM public.notes) OR (SELECT is_called OR last_value <> 1 FROM public.notes_id_seq) THEN
                RAISE EXCEPTION '目标库已写入过便签';
            END IF;
            INSERT INTO public.notes
                SELECT * FROM jsonb_populate_recordset(NULL::public.notes, original->'notes');
            IF next_id <= (SELECT max(id) FROM public.notes) THEN
                RAISE EXCEPTION '备份的下一编号与已有便签冲突';
            END IF;
            -- RESTART 可以随本次事务回滚，setval 在事务失败后仍会修改序列。
            EXECUTE format('ALTER SEQUENCE public.notes_id_seq RESTART WITH %s', next_id);
            IF original IS DISTINCT FROM ({_SNAPSHOT}) THEN
                RAISE EXCEPTION '恢复后的便签或下一编号与备份不符';
            END IF;
        END
        $restore$;
    """)
