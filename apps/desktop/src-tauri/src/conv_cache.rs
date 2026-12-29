//! 按账号隔离的 SQLite 本地加密对话缓存：
//! 支持连续区间合并、按需工具 IO 缓存、损坏会话自愈、256 MiB LRU 淘汰与密钥生命周期管理。

use crate::conv_crypto::{
    self, compress_and_seal, compute_scope_id, derive_session_key, load_or_create_device_kek,
    mark_not_content_indexed, open_and_decompress, random_key, scope_dir_name, unwrap_account_dek,
    wrap_account_dek, KeyBytes,
};
use rusqlite::{params, Connection, OptionalExtension, Transaction, TransactionBehavior};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    fs,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicI64, Ordering},
        Mutex,
    },
    thread,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use zeroize::Zeroizing;

pub const DEFAULT_MAX_ACCOUNT_BYTES: u64 = 256 * 1024 * 1024;
const SCHEMA_VERSION: &[u8] = b"conv-cache-v1";
const DB_FILE_NAME: &str = "cache.sqlite3";
const MAX_PLAIN_RECORD_BYTES: usize = 16 * 1024 * 1024;
const MAX_READ_LIMIT: usize = 500;

static MONOTONIC_ACCESS_US: AtomicI64 = AtomicI64::new(0);

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct TailReadResult {
    pub items: Vec<Value>,
    pub earliest_turn_seq: Option<i64>,
    pub latest_turn_seq: Option<i64>,
    pub has_older_cached: bool,
    pub reached_start: bool,
    pub last_stream_cursor: i64,
}

impl TailReadResult {
    pub fn empty() -> Self {
        Self {
            items: Vec::new(),
            earliest_turn_seq: None,
            latest_turn_seq: None,
            has_older_cached: false,
            reached_start: false,
            last_stream_cursor: 0,
        }
    }
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct BeforeReadResult {
    pub hit_complete: bool,
    pub items: Vec<Value>,
    pub earliest_turn_seq: Option<i64>,
    pub has_older_cached: bool,
    pub reached_start: bool,
}

impl BeforeReadResult {
    pub fn miss() -> Self {
        Self {
            hit_complete: false,
            items: Vec::new(),
            earliest_turn_seq: None,
            has_older_cached: false,
            reached_start: false,
        }
    }
}

pub struct PutTurnsParams<'a> {
    pub project_id: &'a str,
    pub task_id: &'a str,
    pub session_id: &'a str,
    pub items: &'a [Value],
    pub range_start: Option<i64>,
    pub range_end: Option<i64>,
    pub reached_start: bool,
    pub stream_cursor: Option<i64>,
}

struct ConvCacheInner {
    conn: Connection,
    account_dek: KeyBytes,
}

pub struct ConvCacheHandle {
    scope_id: String,
    scope_dir: PathBuf,
    max_account_bytes: u64,
    inner: Mutex<Option<ConvCacheInner>>,
}

type RawTurnRow = (i64, Vec<u8>, Vec<u8>, Vec<u8>);

fn next_access_timestamp() -> i64 {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_micros().min(i64::MAX as u128) as i64)
        .unwrap_or(1);
    let mut prev = MONOTONIC_ACCESS_US.load(Ordering::Relaxed);
    loop {
        let next = if now > prev { now } else { prev.saturating_add(1) };
        match MONOTONIC_ACCESS_US.compare_exchange_weak(prev, next, Ordering::SeqCst, Ordering::Relaxed) {
            Ok(_) => return next,
            Err(actual) => prev = actual,
        }
    }
}

fn turn_aad(scope_id: &str, project_id: &str, task_id: &str, session_id: &str, turn_seq: i64) -> String {
    format!("v1|{scope_id}|{project_id}|{task_id}|{session_id}|turn|{turn_seq}")
}

fn tool_io_aad(scope_id: &str, project_id: &str, task_id: &str, session_id: &str, tool_call_id: &str) -> String {
    format!("v1|{scope_id}|{project_id}|{task_id}|{session_id}|tool_io|{tool_call_id}")
}

fn remove_db_files(db_path: &Path) {
    let _ = fs::remove_file(db_path);
    for suffix in ["-wal", "-shm"] {
        let mut p = db_path.as_os_str().to_os_string();
        p.push(suffix);
        let _ = fs::remove_file(PathBuf::from(p));
    }
}

fn remove_dir_with_retry(dir: &Path) -> Result<(), String> {
    if !dir.exists() {
        return Ok(());
    }
    for _ in 0..20 {
        match fs::remove_dir_all(dir) {
            Ok(()) => return Ok(()),
            Err(_) if !dir.exists() => return Ok(()),
            Err(_) => thread::sleep(Duration::from_millis(25)),
        }
    }
    if dir.exists() { Err("conv_cache_destroy_failed".into()) } else { Ok(()) }
}

fn init_schema(conn: &Connection) -> Result<(), String> {
    conn.execute_batch(
        "PRAGMA journal_mode = WAL;
         PRAGMA synchronous = NORMAL;
         PRAGMA secure_delete = ON;
         PRAGMA busy_timeout = 5000;
         CREATE TABLE IF NOT EXISTS scope_meta (key TEXT PRIMARY KEY, value BLOB NOT NULL);
         CREATE TABLE IF NOT EXISTS session_state (
             session_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, task_id TEXT NOT NULL,
             last_turn_seq INTEGER NOT NULL DEFAULT 0, last_stream_cursor INTEGER NOT NULL DEFAULT 0,
             last_accessed_at INTEGER NOT NULL, total_cipher_bytes INTEGER NOT NULL DEFAULT 0
         );
         CREATE INDEX IF NOT EXISTS idx_session_state_project ON session_state(project_id);
         CREATE INDEX IF NOT EXISTS idx_session_state_task ON session_state(task_id);
         CREATE INDEX IF NOT EXISTS idx_session_state_accessed ON session_state(last_accessed_at);
         CREATE TABLE IF NOT EXISTS cached_turns (
             session_id TEXT NOT NULL, turn_seq INTEGER NOT NULL, run_id TEXT NOT NULL,
             kind TEXT NOT NULL, nonce BLOB NOT NULL, tag BLOB NOT NULL, ciphertext BLOB NOT NULL,
             cipher_bytes INTEGER NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (session_id, turn_seq)
         );
         CREATE TABLE IF NOT EXISTS cached_ranges (
             session_id TEXT NOT NULL, start_seq INTEGER NOT NULL, end_seq INTEGER NOT NULL,
             reached_start INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (session_id, start_seq)
         );
         CREATE TABLE IF NOT EXISTS tool_io_cache (
             session_id TEXT NOT NULL, tool_call_id TEXT NOT NULL, nonce BLOB NOT NULL,
             tag BLOB NOT NULL, ciphertext BLOB NOT NULL, cipher_bytes INTEGER NOT NULL,
             last_accessed_at INTEGER NOT NULL, PRIMARY KEY (session_id, tool_call_id)
         );",
    )
    .map_err(|_| "conv_cache_init_failed".to_owned())
}

