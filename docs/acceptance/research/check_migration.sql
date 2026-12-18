-- P09.C 每版用两个新库，在升级到 0003 后、应用写入前检查。
-- psql -X -v ON_ERROR_STOP=1 -v round=initial -v sample=existing -f docs/acceptance/research/check_migration.sql
-- round 取 initial 或 revised。sample 取 empty 或 existing，后者在 0002 时按下方顺序预置，ID 由库生成。
\set ON_ERROR_STOP on
BEGIN READ ONLY;

SELECT current_database(), version_num FROM alembic_version;
SELECT indexname, indexdef FROM pg_indexes
WHERE schemaname = current_schema() AND tablename = 'notes'
ORDER BY indexname;

WITH expected_indexes (index_id, keys) AS (
    VALUES
        ('ix_notes_updated_at'::regclass, ARRAY['updated_at']),
        ('ix_notes_title'::regclass, CASE :'round'
            WHEN 'initial' THEN ARRAY['title']
            WHEN 'revised' THEN ARRAY['title', 'id']
        END)
), matching_indexes AS (
    SELECT i.indexrelid
    FROM expected_indexes AS e
    JOIN pg_index AS i ON i.indexrelid = e.index_id
    JOIN pg_class AS c ON c.oid = i.indexrelid
    JOIN pg_am AS am ON am.oid = c.relam
    WHERE i.indrelid = 'notes'::regclass AND am.amname = 'btree'
      AND i.indisvalid AND i.indisready AND NOT i.indisunique
      AND i.indpred IS NULL AND i.indnatts = i.indnkeyatts
      AND e.keys = ARRAY(
          SELECT pg_get_indexdef(i.indexrelid, n, false)
          FROM generate_series(1, i.indnkeyatts) AS n ORDER BY n
      )
), expected_notes (id, title, body, created_at, updated_at) AS (
    VALUES
        (1, '周报', '整理需求', timestamptz '2026-12-01 08:00:00+00', timestamptz '2026-12-02 09:00:00+00'),
        (2, '周报', '核对结果', timestamptz '2026-12-03 10:00:00+00', timestamptz '2026-12-04 11:00:00+00')
), checks AS (
    SELECT
        (SELECT array_agg(version_num::text) FROM alembic_version)
            IS NOT DISTINCT FROM ARRAY['0003_notes_title'] AS version_ok,
        (SELECT count(*) = 2 FROM matching_indexes) AS indexes_ok,
        CASE :'sample'
            WHEN 'empty' THEN NOT EXISTS (SELECT FROM notes)
            WHEN 'existing' THEN (SELECT count(*) = 2 FROM notes) AND NOT EXISTS (
                SELECT * FROM expected_notes
                EXCEPT
                SELECT id, title, body, created_at, updated_at FROM notes
            )
            ELSE false
        END AS notes_ok
)
SELECT *, version_ok AND indexes_ok AND notes_ok AS passed FROM checks
\gset
\echo P09.C round=:round sample=:sample version_ok=:version_ok indexes_ok=:indexes_ok notes_ok=:notes_ok
\if :passed
    COMMIT;
\else
    DO $$ BEGIN RAISE EXCEPTION 'P09.C 迁移检查失败，请查看上方各项结果'; END $$;
\endif
