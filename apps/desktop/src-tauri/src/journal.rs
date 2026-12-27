//! 按 Hub 与用户隔离的未确认命令账本：复用单一持久 SQLite 连接并在阻塞线程池上执行。

use crate::bridge::{HubRequest, Reply};
use rusqlite::{params, Connection, OptionalExtension};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use tauri::{AppHandle, Manager};

#[derive(Clone, Default)]
pub struct JournalStore {
    conn: Arc<Mutex<Option<Connection>>>,
}

impl JournalStore {
    fn db_path(app: &AppHandle) -> Result<PathBuf, String> {
        let directory = app.path().app_data_dir().map_err(|_| "command_journal_unavailable")?;
        std::fs::create_dir_all(&directory).map_err(|_| "command_journal_unavailable")?;
        Ok(directory.join("commands.sqlite3"))
    }

    fn init_connection(path: Option<&PathBuf>) -> Result<Connection, String> {
        let db = match path {
            Some(file) => Connection::open(file).map_err(|_| "command_journal_unavailable")?,
            None => Connection::open_in_memory().map_err(|_| "command_journal_unavailable")?,
        };
        db.execute_batch(
            "PRAGMA journal_mode=WAL;
             PRAGMA synchronous=FULL;
             PRAGMA busy_timeout=5000;
             CREATE TABLE IF NOT EXISTS pending_commands (
                 account TEXT NOT NULL,
                 key TEXT NOT NULL,
                 request TEXT NOT NULL,
                 PRIMARY KEY(account, key)
             );
             CREATE TABLE IF NOT EXISTS command_receipts (
                 account TEXT NOT NULL,
                 key TEXT NOT NULL,
                 reply TEXT NOT NULL,
                 PRIMARY KEY(account, key)
             );",
        )
        .map_err(|_| "command_journal_unavailable")?;
        Ok(db)
    }

    fn with_connection<T>(
        &self,
        path: Option<PathBuf>,
        action: impl FnOnce(&mut Connection) -> Result<T, String>,
    ) -> Result<T, String> {
        let mut guard = self.conn.lock().map_err(|_| "command_journal_unavailable")?;
        if guard.is_none() {
            *guard = Some(Self::init_connection(path.as_ref())?);
        }
        let db = guard.as_mut().ok_or("command_journal_unavailable")?;
        action(db)
    }

