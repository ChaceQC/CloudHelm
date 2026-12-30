//! 多账户清单持久化（`accounts.json`）与 Windows 凭据管理器（keyring）长刷新令牌存储。
//!
//! 约束：
//! - `accounts.json` 仅保存公开账号元数据与登录偏好，严禁写入任何访问令牌或刷新令牌；
//! - 所有清单写操作采用“同目录临时文件 + 落盘刷写 + 原子替换”并串行加锁；
//! - 刷新令牌统一按 `service = "com.cloudhelm.desktop"`、`key = "refresh:{account_id}"` 存取。

use crate::conv_crypto::compute_scope_id_from_account;
use serde::{Deserialize, Serialize};
use std::{
    cmp::Ordering as CmpOrdering,
    fs::{self, File},
    io::{ErrorKind, Write},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicU64, Ordering},
        Mutex,
    },
    time::{SystemTime, UNIX_EPOCH},
};
use tauri::{AppHandle, Manager};

pub const ACCOUNTS_SCHEMA_VERSION: u32 = 1;
pub const KEYRING_SERVICE: &str = "com.cloudhelm.desktop";
const ACCOUNTS_FILE_NAME: &str = "accounts.json";

static ACCOUNTS_FILE_LOCK: Mutex<()> = Mutex::new(());
static TMP_FILE_SEQ: AtomicU64 = AtomicU64::new(1);

/// 暴露给前端的已保存账号视图（字段全用 snake_case）。
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct SavedAccount {
    pub account_id: String,
    pub base_url: String,
    pub dev_loopback: bool,
    pub user_id: String,
    pub username: Option<String>,
    pub display_name: String,
    pub last_used_at: String,
    pub auto_login: bool,
    pub has_saved_session: bool,
}

/// 持久化至 `accounts.json` 的账号元数据（不包含任何令牌）。
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct StoredAccount {
    pub account_id: String,
    pub base_url: String,
    pub dev_loopback: bool,
    pub user_id: String,
    pub username: Option<String>,
    pub display_name: String,
    pub last_used_at: String,
    pub auto_login: bool,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
struct AccountsFile {
    schema_version: u32,
    #[serde(default)]
    accounts: Vec<StoredAccount>,
}

/// 长刷新令牌存储抽象，生产环境走系统 keyring，单元测试可注入内存实现。
#[allow(dead_code)]
pub trait RefreshTokenStore: Send + Sync {
    fn store_refresh_token(&self, account_id: &str, token: &str) -> Result<(), String>;
    fn load_refresh_token(&self, account_id: &str) -> Result<Option<String>, String>;
    fn delete_refresh_token(&self, account_id: &str) -> Result<(), String>;
    fn has_refresh_token(&self, account_id: &str) -> bool {
        matches!(self.load_refresh_token(account_id), Ok(Some(token)) if !token.is_empty())
    }
}

/// 基于系统 keyring 的刷新令牌存储实现。
#[derive(Clone, Copy, Default)]
pub struct KeyringTokenStore;

pub fn refresh_token_keyring_key(account_id: &str) -> String {
    format!("refresh:{account_id}")
}

fn keyring_entry(account_id: &str) -> Result<keyring::Entry, String> {
    keyring::Entry::new(KEYRING_SERVICE, &refresh_token_keyring_key(account_id))
        .map_err(|_| "credential_store_unavailable".to_owned())
}

impl RefreshTokenStore for KeyringTokenStore {
    fn store_refresh_token(&self, account_id: &str, token: &str) -> Result<(), String> {
        store_refresh_token(account_id, token)
    }

    fn load_refresh_token(&self, account_id: &str) -> Result<Option<String>, String> {
        load_refresh_token(account_id)
    }

    fn delete_refresh_token(&self, account_id: &str) -> Result<(), String> {
        delete_refresh_token(account_id)
    }

    fn has_refresh_token(&self, account_id: &str) -> bool {
        has_refresh_token(account_id)
    }
}

pub fn store_refresh_token(account_id: &str, token: &str) -> Result<(), String> {
    if account_id.is_empty() || token.is_empty() {
        return Err("credential_store_unavailable".into());
    }
    keyring_entry(account_id)?
        .set_password(token)
        .map_err(|_| "credential_store_unavailable".to_owned())
}

pub fn load_refresh_token(account_id: &str) -> Result<Option<String>, String> {
    if account_id.is_empty() {
        return Ok(None);
    }
    match keyring_entry(account_id)?.get_password() {
        Ok(token) if !token.is_empty() => Ok(Some(token)),
        Ok(_) | Err(keyring::Error::NoEntry) => Ok(None),
        Err(_) => Err("credential_store_unavailable".into()),
    }
}

pub fn delete_refresh_token(account_id: &str) -> Result<(), String> {
    if account_id.is_empty() {
        return Ok(());
    }
    match keyring_entry(account_id)?.delete_credential() {
        Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
        Err(_) => Err("credential_delete_failed".into()),
    }
}

pub fn has_refresh_token(account_id: &str) -> bool {
    matches!(load_refresh_token(account_id), Ok(Some(token)) if !token.is_empty())
}

pub fn compute_account_id(base_url: &str, user_id: &str) -> String {
    compute_scope_id_from_account(&format!("{base_url}|{user_id}"))
}

pub fn accounts_file_path(app: &AppHandle) -> Result<PathBuf, String> {
    Ok(app
        .path()
        .app_local_data_dir()
        .map_err(|_| "accounts_store_unavailable")?
        .join(ACCOUNTS_FILE_NAME))
}

pub fn now_epoch_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| i64::try_from(d.as_millis()).unwrap_or(i64::MAX))
        .unwrap_or(0)
}