fn load_or_init_inner(
    db_path: &Path,
    scope_id: &str,
    device_kek: &[u8; conv_crypto::KEY_LEN],
) -> Result<ConvCacheInner, String> {
    try_open_inner(db_path, scope_id, device_kek).or_else(|_| {
        remove_db_files(db_path);
        try_open_inner(db_path, scope_id, device_kek)
    })
}

fn try_open_inner(
    db_path: &Path,
    scope_id: &str,
    device_kek: &[u8; conv_crypto::KEY_LEN],
) -> Result<ConvCacheInner, String> {
    let conn = Connection::open(db_path).map_err(|_| "conv_cache_open_failed")?;
    init_schema(&conn)?;
    let version: Option<Vec<u8>> = conn
        .query_row("SELECT value FROM scope_meta WHERE key = 'schema_version'", [], |r| r.get(0))
        .optional()
        .map_err(|_| "conv_cache_open_failed")?;
    let wrapped: Option<Vec<u8>> = conn
        .query_row("SELECT value FROM scope_meta WHERE key = 'wrapped_dek'", [], |r| r.get(0))
        .optional()
        .map_err(|_| "conv_cache_open_failed")?;
    let account_dek = match (version.as_deref(), wrapped.as_deref()) {
        (Some(ver), Some(blob)) if ver == SCHEMA_VERSION => unwrap_account_dek(device_kek, scope_id, blob)?,
        (None, None) => {
            let dek = random_key()?;
            let blob = wrap_account_dek(device_kek, scope_id, &dek)?;
            conn.execute(
                "INSERT INTO scope_meta(key, value) VALUES ('schema_version', ?1), ('wrapped_dek', ?2)",
                params![SCHEMA_VERSION, blob],
            )
            .map_err(|_| "conv_cache_init_failed")?;
            dek
        }
        _ => return Err("conv_cache_meta_corrupted".into()),
    };
    Ok(ConvCacheInner { conn, account_dek })
}

fn merge_ranges(
    mut items: Vec<(i64, i64, bool)>,
    new_range: Option<(i64, i64)>,
    reached_start: bool,
) -> Vec<(i64, i64, bool)> {
    if let Some((start, end)) = new_range.filter(|&(s, e)| s > 0 && e >= s) {
        items.push((start, end, reached_start));
    } else if reached_start {
        if let Some(first) = items.first_mut() {
            first.2 = true;
        } else {
            items.push((0, 0, true));
        }
    }
    items.sort_by_key(|(start, end, _)| (*start, *end));
    let mut merged: Vec<(i64, i64, bool)> = Vec::with_capacity(items.len());
    for (start, end, reached) in items {
        if let Some(last) = merged.last_mut() {
            if last.0 == 0 && last.1 == 0 && start == 1 {
                *last = (1, end, last.2 || reached);
            } else if last.1.saturating_add(1) >= start {
                last.1 = last.1.max(end);
                last.2 = last.2 || reached;
            } else {
                merged.push((start, end, reached));
            }
        } else {
            merged.push((start, end, reached));
        }
    }
    merged
}

fn update_ranges_tx(
    tx: &Transaction<'_>,
    session_id: &str,
    new_range: Option<(i64, i64)>,
    reached_start: bool,
) -> Result<(), String> {
    if new_range.is_none() && !reached_start {
        return Ok(());
    }
    let existing: Vec<(i64, i64, bool)> = {
        let mut stmt = tx
            .prepare("SELECT start_seq, end_seq, reached_start FROM cached_ranges WHERE session_id = ?1 ORDER BY start_seq ASC")
            .map_err(|_| "conv_cache_write_failed")?;
        let out = stmt
            .query_map([session_id], |r| Ok((r.get(0)?, r.get(1)?, r.get::<_, i64>(2)? != 0)))
            .map_err(|_| "conv_cache_write_failed")?
            .collect::<Result<_, _>>()
            .map_err(|_| "conv_cache_write_failed")?;
        out
    };
    tx.execute("DELETE FROM cached_ranges WHERE session_id = ?1", [session_id])
        .map_err(|_| "conv_cache_write_failed")?;
    for (start_seq, end_seq, reached) in merge_ranges(existing, new_range, reached_start) {
        tx.execute(
            "INSERT INTO cached_ranges(session_id, start_seq, end_seq, reached_start) VALUES (?1, ?2, ?3, ?4)",
            params![session_id, start_seq, end_seq, i64::from(reached)],
        )
        .map_err(|_| "conv_cache_write_failed")?;
    }
    Ok(())
}

fn purge_session_tx(tx: &Transaction<'_>, session_id: &str) -> Result<(), String> {
    for sql in [
        "DELETE FROM cached_turns WHERE session_id = ?1",
        "DELETE FROM cached_ranges WHERE session_id = ?1",
        "DELETE FROM tool_io_cache WHERE session_id = ?1",
        "DELETE FROM session_state WHERE session_id = ?1",
    ] {
        tx.execute(sql, [session_id]).map_err(|_| "conv_cache_purge_failed")?;
    }
    Ok(())
}