    async fn run_blocking<T: Send + 'static>(
        &self,
        path: Option<PathBuf>,
        action: impl FnOnce(&mut Connection) -> Result<T, String> + Send + 'static,
    ) -> Result<T, String> {
        let store = self.clone();
        tauri::async_runtime::spawn_blocking(move || store.with_connection(path, action))
            .await
            .map_err(|_| "command_journal_unavailable".to_owned())?
    }

    pub async fn load(&self, app: &AppHandle, account: String) -> Result<Vec<HubRequest>, String> {
        let path = Self::db_path(app)?;
        self.load_at(Some(path), account).await
    }

    pub async fn prepare(
        &self,
        app: &AppHandle,
        account: String,
        request: HubRequest,
        key: String,
    ) -> Result<(), String> {
        let path = Self::db_path(app)?;
        self.prepare_at(Some(path), account, request, key).await
    }

    pub async fn get(&self, app: &AppHandle, account: String, key: String) -> Result<HubRequest, String> {
        let path = Self::db_path(app)?;
        self.get_at(Some(path), account, key).await
    }

    pub async fn record(
        &self,
        app: &AppHandle,
        account: String,
        key: String,
        command_id: String,
        reply: Reply,
    ) -> Result<Reply, String> {
        let path = Self::db_path(app)?;
        self.record_at(Some(path), account, key, command_id, reply).await
    }

    pub async fn record_rejection(
        &self,
        app: &AppHandle,
        account: String,
        key: String,
        code: String,
        reply: Reply,
    ) -> Result<Reply, String> {
        let path = Self::db_path(app)?;
        self.record_rejection_at(Some(path), account, key, code, reply).await
    }

    pub async fn settle(&self, app: &AppHandle, account: String, key: String) -> Result<(), String> {
        let path = Self::db_path(app)?;
        self.settle_at(Some(path), account, key).await
    }

    async fn load_at(&self, path: Option<PathBuf>, account: String) -> Result<Vec<HubRequest>, String> {
        self.run_blocking(path, move |db| {
            let mut statement = db
                .prepare("SELECT request FROM pending_commands WHERE account=?1 ORDER BY rowid LIMIT 101")
                .map_err(|_| "command_journal_unavailable")?;
            let rows = statement
                .query_map([&account], |row| row.get::<_, String>(0))
                .map_err(|_| "command_journal_unavailable")?;
            let mut result = Vec::new();
            for row in rows {
                let value = row.map_err(|_| "command_journal_unavailable")?;
                result.push(serde_json::from_str(&value).map_err(|_| "command_journal_invalid")?);
            }
            if result.len() > 100 {
                return Err("command_journal_full".into());
            }
            Ok(result)
        })
        .await
    }

    async fn prepare_at(
        &self,
        path: Option<PathBuf>,
        account: String,
        request: HubRequest,
        key: String,
    ) -> Result<(), String> {
        self.run_blocking(path, move |db| {
            let tx = db
                .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
                .map_err(|_| "command_journal_unavailable")?;
            let previous: Option<String> = tx
                .query_row(
                    "SELECT request FROM pending_commands WHERE account=?1 AND key=?2",
                    params![account, key],
                    |row| row.get(0),
                )
                .optional()
                .map_err(|_| "command_journal_unavailable")?;
            if let Some(previous) = previous {
                let previous: HubRequest =
                    serde_json::from_str(&previous).map_err(|_| "command_journal_invalid")?;
                return Err(if previous == request {
                    "original_command_unresolved"
                } else {
                    "idempotency_digest_conflict"
                }
                .into());
            }
            let count: i64 = tx
                .query_row(
                    "SELECT count(*) FROM pending_commands WHERE account=?1",
                    [&account],
                    |row| row.get(0),
                )
                .map_err(|_| "command_journal_unavailable")?;
            if count >= 100 {
                return Err("command_journal_full".into());
            }
            let value = serde_json::to_string(&request).map_err(|_| "command_invalid")?;
            tx.execute(
                "INSERT OR IGNORE INTO pending_commands(account,key,request) VALUES (?1,?2,?3)",
                params![account, key, value],
            )
            .map_err(|_| "command_journal_unavailable")?;
            tx.commit().map_err(|_| "command_journal_unavailable".to_owned())
        })
        .await
    }

    async fn get_at(&self, path: Option<PathBuf>, account: String, key: String) -> Result<HubRequest, String> {
        self.run_blocking(path, move |db| {
            let request: String = db
                .query_row(
                    "SELECT request FROM pending_commands WHERE account=?1 AND key=?2",
                    params![account, key],
                    |row| row.get(0),
                )
                .optional()
                .map_err(|_| "command_journal_unavailable")?
                .ok_or("original_command_unavailable")?;
            serde_json::from_str(&request).map_err(|_| "command_journal_invalid".to_owned())
        })
        .await
    }

    async fn record_at(
        &self,
        path: Option<PathBuf>,
        account: String,
        key: String,
        command_id: String,
        reply: Reply,
    ) -> Result<Reply, String> {
        self.run_blocking(path, move |db| {
            let tx = db
                .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
                .map_err(|_| "command_journal_unavailable")?;
            let value = serde_json::to_string(&reply).map_err(|_| "command_journal_invalid")?;
            let count = tx
                .execute(
                    "INSERT OR IGNORE INTO command_receipts(account,key,reply)
                     SELECT account,key,?3 FROM pending_commands WHERE account=?1 AND key=?2",
                    params![account, key, value],
                )
                .map_err(|_| "command_journal_unavailable")?;
            let stored: Option<String> = tx
                .query_row(
                    "SELECT reply FROM command_receipts WHERE account=?1 AND key=?2",
                    params![account, key],
                    |row| row.get(0),
                )
                .optional()
                .map_err(|_| "command_journal_unavailable")?;
            if count == 0 && stored.is_none() {
                return Err("original_command_unavailable".into());
            }
            let stored: Reply = serde_json::from_str(&stored.ok_or("command_journal_invalid")?)
                .map_err(|_| "command_journal_invalid")?;
            if crate::bridge::registered_command_id(&stored) != Some(command_id.as_str()) {
                return Err("original_receipt_conflict".into());
            }
            tx.commit().map_err(|_| "command_journal_unavailable")?;
            Ok(stored)
        })
        .await
    }

    async fn record_rejection_at(
        &self,
        path: Option<PathBuf>,
        account: String,
        key: String,
        code: String,
        reply: Reply,
    ) -> Result<Reply, String> {
        self.run_blocking(path, move |db| {
            let tx = db
                .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
                .map_err(|_| "command_journal_unavailable")?;
            let value = serde_json::to_string(&reply).map_err(|_| "command_journal_invalid")?;
            let count = tx
                .execute(
                    "INSERT OR IGNORE INTO command_receipts(account,key,reply)
                     SELECT account,key,?3 FROM pending_commands WHERE account=?1 AND key=?2",
                    params![account, key, value],
                )
                .map_err(|_| "command_journal_unavailable")?;
            let stored: Option<String> = tx
                .query_row(
                    "SELECT reply FROM command_receipts WHERE account=?1 AND key=?2",
                    params![account, key],
                    |row| row.get(0),
                )
                .optional()
                .map_err(|_| "command_journal_unavailable")?;
            if count == 0 && stored.is_none() {
                return Err("original_command_unavailable".into());
            }
            let stored: Reply = serde_json::from_str(&stored.ok_or("command_journal_invalid")?)
                .map_err(|_| "command_journal_invalid")?;
            if crate::bridge::confirmed_rejection_code(&stored) != Some(code.as_str()) {
                return Err("original_receipt_conflict".into());
            }
            tx.commit().map_err(|_| "command_journal_unavailable")?;
            Ok(stored)
        })
        .await
    }

    async fn settle_at(&self, path: Option<PathBuf>, account: String, key: String) -> Result<(), String> {
        self.run_blocking(path, move |db| {
            let tx = db
                .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
                .map_err(|_| "command_journal_unavailable")?;
            let pending: bool = tx
                .query_row(
                    "SELECT EXISTS(SELECT 1 FROM pending_commands WHERE account=?1 AND key=?2)",
                    params![account, key],
                    |row| row.get(0),
                )
                .map_err(|_| "command_journal_unavailable")?;
            let receipt: bool = tx
                .query_row(
                    "SELECT EXISTS(SELECT 1 FROM command_receipts WHERE account=?1 AND key=?2)",
                    params![account, key],
                    |row| row.get(0),
                )
                .map_err(|_| "command_journal_unavailable")?;
            if pending && !receipt {
                return Err("command_unconfirmed".into());
            }
            tx.execute(
                "DELETE FROM pending_commands WHERE account=?1 AND key=?2",
                params![account, key],
            )
            .map_err(|_| "command_journal_unavailable")?;
            tx.execute(
                "DELETE FROM command_receipts WHERE account=?1 AND key=?2",
                params![account, key],
            )
            .map_err(|_| "command_journal_unavailable")?;
            tx.commit().map_err(|_| "command_journal_unavailable".to_owned())
        })
        .await
    }
}