pub fn now_rfc3339_utc() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| i64::try_from(d.as_secs()).unwrap_or(0))
        .unwrap_or(0);
    format_epoch_secs_rfc3339_utc(secs)
}

/// 将 Unix 秒时间戳格式化为标准 RFC3339 UTC 字符串（`YYYY-MM-DDTHH:MM:SSZ`）。
pub fn format_epoch_secs_rfc3339_utc(epoch_secs: i64) -> String {
    let days = epoch_secs.div_euclid(86_400);
    let secs_of_day = epoch_secs.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    let hour = secs_of_day / 3_600;
    let minute = (secs_of_day % 3_600) / 60;
    let second = secs_of_day % 60;
    format!("{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}Z")
}

/// 解析 RFC3339 时间戳（支持 `Z`、`±HH:MM` 与可选小数秒）为 Unix 毫秒时间戳。
pub fn parse_rfc3339_epoch_ms(raw: &str) -> Result<i64, String> {
    let s = raw.trim();
    let bytes = s.as_bytes();
    if bytes.len() < 20 {
        return Err("timestamp_invalid".into());
    }
    if bytes[4] != b'-'
        || bytes[7] != b'-'
        || !matches!(bytes[10], b'T' | b't')
        || bytes[13] != b':'
        || bytes[16] != b':'
    {
        return Err("timestamp_invalid".into());
    }

    let year = parse_digits(&s[0..4])? as i64;
    let month = parse_digits(&s[5..7])? as u32;
    let day = parse_digits(&s[8..10])? as u32;
    let hour = parse_digits(&s[11..13])? as i64;
    let minute = parse_digits(&s[14..16])? as i64;
    let second = parse_digits(&s[17..19])? as i64;

    if !(1..=12).contains(&month)
        || day == 0
        || day > days_in_month(year, month)
        || !(0..=23).contains(&hour)
        || !(0..=59).contains(&minute)
        || !(0..=60).contains(&second)
    {
        return Err("timestamp_invalid".into());
    }

    let mut idx = 19usize;
    let mut millis: i64 = 0;
    if idx < bytes.len() && bytes[idx] == b'.' {
        idx += 1;
        let frac_start = idx;
        while idx < bytes.len() && bytes[idx].is_ascii_digit() {
            idx += 1;
        }
        let frac_len = idx - frac_start;
        if frac_len == 0 || frac_len > 9 {
            return Err("timestamp_invalid".into());
        }
        let frac = &bytes[frac_start..idx];
        let d0 = (frac[0] - b'0') as i64;
        let d1 = if frac_len > 1 { (frac[1] - b'0') as i64 } else { 0 };
        let d2 = if frac_len > 2 { (frac[2] - b'0') as i64 } else { 0 };
        millis = d0 * 100 + d1 * 10 + d2;
    }

    let tz = &s[idx..];
    let offset_secs: i64 = if tz.eq_ignore_ascii_case("z") {
        0
    } else {
        let tz_bytes = tz.as_bytes();
        if tz_bytes.len() != 6 || !matches!(tz_bytes[0], b'+' | b'-') || tz_bytes[3] != b':' {
            return Err("timestamp_invalid".into());
        }
        let tz_hour = parse_digits(&tz[1..3])? as i64;
        let tz_min = parse_digits(&tz[4..6])? as i64;
        if tz_hour > 23 || tz_min > 59 {
            return Err("timestamp_invalid".into());
        }
        let magnitude = tz_hour * 3_600 + tz_min * 60;
        if tz_bytes[0] == b'+' { magnitude } else { -magnitude }
    };

    let clamped_sec = second.min(59);
    let leap_extra_ms = if second == 60 { 1_000 } else { 0 };
    let days = days_from_civil(year, month, day);
    let epoch_secs = days
        .checked_mul(86_400)
        .and_then(|v| v.checked_add(hour * 3_600 + minute * 60 + clamped_sec))
        .and_then(|v| v.checked_sub(offset_secs))
        .ok_or("timestamp_invalid")?;
    epoch_secs
        .checked_mul(1_000)
        .and_then(|v| v.checked_add(millis + leap_extra_ms))
        .ok_or_else(|| "timestamp_invalid".to_owned())
}