fn purge_session_conn(conn: &mut Connection, session_id: &str) -> Result<(), String> {
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate).map_err(|_| "conv_cache_purge_failed")?;
    purge_session_tx(&tx, session_id)?;
    tx.commit().map_err(|_| "conv_cache_purge_failed".to_owned())
}

fn refresh_and_evict_lru(tx: &Transaction<'_>, session_id: &str, max_account_bytes: u64) -> Result<(), String> {
    let total: i64 = tx
        .query_row(
            "SELECT (SELECT COALESCE(SUM(cipher_bytes), 0) FROM cached_turns WHERE session_id = ?1)
                  + (SELECT COALESCE(SUM(cipher_bytes), 0) FROM tool_io_cache WHERE session_id = ?1)",
            [session_id],
            |r| r.get(0),
        )
        .map_err(|_| "conv_cache_write_failed")?;
    tx.execute("UPDATE session_state SET total_cipher_bytes = ?1 WHERE session_id = ?2", params![total, session_id])
        .map_err(|_| "conv_cache_write_failed")?;
    let mut sum_all: i64 = tx
        .query_row("SELECT COALESCE(SUM(total_cipher_bytes), 0) FROM session_state", [], |r| r.get(0))
        .map_err(|_| "conv_cache_write_failed")?;
    let cap = i64::try_from(max_account_bytes).unwrap_or(i64::MAX);
    if sum_all <= cap {
        return Ok(());
    }
    let candidates: Vec<(String, i64)> = {
        let mut stmt = tx
            .prepare("SELECT session_id, total_cipher_bytes FROM session_state WHERE session_id != ?1 ORDER BY last_accessed_at ASC, session_id ASC")
            .map_err(|_| "conv_cache_write_failed")?;
        let out = stmt
            .query_map([session_id], |r| Ok((r.get(0)?, r.get(1)?)))
            .map_err(|_| "conv_cache_write_failed")?
            .collect::<Result<_, _>>()
            .map_err(|_| "conv_cache_write_failed")?;
        out
    };
    for (victim_id, victim_bytes) in candidates {
        if sum_all <= cap {
            break;
        }
        purge_session_tx(tx, &victim_id)?;
        sum_all = sum_all.saturating_sub(victim_bytes.max(0));
    }
    Ok(())
}

fn fetch_turn_rows(conn: &Connection, sql: &str, session_id: &str, low: i64, high: i64, limit: i64) -> Result<Vec<RawTurnRow>, String> {
    let mut stmt = conn.prepare(sql).map_err(|_| "conv_cache_read_failed")?;
    let out = stmt
        .query_map(params![session_id, low, high, limit], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)))
        .map_err(|_| "conv_cache_read_failed")?
        .collect::<Result<_, _>>()
        .map_err(|_| "conv_cache_read_failed".to_owned());
    out
}

fn decrypt_turn_rows(
    session_key: &[u8; conv_crypto::KEY_LEN],
    scope_id: &str,
    project_id: &str,
    task_id: &str,
    session_id: &str,
    rows: &[RawTurnRow],
) -> Result<Vec<Value>, String> {
    let mut items = Vec::with_capacity(rows.len());
    for (turn_seq, nonce, tag, ciphertext) in rows {
        let aad = turn_aad(scope_id, project_id, task_id, session_id, *turn_seq);
        let plain = open_and_decompress(session_key, aad.as_bytes(), nonce, tag, ciphertext, MAX_PLAIN_RECORD_BYTES)?;
        items.push(serde_json::from_slice(&plain).map_err(|_| "conv_cache_payload_corrupted")?);
    }
    Ok(items)
}

impl ConvCacheHandle {
    pub fn open(cache_root: &Path, canonical_base: &str, user_id: &str) -> Result<Self, String> {
        let device_kek = load_or_create_device_kek(cache_root)?;
        Self::open_with_kek(cache_root, compute_scope_id(canonical_base, user_id), device_kek, DEFAULT_MAX_ACCOUNT_BYTES)
    }

    pub fn open_with_kek(
        cache_root: &Path,
        scope_id: String,
        device_kek: KeyBytes,
        max_account_bytes: u64,
    ) -> Result<Self, String> {
        fs::create_dir_all(cache_root).map_err(|_| "conv_cache_open_failed")?;
        mark_not_content_indexed(cache_root);
        let scope_dir = cache_root.join(scope_dir_name(&scope_id));
        fs::create_dir_all(&scope_dir).map_err(|_| "conv_cache_open_failed")?;
        mark_not_content_indexed(&scope_dir);
        let inner = load_or_init_inner(&scope_dir.join(DB_FILE_NAME), &scope_id, &device_kek)?;
        Ok(Self { scope_id, scope_dir, max_account_bytes, inner: Mutex::new(Some(inner)) })
    }

    #[cfg(test)]
    pub fn scope_dir(&self) -> &Path {
        &self.scope_dir
    }

    #[cfg(test)]
    pub fn is_open(&self) -> bool {
        self.inner.lock().map(|g| g.is_some()).unwrap_or(false)
    }

    /// 清零卸载内存 `account_dek` 并关闭 SQLite 连接，保留磁盘加密文件。
    pub fn close(&self) {
        if let Ok(mut guard) = self.inner.lock() {
            drop(guard.take());
        }
    }

    /// 清零卸载内存密钥、关闭 SQLite 连接，并彻底删除整个 `<scope_hash>` 目录。
    pub fn close_and_destroy(&self) -> Result<(), String> {
        let mut guard = self.inner.lock().map_err(|_| "conv_cache_unavailable".to_owned())?;
        drop(guard.take());
        remove_dir_with_retry(&self.scope_dir)
    }

    pub fn destroy_scope_dir(cache_root: &Path, scope_id: &str) -> Result<(), String> {
        remove_dir_with_retry(&cache_root.join(scope_dir_name(scope_id)))
    }