#[cfg(test)]
mod tests {
    use super::JournalStore;
    use crate::bridge::{HubRequest, Reply};
    use serde_json::json;

    #[test]
    fn reuses_persistent_sqlite_connection_across_async_lifecycle() {
        let store = JournalStore::default();
        let req = HubRequest {
            method: "POST".into(),
            route: "/api/projects/p1/tasks".into(),
            body: Some(json!({ "title": "示例任务" })),
            idempotency_key: Some("k-1".into()),
        };

        tauri::async_runtime::block_on(async {
            // 首次写入惰性建立内存持久连接；若后续重开连接，内存库数据会丢失，从而直接验证连接复用。
            store.prepare_at(None, "acct-1".into(), req.clone(), "k-1".into()).await.unwrap();
            let loaded = store.load_at(None, "acct-1".into()).await.unwrap();
            assert_eq!(loaded, vec![req.clone()]);

            // 相同键重投必须报 original_command_unresolved；异摘要重投报 idempotency_digest_conflict
            assert_eq!(
                store.prepare_at(None, "acct-1".into(), req.clone(), "k-1".into()).await.err().as_deref(),
                Some("original_command_unresolved")
            );
            let mut altered = req.clone();
            altered.body = Some(json!({ "title": "篡改任务" }));
            assert_eq!(
                store.prepare_at(None, "acct-1".into(), altered, "k-1".into()).await.err().as_deref(),
                Some("idempotency_digest_conflict")
            );

            // 未确认回执前不能 settle
            assert_eq!(
                store.settle_at(None, "acct-1".into(), "k-1".into()).await.err().as_deref(),
                Some("command_unconfirmed")
            );

            // 记录带显式命令确认头与影响域的回执，随后可正常 settle
            let reply = Reply {
                status: 201,
                body: json!({ "task_id": "t-1" }),
                command_id: Some("cmd-99".into()),
                affected_domains: vec!["tasks".into(), "overview".into()],
                affected_binding_ids: vec![],
            };
            let stored = store
                .record_at(None, "acct-1".into(), "k-1".into(), "cmd-99".into(), reply)
                .await
                .unwrap();
            assert_eq!(stored.command_id.as_deref(), Some("cmd-99"));
            assert_eq!(stored.affected_domains, vec!["tasks", "overview"]);

            store.settle_at(None, "acct-1".into(), "k-1".into()).await.unwrap();
            assert!(store.load_at(None, "acct-1".into()).await.unwrap().is_empty());

            // 确认拒绝也可以在记录后正常结算（含中文 message 与 hint）
            store.prepare_at(None, "acct-1".into(), req.clone(), "k-2".into()).await.unwrap();
            let rej_reply = Reply {
                status: 409,
                body: json!({
                    "code": "deployment_plan_stale",
                    "message": "当前部署计划已过时",
                    "hint": "请重新生成计划后再批准。",
                    "blocking_object_ids": ["plan-1"],
                }),
                command_id: None,
                affected_domains: vec![],
                affected_binding_ids: vec![],
            };
            let stored_rej = store
                .record_rejection_at(None, "acct-1".into(), "k-2".into(), "deployment_plan_stale".into(), rej_reply)
                .await
                .unwrap();
            assert_eq!(stored_rej.status, 409);
            store.settle_at(None, "acct-1".into(), "k-2".into()).await.unwrap();
            assert!(store.load_at(None, "acct-1".into()).await.unwrap().is_empty());
        });
    }
}