fn parse_digits(slice: &str) -> Result<u32, String> {
    if slice.is_empty() || !slice.bytes().all(|b| b.is_ascii_digit()) {
        return Err("timestamp_invalid".into());
    }
    slice.parse::<u32>().map_err(|_| "timestamp_invalid".into())
}

fn is_leap_year(year: i64) -> bool {
    (year % 4 == 0 && year % 100 != 0) || (year % 400 == 0)
}

fn days_in_month(year: i64, month: u32) -> u32 {
    match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => if is_leap_year(year) { 29 } else { 28 },
        _ => 0,
    }
}

/// Howard Hinnant 公历转 Unix 天数算法（1970-01-01 为 0）。
fn days_from_civil(year: i64, month: u32, day: u32) -> i64 {
    let y = if month <= 2 { year - 1 } else { year };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = (y - era * 400) as u64;
    let m = month as u64;
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + (day as u64) - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + (doe as i64) - 719_468
}

/// Howard Hinnant Unix 天数转公历算法（返回 `(year, month, day)`）。
fn civil_from_days(days_since_epoch: i64) -> (i64, u32, u32) {
    let z = days_since_epoch + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let y = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = if m <= 2 { y + 1 } else { y };
    (year, m as u32, d as u32)
}

fn sort_stored_accounts(accounts: &mut [StoredAccount]) {
    accounts.sort_by(|a, b| {
        let ord = match (
            parse_rfc3339_epoch_ms(&b.last_used_at),
            parse_rfc3339_epoch_ms(&a.last_used_at),
        ) {
            (Ok(b_ms), Ok(a_ms)) => b_ms.cmp(&a_ms),
            _ => b.last_used_at.cmp(&a.last_used_at),
        };
        if ord != CmpOrdering::Equal {
            ord
        } else {
            a.account_id.cmp(&b.account_id)
        }
    });
}

fn read_accounts_unlocked(path: &Path) -> Result<Vec<StoredAccount>, String> {
    let raw = match fs::read(path) {
        Ok(bytes) => bytes,
        Err(err) if err.kind() == ErrorKind::NotFound => return Ok(Vec::new()),
        Err(_) => return Err("accounts_store_unavailable".into()),
    };
    let parsed: AccountsFile =
        serde_json::from_slice(&raw).map_err(|_| "accounts_store_unavailable")?;
    if parsed.schema_version != ACCOUNTS_SCHEMA_VERSION {
        return Err("accounts_store_unavailable".into());
    }
    Ok(parsed.accounts)
}