    pub fn read_tail(&self, project_id: &str, task_id: &str, session_id: &str, limit: usize) -> Result<TailReadResult, String> {
        let limit = limit.min(MAX_READ_LIMIT);
        if limit == 0 {
            return Ok(TailReadResult::empty());
        }
        let mut guard = self.inner.lock().map_err(|_| "conv_cache_unavailable".to_owned())?;
        let Some(inner) = guard.as_mut() else {
            return Ok(TailReadResult::empty());
        };
        let state: Option<(String, String, i64)> = inner
            .conn
            .query_row("SELECT project_id, task_id, last_stream_cursor FROM session_state WHERE session_id = ?1", [session_id], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
            .optional()
            .map_err(|_| "conv_cache_read_failed")?;
        let Some((p, t, last_stream_cursor)) = state.filter(|(p, t, _)| p == project_id && t == task_id) else {
            return Ok(TailReadResult::empty());
        };
        let _ = (p, t);
        let _ = inner.conn.execute("UPDATE session_state SET last_accessed_at = ?1 WHERE session_id = ?2", params![next_access_timestamp(), session_id]);

        let latest_range: Option<(i64, i64, i64)> = inner
            .conn
            .query_row("SELECT start_seq, end_seq, reached_start FROM cached_ranges WHERE session_id = ?1 ORDER BY end_seq DESC LIMIT 1", [session_id], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
            .optional()
            .map_err(|_| "conv_cache_read_failed")?;
        let Some((r_start, r_end, r_reached_int)) = latest_range else {
            return Ok(TailReadResult { last_stream_cursor, ..TailReadResult::empty() });
        };
        let mut raw_rows = fetch_turn_rows(
            &inner.conn,
            "SELECT turn_seq, nonce, tag, ciphertext FROM cached_turns WHERE session_id = ?1 AND turn_seq >= ?2 AND turn_seq <= ?3 ORDER BY turn_seq DESC LIMIT ?4",
            session_id, r_start, r_end, (limit + 1) as i64,
        )?;
        let has_older_cached = raw_rows.len() > limit;
        if has_older_cached {
            raw_rows.truncate(limit);
        }
        raw_rows.reverse();
        let key = derive_session_key(&inner.account_dek, &self.scope_id, project_id, session_id);
        let Ok(items) = decrypt_turn_rows(&key, &self.scope_id, project_id, task_id, session_id, &raw_rows) else {
            let _ = purge_session_conn(&mut inner.conn, session_id);
            return Ok(TailReadResult::empty());
        };
        Ok(TailReadResult {
            items,
            earliest_turn_seq: raw_rows.first().map(|r| r.0),
            latest_turn_seq: raw_rows.last().map(|r| r.0),
            has_older_cached,
            reached_start: r_reached_int != 0 && !has_older_cached,
            last_stream_cursor,
        })
    }

    pub fn read_before(
        &self,
        project_id: &str,
        task_id: &str,
        session_id: &str,
        before_turn_seq: i64,
        limit: usize,
    ) -> Result<BeforeReadResult, String> {
        let limit = limit.min(MAX_READ_LIMIT);
        if limit == 0 {
            return Ok(BeforeReadResult::miss());
        }
        let mut guard = self.inner.lock().map_err(|_| "conv_cache_unavailable".to_owned())?;
        let Some(inner) = guard.as_mut() else {
            return Ok(BeforeReadResult::miss());
        };
        let matches_scope: bool = inner
            .conn
            .query_row("SELECT project_id, task_id FROM session_state WHERE session_id = ?1", [session_id], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))
            .optional()
            .map_err(|_| "conv_cache_read_failed")?
            .is_some_and(|(p, t)| p == project_id && t == task_id);
        if !matches_scope {
            return Ok(BeforeReadResult::miss());
        }
        let _ = inner.conn.execute("UPDATE session_state SET last_accessed_at = ?1 WHERE session_id = ?2", params![next_access_timestamp(), session_id]);

        if before_turn_seq <= 1 {
            let reached: bool = inner
                .conn
                .query_row("SELECT EXISTS(SELECT 1 FROM cached_ranges WHERE session_id = ?1 AND reached_start = 1)", [session_id], |r| r.get(0))
                .map_err(|_| "conv_cache_read_failed")?;
            return Ok(if reached {
                BeforeReadResult { hit_complete: true, reached_start: true, ..BeforeReadResult::miss() }
            } else {
                BeforeReadResult::miss()
            });
        }
        let covering: Option<(i64, i64)> = inner
            .conn
            .query_row(
                "SELECT start_seq, reached_start FROM cached_ranges WHERE session_id = ?1
                 AND ((start_seq <= ?2 AND end_seq >= ?2) OR (reached_start = 1 AND start_seq = ?3))
                 ORDER BY end_seq DESC LIMIT 1",
                params![session_id, before_turn_seq - 1, before_turn_seq],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()
            .map_err(|_| "conv_cache_read_failed")?;
        let Some((r_start, r_reached_int)) = covering else {
            return Ok(BeforeReadResult::miss());
        };
        let r_reached = r_reached_int != 0;
        let mut raw_rows = fetch_turn_rows(
            &inner.conn,
            "SELECT turn_seq, nonce, tag, ciphertext FROM cached_turns WHERE session_id = ?1 AND turn_seq >= ?2 AND turn_seq < ?3 ORDER BY turn_seq DESC LIMIT ?4",
            session_id, r_start, before_turn_seq, (limit + 1) as i64,
        )?;
        let has_older_cached = raw_rows.len() > limit;
        if has_older_cached {
            raw_rows.truncate(limit);
        }
        if raw_rows.len() < limit && !r_reached {
            return Ok(BeforeReadResult::miss());
        }
        raw_rows.reverse();
        let key = derive_session_key(&inner.account_dek, &self.scope_id, project_id, session_id);
        let Ok(items) = decrypt_turn_rows(&key, &self.scope_id, project_id, task_id, session_id, &raw_rows) else {
            let _ = purge_session_conn(&mut inner.conn, session_id);
            return Ok(BeforeReadResult::miss());
        };
        Ok(BeforeReadResult {
            hit_complete: true,
            items,
            earliest_turn_seq: raw_rows.first().map(|r| r.0),
            has_older_cached,
            reached_start: r_reached && !has_older_cached,
        })
    }

    pub fn put_turns(&self, params_in: PutTurnsParams<'_>) -> Result<(), String> {
        let mut guard = self.inner.lock().map_err(|_| "conv_cache_unavailable".to_owned())?;
        let Some(inner) = guard.as_mut() else {
            return Ok(());
        };
        let key = derive_session_key(&inner.account_dek, &self.scope_id, params_in.project_id, params_in.session_id);
        let tx = inner.conn.transaction_with_behavior(TransactionBehavior::Immediate).map_err(|_| "conv_cache_write_failed")?;
        let existing: Option<(String, String, i64, i64)> = tx
            .query_row("SELECT project_id, task_id, last_turn_seq, last_stream_cursor FROM session_state WHERE session_id = ?1", [params_in.session_id], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)))
            .optional()
            .map_err(|_| "conv_cache_write_failed")?;
        if let Some((ref p, ref t, _, _)) = existing {
            if p != params_in.project_id || t != params_in.task_id {
                return Err("conv_cache_session_scope_mismatch".into());
            }
        }
        let mut max_turn = existing.as_ref().map(|s| s.2).unwrap_or(0).max(params_in.range_end.unwrap_or(0));
        let max_cursor = existing.as_ref().map(|s| s.3).unwrap_or(0).max(params_in.stream_cursor.unwrap_or(0));
        for item in params_in.items {
            let Some(turn_seq) = item.get("turn_seq").and_then(Value::as_i64).filter(|&s| s > 0) else {
                continue;
            };
            let plain = Zeroizing::new(serde_json::to_vec(item).map_err(|_| "conv_cache_write_failed")?);
            let aad = turn_aad(&self.scope_id, params_in.project_id, params_in.task_id, params_in.session_id, turn_seq);
            let sealed = compress_and_seal(&key, aad.as_bytes(), &plain)?;
            tx.execute(
                "INSERT INTO cached_turns (session_id, turn_seq, run_id, kind, nonce, tag, ciphertext, cipher_bytes, created_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)
                 ON CONFLICT(session_id, turn_seq) DO UPDATE SET
                    run_id=excluded.run_id, kind=excluded.kind, nonce=excluded.nonce, tag=excluded.tag,
                    ciphertext=excluded.ciphertext, cipher_bytes=excluded.cipher_bytes, created_at=excluded.created_at",
                params![
                    params_in.session_id,
                    turn_seq,
                    item.get("run_id").and_then(Value::as_str).unwrap_or(""),
                    item.get("kind").and_then(Value::as_str).unwrap_or(""),
                    sealed.nonce.as_slice(),
                    sealed.tag.as_slice(),
                    sealed.ciphertext.as_slice(),
                    i64::try_from(sealed.ciphertext.len()).unwrap_or(i64::MAX),
                    item.get("created_at").and_then(Value::as_str).unwrap_or(""),
                ],
            )
            .map_err(|_| "conv_cache_write_failed")?;
            max_turn = max_turn.max(turn_seq);
        }
        let new_range = match (params_in.range_start, params_in.range_end) {
            (Some(s), Some(e)) if s > 0 && e >= s => Some((s, e)),
            _ => None,
        };
        update_ranges_tx(&tx, params_in.session_id, new_range, params_in.reached_start)?;
        tx.execute(
            "INSERT INTO session_state (session_id, project_id, task_id, last_turn_seq, last_stream_cursor, last_accessed_at, total_cipher_bytes)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, 0)
             ON CONFLICT(session_id) DO UPDATE SET
                last_turn_seq = MAX(session_state.last_turn_seq, excluded.last_turn_seq),
                last_stream_cursor = MAX(session_state.last_stream_cursor, excluded.last_stream_cursor),
                last_accessed_at = excluded.last_accessed_at",
            params![params_in.session_id, params_in.project_id, params_in.task_id, max_turn, max_cursor, next_access_timestamp()],
        )
        .map_err(|_| "conv_cache_write_failed")?;
        refresh_and_evict_lru(&tx, params_in.session_id, self.max_account_bytes)?;
        tx.commit().map_err(|_| "conv_cache_write_failed".to_owned())
    }

