-- 仅用于第二个临时库。确认实际停在 0002 后再写入两条同名便签。
DO $$
BEGIN
    IF (SELECT array_agg(version_num::text) FROM alembic_version)
           IS DISTINCT FROM ARRAY['0002_add_updated_at_index']
       OR to_regclass('ix_notes_title') IS NOT NULL OR EXISTS (SELECT FROM notes) THEN
        RAISE EXCEPTION '需要一个刚升级到 0002 的空便签库';
    END IF;
END $$;

INSERT INTO notes (title, body, created_at, updated_at) VALUES
    ('周报', '整理需求', '2026-12-01 08:00:00+00', '2026-12-02 09:00:00+00'),
    ('周报', '核对结果', '2026-12-03 10:00:00+00', '2026-12-04 11:00:00+00');