fn write_accounts_atomic_unlocked(path: &Path, accounts: &[StoredAccount]) -> Result<(), String> {
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .ok_or("accounts_store_unavailable")?;
    fs::create_dir_all(parent).map_err(|_| "accounts_store_unavailable")?;

    let payload = AccountsFile {
        schema_version: ACCOUNTS_SCHEMA_VERSION,
        accounts: accounts.to_vec(),
    };
    let serialized =
        serde_json::to_vec_pretty(&payload).map_err(|_| "accounts_store_unavailable")?;

    let seq = TMP_FILE_SEQ.fetch_add(1, Ordering::Relaxed);
    let tmp_name = format!(
        ".{ACCOUNTS_FILE_NAME}.tmp.{}.{seq}",
        std::process::id()
    );
    let tmp_path = parent.join(tmp_name);

    let write_res = (|| -> Result<(), String> {
        let mut file = File::create(&tmp_path).map_err(|_| "accounts_store_unavailable")?;
        file.write_all(&serialized)
            .map_err(|_| "accounts_store_unavailable")?;
        file.sync_all().map_err(|_| "accounts_store_unavailable")?;
        drop(file);
        match fs::rename(&tmp_path, path) {
            Ok(()) => Ok(()),
            Err(_) => {
                if path.exists() {
                    fs::remove_file(path).map_err(|_| "accounts_store_unavailable")?;
                    fs::rename(&tmp_path, path).map_err(|_| "accounts_store_unavailable".into())
                } else {
                    Err("accounts_store_unavailable".into())
                }
            }
        }
    })();

    if write_res.is_err() {
        let _ = fs::remove_file(&tmp_path);
    }
    write_res
}

fn to_saved_accounts(
    mut stored: Vec<StoredAccount>,
    store: &dyn RefreshTokenStore,
) -> Vec<SavedAccount> {
    sort_stored_accounts(&mut stored);
    stored
        .into_iter()
        .map(|acc| {
            let has_saved_session = store.has_refresh_token(&acc.account_id);
            SavedAccount {
                account_id: acc.account_id,
                base_url: acc.base_url,
                dev_loopback: acc.dev_loopback,
                user_id: acc.user_id,
                username: acc.username,
                display_name: acc.display_name,
                last_used_at: acc.last_used_at,
                auto_login: acc.auto_login,
                has_saved_session,
            }
        })
        .collect()
}

pub fn list_saved_accounts_at(
    path: &Path,
    store: &dyn RefreshTokenStore,
) -> Result<Vec<SavedAccount>, String> {
    let stored = {
        let _guard = ACCOUNTS_FILE_LOCK
            .lock()
            .map_err(|_| "accounts_store_unavailable")?;
        read_accounts_unlocked(path)?
    };
    Ok(to_saved_accounts(stored, store))
}

pub fn get_saved_account_at(path: &Path, account_id: &str) -> Result<Option<StoredAccount>, String> {
    let _guard = ACCOUNTS_FILE_LOCK
        .lock()
        .map_err(|_| "accounts_store_unavailable")?;
    let accounts = read_accounts_unlocked(path)?;
    Ok(accounts.into_iter().find(|acc| acc.account_id == account_id))
}

pub fn upsert_saved_account_at(
    path: &Path,
    entry: StoredAccount,
) -> Result<Vec<StoredAccount>, String> {
    let _guard = ACCOUNTS_FILE_LOCK
        .lock()
        .map_err(|_| "accounts_store_unavailable")?;
    let mut accounts = read_accounts_unlocked(path)?;
    if entry.auto_login {
        for existing in &mut accounts {
            existing.auto_login = false;
        }
    }
    if let Some(existing) = accounts
        .iter_mut()
        .find(|acc| acc.account_id == entry.account_id)
    {
        *existing = entry;
    } else {
        accounts.push(entry);
    }
    sort_stored_accounts(&mut accounts);
    write_accounts_atomic_unlocked(path, &accounts)?;
    Ok(accounts)
}

pub fn update_saved_account_profile_at(
    path: &Path,
    account_id: &str,
    username: Option<String>,
    display_name: String,
    touch_last_used_at: Option<String>,
) -> Result<bool, String> {
    let _guard = ACCOUNTS_FILE_LOCK
        .lock()
        .map_err(|_| "accounts_store_unavailable")?;
    let mut accounts = read_accounts_unlocked(path)?;
    let Some(target) = accounts.iter_mut().find(|acc| acc.account_id == account_id) else {
        return Ok(false);
    };
    let mut changed = false;
    if target.username != username {
        target.username = username;
        changed = true;
    }
    if target.display_name != display_name {
        target.display_name = display_name;
        changed = true;
    }
    if let Some(ts) = touch_last_used_at {
        if target.last_used_at != ts {
            target.last_used_at = ts;
            changed = true;
        }
    }
    if changed {
        sort_stored_accounts(&mut accounts);
        write_accounts_atomic_unlocked(path, &accounts)?;
    }
    Ok(true)
}