    pub fn read_tool_io(&self, project_id: &str, task_id: &str, session_id: &str, tool_call_id: &str) -> Result<Option<Value>, String> {
        let mut guard = self.inner.lock().map_err(|_| "conv_cache_unavailable".to_owned())?;
        let Some(inner) = guard.as_mut() else {
            return Ok(None);
        };
        let row: Option<(Vec<u8>, Vec<u8>, Vec<u8>)> = inner
            .conn
            .query_row("SELECT nonce, tag, ciphertext FROM tool_io_cache WHERE session_id = ?1 AND tool_call_id = ?2", params![session_id, tool_call_id], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
            .optional()
            .map_err(|_| "conv_cache_read_failed")?;
        let Some((nonce, tag, ciphertext)) = row else {
            return Ok(None);
        };
        let key = derive_session_key(&inner.account_dek, &self.scope_id, project_id, session_id);
        let aad = tool_io_aad(&self.scope_id, project_id, task_id, session_id, tool_call_id);
        let opened = open_and_decompress(&key, aad.as_bytes(), &nonce, &tag, &ciphertext, MAX_PLAIN_RECORD_BYTES)
            .and_then(|plain| serde_json::from_slice::<Value>(&plain).map_err(|_| "conv_cache_payload_corrupted".to_owned()));
        match opened {
            Ok(value) => {
                let now = next_access_timestamp();
                let _ = inner.conn.execute("UPDATE tool_io_cache SET last_accessed_at = ?1 WHERE session_id = ?2 AND tool_call_id = ?3", params![now, session_id, tool_call_id]);
                let _ = inner.conn.execute("UPDATE session_state SET last_accessed_at = ?1 WHERE session_id = ?2", params![now, session_id]);
                Ok(Some(value))
            }
            Err(_) => {
                let _ = inner.conn.execute("DELETE FROM tool_io_cache WHERE session_id = ?1 AND tool_call_id = ?2", params![session_id, tool_call_id]);
                Ok(None)
            }
        }
    }

    pub fn put_tool_io(&self, project_id: &str, task_id: &str, session_id: &str, tool_call_id: &str, payload: &Value) -> Result<(), String> {
        let mut guard = self.inner.lock().map_err(|_| "conv_cache_unavailable".to_owned())?;
        let Some(inner) = guard.as_mut() else {
            return Ok(());
        };
        let key = derive_session_key(&inner.account_dek, &self.scope_id, project_id, session_id);
        let plain = Zeroizing::new(serde_json::to_vec(payload).map_err(|_| "conv_cache_write_failed")?);
        let aad = tool_io_aad(&self.scope_id, project_id, task_id, session_id, tool_call_id);
        let sealed = compress_and_seal(&key, aad.as_bytes(), &plain)?;
        let now = next_access_timestamp();
        let tx = inner.conn.transaction_with_behavior(TransactionBehavior::Immediate).map_err(|_| "conv_cache_write_failed")?;
        if let Some((p, t)) = tx
            .query_row("SELECT project_id, task_id FROM session_state WHERE session_id = ?1", [session_id], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))
            .optional()
            .map_err(|_| "conv_cache_write_failed")?
        {
            if p != project_id || t != task_id {
                return Err("conv_cache_session_scope_mismatch".into());
            }
        }
        tx.execute(
            "INSERT INTO session_state (session_id, project_id, task_id, last_turn_seq, last_stream_cursor, last_accessed_at, total_cipher_bytes)
             VALUES (?1, ?2, ?3, 0, 0, ?4, 0)
             ON CONFLICT(session_id) DO UPDATE SET last_accessed_at = excluded.last_accessed_at",
            params![session_id, project_id, task_id, now],
        )
        .map_err(|_| "conv_cache_write_failed")?;
        tx.execute(
            "INSERT INTO tool_io_cache (session_id, tool_call_id, nonce, tag, ciphertext, cipher_bytes, last_accessed_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)
             ON CONFLICT(session_id, tool_call_id) DO UPDATE SET
                nonce=excluded.nonce, tag=excluded.tag, ciphertext=excluded.ciphertext,
                cipher_bytes=excluded.cipher_bytes, last_accessed_at=excluded.last_accessed_at",
            params![session_id, tool_call_id, sealed.nonce.as_slice(), sealed.tag.as_slice(), sealed.ciphertext.as_slice(), i64::try_from(sealed.ciphertext.len()).unwrap_or(i64::MAX), now],
        )
        .map_err(|_| "conv_cache_write_failed")?;
        refresh_and_evict_lru(&tx, session_id, self.max_account_bytes)?;
        tx.commit().map_err(|_| "conv_cache_write_failed".to_owned())
    }