pub fn remove_saved_account_at(
    path: &Path,
    account_id: &str,
) -> Result<Option<StoredAccount>, String> {
    let _guard = ACCOUNTS_FILE_LOCK
        .lock()
        .map_err(|_| "accounts_store_unavailable")?;
    let mut accounts = read_accounts_unlocked(path)?;
    let Some(pos) = accounts.iter().position(|acc| acc.account_id == account_id) else {
        return Ok(None);
    };
    let removed = accounts.remove(pos);
    sort_stored_accounts(&mut accounts);
    write_accounts_atomic_unlocked(path, &accounts)?;
    Ok(Some(removed))
}

pub fn set_account_auto_login_at(
    path: &Path,
    store: &dyn RefreshTokenStore,
    account_id: &str,
    enabled: bool,
) -> Result<Vec<SavedAccount>, String> {
    let updated = {
        let _guard = ACCOUNTS_FILE_LOCK
            .lock()
            .map_err(|_| "accounts_store_unavailable")?;
        let mut accounts = read_accounts_unlocked(path)?;
        if !accounts.iter().any(|acc| acc.account_id == account_id) {
            return Err("saved_account_not_found".into());
        }
        if enabled {
            for acc in &mut accounts {
                acc.auto_login = acc.account_id == account_id;
            }
        } else if let Some(acc) = accounts.iter_mut().find(|acc| acc.account_id == account_id) {
            acc.auto_login = false;
        }
        sort_stored_accounts(&mut accounts);
        write_accounts_atomic_unlocked(path, &accounts)?;
        accounts
    };
    Ok(to_saved_accounts(updated, store))
}

// ── Tauri AppHandle 便捷封装 ──────────────────────────────────────────────────

pub fn list_saved_accounts(app: &AppHandle) -> Result<Vec<SavedAccount>, String> {
    let path = accounts_file_path(app)?;
    list_saved_accounts_at(&path, &KeyringTokenStore)
}

pub fn get_saved_account(app: &AppHandle, account_id: &str) -> Result<Option<StoredAccount>, String> {
    let path = accounts_file_path(app)?;
    get_saved_account_at(&path, account_id)
}

pub fn upsert_saved_account(
    app: &AppHandle,
    entry: StoredAccount,
) -> Result<Vec<StoredAccount>, String> {
    let path = accounts_file_path(app)?;
    upsert_saved_account_at(&path, entry)
}

pub fn update_saved_account_profile(
    app: &AppHandle,
    account_id: &str,
    username: Option<String>,
    display_name: String,
    touch_last_used_at: Option<String>,
) -> Result<bool, String> {
    let path = accounts_file_path(app)?;
    update_saved_account_profile_at(&path, account_id, username, display_name, touch_last_used_at)
}

pub fn remove_saved_account(
    app: &AppHandle,
    account_id: &str,
) -> Result<Option<StoredAccount>, String> {
    let path = accounts_file_path(app)?;
    remove_saved_account_at(&path, account_id)
}

pub fn set_account_auto_login(
    app: &AppHandle,
    account_id: &str,
    enabled: bool,
) -> Result<Vec<SavedAccount>, String> {
    let path = accounts_file_path(app)?;
    set_account_auto_login_at(&path, &KeyringTokenStore, account_id, enabled)
}

#[cfg(test)]
pub(crate) mod test_support {
    use super::RefreshTokenStore;
    use std::collections::{HashMap, HashSet};
    use std::sync::Mutex;

    #[derive(Default)]
    pub struct InMemoryTokenStore {
        tokens: Mutex<HashMap<String, String>>,
        failing_reads: Mutex<HashSet<String>>,
    }

    impl InMemoryTokenStore {
        pub fn fail_reads_for(&self, account_id: &str) {
            self.failing_reads
                .lock()
                .unwrap()
                .insert(account_id.to_owned());
        }

        pub fn snapshot(&self, account_id: &str) -> Option<String> {
            self.tokens.lock().unwrap().get(account_id).cloned()
        }
    }

    impl RefreshTokenStore for InMemoryTokenStore {
        fn store_refresh_token(&self, account_id: &str, token: &str) -> Result<(), String> {
            self.tokens
                .lock()
                .unwrap()
                .insert(account_id.to_owned(), token.to_owned());
            Ok(())
        }

        fn load_refresh_token(&self, account_id: &str) -> Result<Option<String>, String> {
            if self.failing_reads.lock().unwrap().contains(account_id) {
                return Err("credential_store_unavailable".into());
            }
            Ok(self.tokens.lock().unwrap().get(account_id).cloned())
        }

        fn delete_refresh_token(&self, account_id: &str) -> Result<(), String> {
            self.tokens.lock().unwrap().remove(account_id);
            Ok(())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{
        compute_account_id, format_epoch_secs_rfc3339_utc, get_saved_account_at,
        list_saved_accounts_at, parse_rfc3339_epoch_ms, refresh_token_keyring_key,
        remove_saved_account_at, set_account_auto_login_at, test_support::InMemoryTokenStore,
        update_saved_account_profile_at, upsert_saved_account_at, RefreshTokenStore, StoredAccount,
        ACCOUNTS_SCHEMA_VERSION,
    };
    use std::fs;
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicU64, Ordering};

    static TEST_SEQ: AtomicU64 = AtomicU64::new(1);

    fn temp_accounts_path(tag: &str) -> (PathBuf, PathBuf) {
        let seq = TEST_SEQ.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "cloudhelm-accounts-{tag}-{}-{seq}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let file = dir.join("accounts.json");
        (dir, file)
    }

    fn make_account(
        base_url: &str,
        user_id: &str,
        username: Option<&str>,
        display_name: &str,
        last_used_at: &str,
        auto_login: bool,
    ) -> StoredAccount {
        StoredAccount {
            account_id: compute_account_id(base_url, user_id),
            base_url: base_url.to_owned(),
            dev_loopback: base_url.starts_with("http://127.0.0.1"),
            user_id: user_id.to_owned(),
            username: username.map(str::to_owned),
            display_name: display_name.to_owned(),
            last_used_at: last_used_at.to_owned(),
            auto_login,
        }
    }

    #[test]
    fn rfc3339_parsing_and_formatting_handle_utc_offsets_fractions_and_leap_years() {
        assert_eq!(parse_rfc3339_epoch_ms("1970-01-01T00:00:00Z").unwrap(), 0);
        assert_eq!(format_epoch_secs_rfc3339_utc(0), "1970-01-01T00:00:00Z");

        // 含小数秒与时区偏移
        let utc_ms = parse_rfc3339_epoch_ms("2026-12-30T02:15:00.500Z").unwrap();
        let cst_ms = parse_rfc3339_epoch_ms("2026-12-30T10:15:00.5+08:00").unwrap();
        let neg_ms = parse_rfc3339_epoch_ms("2026-12-29T21:15:00.500000-05:00").unwrap();
        assert_eq!(utc_ms, cst_ms);
        assert_eq!(utc_ms, neg_ms);
        assert_eq!(
            format_epoch_secs_rfc3339_utc(utc_ms / 1_000),
            "2026-12-30T02:15:00Z"
        );

        // 闰年 2024-02-29 合法，平年 2026-02-29 非法
        let leap = parse_rfc3339_epoch_ms("2024-02-29T23:59:59Z").unwrap();
        assert_eq!(
            format_epoch_secs_rfc3339_utc(leap / 1_000),
            "2024-02-29T23:59:59Z"
        );
        assert!(parse_rfc3339_epoch_ms("2026-02-29T00:00:00Z").is_err());

        for bad in [
            "",
            "2026-12-30",
            "2026-13-01T00:00:00Z",
            "2026-12-30T25:00:00Z",
            "2026-12-30T02:15:00",
            "2026-12-30T02:15:00.Z",
            "not-a-timestamp",
        ] {
            assert!(
                parse_rfc3339_epoch_ms(bad).is_err(),
                "应拒绝非法时间戳: {bad:?}"
            );
        }
    }