    pub fn purge_project(&self, project_id: &str) -> Result<(), String> {
        self.purge_by_sql("SELECT session_id FROM session_state WHERE project_id = ?1", project_id)
    }

    pub fn purge_task(&self, task_id: &str) -> Result<(), String> {
        self.purge_by_sql("SELECT session_id FROM session_state WHERE task_id = ?1", task_id)
    }

    pub fn purge_session(&self, session_id: &str) -> Result<(), String> {
        let mut guard = self.inner.lock().map_err(|_| "conv_cache_unavailable".to_owned())?;
        let Some(inner) = guard.as_mut() else {
            return Ok(());
        };
        purge_session_conn(&mut inner.conn, session_id)
    }

    fn purge_by_sql(&self, sql: &str, value: &str) -> Result<(), String> {
        let mut guard = self.inner.lock().map_err(|_| "conv_cache_unavailable".to_owned())?;
        let Some(inner) = guard.as_mut() else {
            return Ok(());
        };
        let tx = inner.conn.transaction_with_behavior(TransactionBehavior::Immediate).map_err(|_| "conv_cache_purge_failed")?;
        let session_ids: Vec<String> = {
            let mut stmt = tx.prepare(sql).map_err(|_| "conv_cache_purge_failed")?;
            let out = stmt
                .query_map([value], |r| r.get(0))
                .map_err(|_| "conv_cache_purge_failed")?
                .collect::<Result<_, _>>()
                .map_err(|_| "conv_cache_purge_failed")?;
            out
        };
        for sid in session_ids {
            purge_session_tx(&tx, &sid)?;
        }
        tx.commit().map_err(|_| "conv_cache_purge_failed".to_owned())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::sync::atomic::AtomicU64;

    static TEST_DIR_SEQ: AtomicU64 = AtomicU64::new(1);

    struct TempDirGuard(PathBuf);
    impl TempDirGuard {
        fn new(prefix: &str) -> Self {
            let path = std::env::temp_dir().join(format!(
                "cloudhelm-{prefix}-{}-{}",
                std::process::id(),
                TEST_DIR_SEQ.fetch_add(1, Ordering::Relaxed)
            ));
            fs::create_dir_all(&path).unwrap();
            Self(path)
        }
        fn path(&self) -> &Path {
            &self.0
        }
    }
    impl Drop for TempDirGuard {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn sample_turn(session_id: &str, turn_seq: i64, text: &str) -> Value {
        json!({
            "session_id": session_id,
            "turn_seq": turn_seq,
            "run_id": format!("run-{}", (turn_seq - 1) / 10 + 1),
            "kind": if turn_seq % 2 == 1 { "user_message" } else { "assistant_text" },
            "input_id": null,
            "tool_call_id": null,
            "child_session_id": null,
            "payload": { "text": text },
            "created_at": format!("2026-12-29T08:00:{:02}Z", turn_seq % 60),
        })
    }

    fn open_test_cache(root: &Path, account: &str, kek: &KeyBytes, cap: u64) -> ConvCacheHandle {
        let scope_id = conv_crypto::compute_scope_id_from_account(account);
        ConvCacheHandle::open_with_kek(root, scope_id, Zeroizing::new(**kek), cap).expect("打开测试缓存应成功")
    }

    #[test]
    fn put_read_tail_read_before_and_range_merge_with_holes() {
        let dir = TempDirGuard::new("conv-range");
        let kek = random_key().unwrap();
        let cache = open_test_cache(dir.path(), "https://hub.example.test|u1", &kek, DEFAULT_MAX_ACCOUNT_BYTES);

        assert_eq!(cache.read_tail("p1", "t1", "s1", 20).unwrap(), TailReadResult::empty());
        assert_eq!(cache.read_before("p1", "t1", "s1", 10, 5).unwrap(), BeforeReadResult::miss());

        let batch_high: Vec<Value> = (11..=20).map(|s| sample_turn("s1", s, &format!("msg-{s}"))).collect();
        cache.put_turns(PutTurnsParams {
            project_id: "p1", task_id: "t1", session_id: "s1", items: &batch_high,
            range_start: Some(11), range_end: Some(20), reached_start: false, stream_cursor: Some(450),
        }).unwrap();

        let tail = cache.read_tail("p1", "t1", "s1", 4).unwrap();
        assert_eq!((tail.items.len(), tail.earliest_turn_seq, tail.latest_turn_seq), (4, Some(17), Some(20)));
        assert!(tail.has_older_cached && !tail.reached_start && tail.last_stream_cursor == 450);

        let page1 = cache.read_before("p1", "t1", "s1", 17, 4).unwrap();
        assert!(page1.hit_complete && page1.items.len() == 4 && page1.earliest_turn_seq == Some(13));
        assert!(page1.has_older_cached && !page1.reached_start);

        // 写入 [1..=6]（reached_start=true）制造 [7..=10] 空洞
        let batch_low: Vec<Value> = (1..=6).map(|s| sample_turn("s1", s, &format!("msg-{s}"))).collect();
        cache.put_turns(PutTurnsParams {
            project_id: "p1", task_id: "t1", session_id: "s1", items: &batch_low,
            range_start: Some(1), range_end: Some(6), reached_start: true, stream_cursor: Some(120),
        }).unwrap();

        // 遇空洞必须返回 miss
        let miss = cache.read_before("p1", "t1", "s1", 13, 4).unwrap();
        assert!(!miss.hit_complete && miss.items.is_empty());

        // 补齐空洞 [7..=10] 后自动合并为 [1..=20, reached_start=true]
        let batch_mid: Vec<Value> = (7..=10).map(|s| sample_turn("s1", s, &format!("msg-{s}"))).collect();
        cache.put_turns(PutTurnsParams {
            project_id: "p1", task_id: "t1", session_id: "s1", items: &batch_mid,
            range_start: Some(7), range_end: Some(10), reached_start: false, stream_cursor: None,
        }).unwrap();

        let bridged = cache.read_before("p1", "t1", "s1", 13, 4).unwrap();
        assert!(bridged.hit_complete && bridged.items.len() == 4 && bridged.earliest_turn_seq == Some(9));
        assert!(bridged.has_older_cached && !bridged.reached_start);

        // 到达 reached_start=true 时不足一页也完整命中
        let start_page = cache.read_before("p1", "t1", "s1", 4, 10).unwrap();
        assert!(start_page.hit_complete && start_page.items.len() == 3 && start_page.earliest_turn_seq == Some(1));
        assert!(!start_page.has_older_cached && start_page.reached_start);

        // 重叠区间 [18..=22] 追加平滑合并
        let overlap: Vec<Value> = (18..=22).map(|s| sample_turn("s1", s, &format!("msg-{s}-v2"))).collect();
        cache.put_turns(PutTurnsParams {
            project_id: "p1", task_id: "t1", session_id: "s1", items: &overlap,
            range_start: Some(18), range_end: Some(22), reached_start: false, stream_cursor: Some(500),
        }).unwrap();
        let tail_all = cache.read_tail("p1", "t1", "s1", 50).unwrap();
        assert_eq!((tail_all.items.len(), tail_all.earliest_turn_seq, tail_all.latest_turn_seq), (22, Some(1), Some(22)));
        assert!(!tail_all.has_older_cached && tail_all.reached_start && tail_all.last_stream_cursor == 500);
        assert_eq!(tail_all.items[21]["payload"]["text"], "msg-22-v2");
    }

    #[test]
    fn sqlite_files_contain_no_plaintext_and_corrupted_session_self_heals() {
        let dir = TempDirGuard::new("conv-cipher");
        let kek = random_key().unwrap();
        let secret_marker = "CLOUDHELM_UNIQUE_SECRET_CONVERSATION_MARKER_987654321";
        let tool_marker = "CLOUDHELM_UNIQUE_TOOL_IO_OUTPUT_MARKER_123456789";

        let cache = open_test_cache(dir.path(), "https://hub.example.test|u1", &kek, DEFAULT_MAX_ACCOUNT_BYTES);
        cache.put_turns(PutTurnsParams {
            project_id: "p1", task_id: "t1", session_id: "s-enc", items: &[sample_turn("s-enc", 1, secret_marker)],
            range_start: Some(1), range_end: Some(1), reached_start: true, stream_cursor: Some(10),
        }).unwrap();
        cache.put_tool_io("p1", "t1", "s-enc", "tc-1", &json!({ "output": tool_marker, "ok": true })).unwrap();
        assert_eq!(cache.read_tool_io("p1", "t1", "s-enc", "tc-1").unwrap().unwrap()["output"], tool_marker);

        let scope_dir = cache.scope_dir().to_path_buf();
        cache.close();
        assert!(!cache.is_open());

        for entry in fs::read_dir(&scope_dir).unwrap() {
            let path = entry.unwrap().path();
            if path.is_file() {
                let bytes = fs::read(&path).unwrap();
                assert!(!bytes.windows(secret_marker.len()).any(|w| w == secret_marker.as_bytes()));
                assert!(!bytes.windows(tool_marker.len()).any(|w| w == tool_marker.as_bytes()));
            }
        }

        let reopened = open_test_cache(dir.path(), "https://hub.example.test|u1", &kek, DEFAULT_MAX_ACCOUNT_BYTES);
        assert_eq!(reopened.read_tail("p1", "t1", "s-enc", 10).unwrap().items[0]["payload"]["text"], secret_marker);

        // 篡改密文后 read_tail 应自愈清空损坏会话并返回空缓存
        {
            let guard = reopened.inner.lock().unwrap();
            guard.as_ref().unwrap().conn.execute(
                "UPDATE cached_turns SET ciphertext = X'deadbeef' WHERE session_id = 's-enc' AND turn_seq = 1",
                [],
            ).unwrap();
        }
        assert_eq!(reopened.read_tail("p1", "t1", "s-enc", 10).unwrap(), TailReadResult::empty());
        let remain: i64 = reopened.inner.lock().unwrap().as_ref().unwrap().conn
            .query_row("SELECT COUNT(*) FROM cached_turns WHERE session_id = 's-enc'", [], |r| r.get(0))
            .unwrap();
        assert_eq!(remain, 0);
    }

    #[test]
    fn account_isolation_destroy_scope_purge_and_lru_eviction() {
        let dir = TempDirGuard::new("conv-iso");
        let kek = random_key().unwrap();

        let cache_a = open_test_cache(dir.path(), "https://hub.example.test|alice", &kek, DEFAULT_MAX_ACCOUNT_BYTES);
        let cache_b = open_test_cache(dir.path(), "https://hub.example.test|bob", &kek, DEFAULT_MAX_ACCOUNT_BYTES);
        assert_ne!(cache_a.scope_dir(), cache_b.scope_dir());

        cache_a.put_turns(PutTurnsParams {
            project_id: "p1", task_id: "t1", session_id: "s-shared", items: &[sample_turn("s-shared", 1, "alice-only")],
            range_start: Some(1), range_end: Some(1), reached_start: true, stream_cursor: Some(1),
        }).unwrap();
        assert!(cache_b.read_tail("p1", "t1", "s-shared", 10).unwrap().items.is_empty());

        let (alice_dir, bob_dir) = (cache_a.scope_dir().to_path_buf(), cache_b.scope_dir().to_path_buf());
        cache_a.close();
        cache_b.close();
        fs::copy(alice_dir.join(DB_FILE_NAME), bob_dir.join(DB_FILE_NAME)).unwrap();
        let bob_reopened = open_test_cache(dir.path(), "https://hub.example.test|bob", &kek, DEFAULT_MAX_ACCOUNT_BYTES);
        assert!(bob_reopened.read_tail("p1", "t1", "s-shared", 10).unwrap().items.is_empty());

        bob_reopened.close_and_destroy().unwrap();
        assert!(!bob_dir.exists());

        let cache_p = open_test_cache(dir.path(), "https://hub.example.test|purge-user", &kek, DEFAULT_MAX_ACCOUNT_BYTES);
        for (p, t, s) in [("p1", "t1", "s1"), ("p1", "t1", "s2"), ("p1", "t2", "s3"), ("p2", "t3", "s4")] {
            cache_p.put_turns(PutTurnsParams {
                project_id: p, task_id: t, session_id: s, items: &[sample_turn(s, 1, "data")],
                range_start: Some(1), range_end: Some(1), reached_start: true, stream_cursor: Some(1),
            }).unwrap();
        }
        cache_p.purge_session("s1").unwrap();
        assert!(cache_p.read_tail("p1", "t1", "s1", 5).unwrap().items.is_empty());
        assert_eq!(cache_p.read_tail("p1", "t1", "s2", 5).unwrap().items.len(), 1);
        cache_p.purge_task("t1").unwrap();
        assert!(cache_p.read_tail("p1", "t1", "s2", 5).unwrap().items.is_empty());
        assert_eq!(cache_p.read_tail("p1", "t2", "s3", 5).unwrap().items.len(), 1);
        cache_p.purge_project("p1").unwrap();
        assert!(cache_p.read_tail("p1", "t2", "s3", 5).unwrap().items.is_empty());
        assert_eq!(cache_p.read_tail("p2", "t3", "s4", 5).unwrap().items.len(), 1);

        // LRU 淘汰：精确按两会话密文总和之上、三会话之下设限，确保仅淘汰最久未访问的 s-mid
        let payload = |seed: u8| -> String {
            (0..320usize)
                .map(|i| format!("{:02x}", seed.wrapping_mul(37).wrapping_add((i * 19) as u8) ^ ((i >> 3) as u8)))
                .collect()
        };
        let probe = open_test_cache(dir.path(), "https://hub.example.test|lru-probe", &kek, DEFAULT_MAX_ACCOUNT_BYTES);
        probe.put_turns(PutTurnsParams {
            project_id: "p1", task_id: "t1", session_id: "s-probe", items: &[sample_turn("s-probe", 1, &payload(1))],
            range_start: Some(1), range_end: Some(1), reached_start: true, stream_cursor: Some(1),
        }).unwrap();
        let single_bytes: i64 = probe.inner.lock().unwrap().as_ref().unwrap().conn
            .query_row("SELECT total_cipher_bytes FROM session_state WHERE session_id = 's-probe'", [], |r| r.get(0))
            .unwrap();
        assert!(single_bytes > 200);
        let cap = (single_bytes as u64) * 2 + (single_bytes as u64) / 2;

        let lru = open_test_cache(dir.path(), "https://hub.example.test|lru-user", &kek, cap);
        for (sid, seed) in [("s-old", 1u8), ("s-mid", 2u8)] {
            lru.put_turns(PutTurnsParams {
                project_id: "p1", task_id: "t1", session_id: sid, items: &[sample_turn(sid, 1, &payload(seed))],
                range_start: Some(1), range_end: Some(1), reached_start: true, stream_cursor: Some(1),
            }).unwrap();
        }
        // 访问 s-old 刷新其 last_accessed_at，再写入 s-new 触发超额淘汰 -> 淘汰 s-mid，保留 s-old 和 s-new
        assert_eq!(lru.read_tail("p1", "t1", "s-old", 5).unwrap().items.len(), 1);
        lru.put_turns(PutTurnsParams {
            project_id: "p1", task_id: "t1", session_id: "s-new", items: &[sample_turn("s-new", 1, &payload(3))],
            range_start: Some(1), range_end: Some(1), reached_start: true, stream_cursor: Some(1),
        }).unwrap();

        assert!(lru.read_tail("p1", "t1", "s-mid", 5).unwrap().items.is_empty(), "最久未访问会话 s-mid 应被淘汰");
        assert_eq!(lru.read_tail("p1", "t1", "s-old", 5).unwrap().items.len(), 1);
        assert_eq!(lru.read_tail("p1", "t1", "s-new", 5).unwrap().items.len(), 1);
    }
}