    #[test]
    fn account_store_crud_sorting_auto_login_exclusion_and_no_tokens_on_disk() {
        let (dir, path) = temp_accounts_path("crud");
        let token_store = InMemoryTokenStore::default();

        // 空目录读取返回空列表
        assert!(list_saved_accounts_at(&path, &token_store).unwrap().is_empty());

        let acc_a = make_account(
            "https://hub-a.example.test",
            "user-a",
            Some("alice"),
            "Alice",
            "2026-12-28T08:00:00Z",
            true,
        );
        let acc_b = make_account(
            "http://127.0.0.1:18080",
            "user-b",
            Some("bob"),
            "Bob",
            "2026-12-30T09:00:00Z",
            false,
        );
        let acc_c = make_account(
            "https://hub-c.example.test",
            "user-c",
            None,
            "Carol",
            "2026-12-29T12:00:00Z",
            true,
        );

        upsert_saved_account_at(&path, acc_a.clone()).unwrap();
        upsert_saved_account_at(&path, acc_b.clone()).unwrap();
        // 插入 acc_c 且 auto_login=true，应自动把 acc_a 的 auto_login 置为 false
        upsert_saved_account_at(&path, acc_c.clone()).unwrap();

        token_store
            .store_refresh_token(&acc_b.account_id, "chr1_secret_token_bob_should_never_hit_disk")
            .unwrap();
        token_store
            .store_refresh_token(&acc_c.account_id, "chr1_secret_token_carol_should_never_hit_disk")
            .unwrap();
        // 模拟单条 keyring 探测失败不导致整个列表报错
        token_store.fail_reads_for(&acc_a.account_id);

        let list = list_saved_accounts_at(&path, &token_store).unwrap();
        assert_eq!(list.len(), 3);
        // 必须按 last_used_at 降序排序：B (12-30) > C (12-29) > A (12-28)
        assert_eq!(list[0].user_id, "user-b");
        assert!(list[0].has_saved_session);
        assert!(!list[0].auto_login);
        assert_eq!(list[1].user_id, "user-c");
        assert!(list[1].has_saved_session);
        assert!(list[1].auto_login);
        assert_eq!(list[2].user_id, "user-a");
        assert!(!list[2].has_saved_session);
        assert!(!list[2].auto_login);

        // 校验磁盘文件原子写入结果：schema_version=1、无残留临时文件、绝无任何令牌或密钥字段
        let raw_text = fs::read_to_string(&path).unwrap();
        let disk_json: serde_json::Value = serde_json::from_str(&raw_text).unwrap();
        assert_eq!(disk_json["schema_version"], ACCOUNTS_SCHEMA_VERSION);
        assert!(!raw_text.contains("chr1_"));
        assert!(!raw_text.contains("cha1_"));
        assert!(!raw_text.contains("refresh_token"));
        assert!(!raw_text.contains("access_token"));
        let dir_entries: Vec<String> = fs::read_dir(&dir)
            .unwrap()
            .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        assert_eq!(dir_entries, vec!["accounts.json"]);

        // 切换 auto_login：开启 B 应关闭 C
        let after_enable_b =
            set_account_auto_login_at(&path, &token_store, &acc_b.account_id, true).unwrap();
        assert!(after_enable_b.iter().find(|a| a.user_id == "user-b").unwrap().auto_login);
        assert!(!after_enable_b.iter().find(|a| a.user_id == "user-c").unwrap().auto_login);
        assert!(!after_enable_b.iter().find(|a| a.user_id == "user-a").unwrap().auto_login);

        // 关闭 B 仅影响 B
        let after_disable_b =
            set_account_auto_login_at(&path, &token_store, &acc_b.account_id, false).unwrap();
        assert!(after_disable_b.iter().all(|a| !a.auto_login));

        // 未知账号设置 auto_login 必须报错
        assert_eq!(
            set_account_auto_login_at(&path, &token_store, "missing-id", true)
                .err()
                .as_deref(),
            Some("saved_account_not_found")
        );

        // 更新账号资料并刷新 last_used_at 后应重排到首位
        assert!(update_saved_account_profile_at(
            &path,
            &acc_a.account_id,
            Some("alice-new".into()),
            "Alice Updated".into(),
            Some("2026-12-31T00:00:00Z".into()),
        )
        .unwrap());
        let fetched_a = get_saved_account_at(&path, &acc_a.account_id)
            .unwrap()
            .unwrap();
        assert_eq!(fetched_a.username.as_deref(), Some("alice-new"));
        assert_eq!(fetched_a.display_name, "Alice Updated");
        let resorted = list_saved_accounts_at(&path, &token_store).unwrap();
        assert_eq!(resorted[0].user_id, "user-a");

        // 删除账号
        let removed = remove_saved_account_at(&path, &acc_c.account_id).unwrap();
        assert_eq!(removed.unwrap().user_id, "user-c");
        assert!(get_saved_account_at(&path, &acc_c.account_id).unwrap().is_none());
        assert_eq!(list_saved_accounts_at(&path, &token_store).unwrap().len(), 2);

        // Keyring 键名格式校验
        assert_eq!(
            refresh_token_keyring_key(&acc_b.account_id),
            format!("refresh:{}", acc_b.account_id)
        );

        let _ = fs::remove_dir_all(&dir);
    }
}
