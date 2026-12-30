//! 原生文件/文件夹选择流式上传、另存为流式下载与二进制安全预览通道。
//! 绕过 64 KiB JSON 命令账本，零新增外部依赖实现标准 multipart/form-data 编码与 Base64 编码。

use crate::{
    bridge::{self, HubState, Reply},
    conv_crypto,
    security::{self, API_SCHEMA},
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    fmt::Write as _,
    fs::{self, File},
    io::{BufWriter, Read, Write},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tauri::{AppHandle, Emitter, State, WebviewWindow};

pub const FILE_TRANSFER_PROGRESS_EVENT: &str = "cloudhelm://file-transfer-progress";
pub const MAX_UPLOAD_FILES: usize = 5_000;
pub const MAX_UPLOAD_SINGLE_FILE_BYTES: u64 = 32 * 1024 * 1024;
pub const MAX_UPLOAD_TOTAL_BYTES: u64 = 128 * 1024 * 1024;
pub const MAX_INLINE_UPLOAD_FILES: usize = 64;
pub const MAX_INLINE_UPLOAD_SINGLE_FILE_BYTES: u64 = MAX_UPLOAD_SINGLE_FILE_BYTES;
pub const MAX_INLINE_UPLOAD_TOTAL_BYTES: u64 = 64 * 1024 * 1024;
pub const MAX_BINARY_PREVIEW_BYTES: usize = 10 * 1024 * 1024;
const MAX_MULTIPART_OVERHEAD_BYTES: usize = 4 * 1024 * 1024;
const MAX_ERROR_BODY_BYTES: usize = 64 * 1024;
const MAX_DIR_DEPTH: usize = 64;
const IO_CHUNK_BYTES: usize = 64 * 1024;
const PROGRESS_THROTTLE_MS: u64 = 50;
const PROGRESS_THROTTLE_BYTES: u64 = 64 * 1024;
const SKIPPED_DIR_NAMES: &[&str] = &[".git", "node_modules"];

static TRANSFER_SEQ: AtomicU64 = AtomicU64::new(1);
static TEMP_FILE_SEQ: AtomicU64 = AtomicU64::new(1);

#[derive(Clone, Debug, Serialize)]
pub struct TransferProgressEvent {
    pub transfer_id: String,
    pub direction: &'static str,
    pub phase: &'static str,
    pub sent_bytes: u64,
    pub total_bytes: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub current_file: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub files_count: Option<usize>,
}

#[derive(Debug, Serialize)]
pub struct UploadResult {
    pub cancelled: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub status: Option<u16>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub body: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub transfer_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub files_count: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub total_bytes: Option<u64>,
}

impl UploadResult {
    fn cancelled() -> Self {
        Self {
            cancelled: true,
            status: None,
            body: None,
            transfer_id: None,
            files_count: None,
            total_bytes: None,
        }
    }
}

#[derive(Debug, Serialize)]
pub struct DownloadResult {
    pub cancelled: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub saved_path: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bytes_written: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub content_type: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub transfer_id: Option<String>,
}

impl DownloadResult {
    fn cancelled() -> Self {
        Self {
            cancelled: true,
            saved_path: None,
            bytes_written: None,
            content_type: None,
            transfer_id: None,
        }
    }
}

#[derive(Debug, Deserialize)]
pub struct InlineUploadFile {
    pub filename: String,
    #[serde(alias = "contentBase64")]
    pub content_base64: String,
    #[serde(default, alias = "contentType")]
    pub content_type: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct InlineUploadResult {
    pub status: u16,
    pub body: Value,
    pub transfer_id: String,
    pub files_count: usize,
    pub total_bytes: u64,
}

#[derive(Debug, Serialize)]
pub struct BinaryPreviewResult {
    pub content_type: String,
    pub base64: String,
    pub size_bytes: usize,
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct UploadEntry {
    disk_path: PathBuf,
    relative_path: String,
    size_bytes: u64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum PickMode {
    Files,
    Directory,
    Archive,
}

enum PickSelection {
    Cancelled,
    Files(Vec<PathBuf>),
    Directory(PathBuf),
    Archive(PathBuf),
}

#[derive(Clone)]
struct UploadFormFields {
    target_dir: Option<String>,
    extract_archive: Option<bool>,
    commit_message: Option<String>,
    expected_commit: Option<String>,
    branch: Option<String>,
    display_name: Option<String>,
    default_branch: Option<String>,
    expected_workspace_revision: Option<i64>,
    expected_project_revision: Option<i64>,
}

struct TempFileGuard {
    path: PathBuf,
    armed: bool,
}

impl TempFileGuard {
    fn new(path: PathBuf) -> Self {
        Self { path, armed: true }
    }

    fn disarm(&mut self) {
        self.armed = false;
    }
}

impl Drop for TempFileGuard {
    fn drop(&mut self) {
        if self.armed {
            let _ = fs::remove_file(&self.path);
        }
    }
}

fn parse_pick_mode(raw: &str) -> Result<PickMode, String> {
    match raw {
        "files" => Ok(PickMode::Files),
        "directory" => Ok(PickMode::Directory),
        "archive" => Ok(PickMode::Archive),
        _ => Err("pick_mode_invalid".into()),
    }
}

fn resolve_transfer_id(raw: Option<String>, prefix: &str) -> Result<String, String> {
    match raw {
        Some(value) => {
            if value.is_empty()
                || value.chars().count() > 160
                || value.chars().any(|c| c.is_control())
            {
                return Err("transfer_id_invalid".into());
            }
            Ok(value)
        }
        None => {
            let seq = TRANSFER_SEQ.fetch_add(1, Ordering::Relaxed);
            Ok(format!("{prefix}-{seq}"))
        }
    }
}

fn resolve_idempotency_key(raw: Option<String>) -> Result<String, String> {
    match raw {
        Some(key) => {
            if key.is_empty() || key.len() > 160 || !key.bytes().all(|b| b.is_ascii_graphic()) {
                return Err("idempotency_key_invalid".into());
            }
            Ok(key)
        }
        None => Ok(generate_idempotency_key()),
    }
}

fn generate_idempotency_key() -> String {
    let seq = TRANSFER_SEQ.fetch_add(1, Ordering::Relaxed);
    let ts = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    let mut suffix = String::with_capacity(24);
    if let Ok(key) = conv_crypto::random_key() {
        for byte in &key[..12] {
            let _ = write!(&mut suffix, "{byte:02x}");
        }
    } else {
        let _ = write!(&mut suffix, "{:x}-{seq}", std::process::id());
    }
    format!("upload-{ts}-{seq}-{suffix}")
}

fn generate_multipart_boundary() -> String {
    let mut out = String::from("----CloudHelmBoundary");
    if let Ok(key) = conv_crypto::random_key() {
        for byte in &key[..16] {
            let _ = write!(&mut out, "{byte:02x}");
        }
    } else {
        let seq = TRANSFER_SEQ.fetch_add(1, Ordering::Relaxed);
        let ts = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let _ = write!(&mut out, "{ts:032x}{seq:08x}");
    }
    out
}

fn validate_upload_form_fields(fields: &UploadFormFields) -> Result<(), String> {
    if let Some(dir) = fields.target_dir.as_deref() {
        if !security::is_safe_relative_path(dir, true) {
            return Err("upload_target_dir_invalid".into());
        }
    }
    if let Some(branch) = fields.branch.as_deref().filter(|s| !s.is_empty()) {
        if !security::is_safe_branch_name(branch, 200) {
            return Err("upload_branch_invalid".into());
        }
    }
    if let Some(default_branch) = fields.default_branch.as_deref().filter(|s| !s.is_empty()) {
        if !security::is_safe_branch_name(default_branch, 200) {
            return Err("upload_branch_invalid".into());
        }
    }
    if let Some(commit) = fields.expected_commit.as_deref().filter(|s| !s.is_empty()) {
        if commit.len() > 160 || commit.chars().any(|c| c.is_control() || c.is_whitespace()) {
            return Err("upload_commit_invalid".into());
        }
    }
    if let Some(msg) = fields.commit_message.as_deref() {
        if msg.chars().count() > 2000
            || msg
                .chars()
                .any(|c| c.is_control() && !matches!(c, '\n' | '\r' | '\t'))
        {
            return Err("upload_commit_message_invalid".into());
        }
    }
    if let Some(name) = fields.display_name.as_deref() {
        if name.chars().count() > 160 || name.chars().any(|c| c.is_control()) {
            return Err("upload_display_name_invalid".into());
        }
    }
    Ok(())
}

fn transfer_client(timeout_secs: u64) -> Result<reqwest::Client, String> {
    reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(15))
        .timeout(Duration::from_secs(timeout_secs))
        .build()
        .map_err(|_| "hub_client_unavailable".into())
}

fn emit_progress(app: &AppHandle, event: TransferProgressEvent) {
    let _ = app.emit_to("main", FILE_TRANSFER_PROGRESS_EVENT, event);
}

fn pick_upload_sources(mode: PickMode) -> PickSelection {
    match mode {
        PickMode::Files => match rfd::FileDialog::new()
            .set_title("选择要上传的文件")
            .pick_files()
        {
            Some(files) if !files.is_empty() => PickSelection::Files(files),
            _ => PickSelection::Cancelled,
        },
        PickMode::Directory => match rfd::FileDialog::new()
            .set_title("选择要上传的文件夹")
            .pick_folder()
        {
            Some(dir) => PickSelection::Directory(dir),
            None => PickSelection::Cancelled,
        },
        PickMode::Archive => match rfd::FileDialog::new()
            .set_title("选择要上传的归档文件")
            .add_filter("归档文件", &["zip", "gz", "tgz", "tar"])
            .pick_file()
        {
            Some(file) => PickSelection::Archive(file),
            None => PickSelection::Cancelled,
        },
    }
}

fn should_skip_dir_name(name: &str) -> bool {
    SKIPPED_DIR_NAMES.contains(&name)
}

fn collect_upload_entries(
    selection: &PickSelection,
    max_files: usize,
    max_single_file_bytes: u64,
    max_total_bytes: u64,
) -> Result<(Vec<UploadEntry>, u64), String> {
    let mut entries = Vec::new();
    let mut total_bytes = 0u64;

    match selection {
        PickSelection::Cancelled => return Ok((entries, 0)),
        PickSelection::Archive(path) => {
            let meta = fs::symlink_metadata(path).map_err(|_| "upload_file_unreadable")?;
            if meta.file_type().is_symlink() || !meta.file_type().is_file() {
                return Err("upload_file_invalid".into());
            }
            let size = meta.len();
            if size > max_total_bytes {
                return Err("upload_total_too_large".into());
            }
            let name = path
                .file_name()
                .and_then(|s| s.to_str())
                .ok_or("upload_path_invalid")?;
            if !security::is_safe_relative_path(name, false) {
                return Err("upload_path_invalid".into());
            }
            entries.push(UploadEntry {
                disk_path: path.clone(),
                relative_path: name.to_owned(),
                size_bytes: size,
            });
            total_bytes = size;
        }
        PickSelection::Files(paths) => {
            for path in paths {
                let meta = fs::symlink_metadata(path).map_err(|_| "upload_file_unreadable")?;
                if meta.file_type().is_symlink() || !meta.file_type().is_file() {
                    continue;
                }
                let size = meta.len();
                if entries.len() >= max_files {
                    return Err("upload_too_many_files".into());
                }
                if size > max_single_file_bytes {
                    return Err("upload_file_too_large".into());
                }
                let next_total = total_bytes
                    .checked_add(size)
                    .ok_or("upload_total_too_large")?;
                if next_total > max_total_bytes {
                    return Err("upload_total_too_large".into());
                }
                let name = path
                    .file_name()
                    .and_then(|s| s.to_str())
                    .ok_or("upload_path_invalid")?;
                if !security::is_safe_relative_path(name, false) {
                    return Err("upload_path_invalid".into());
                }
                total_bytes = next_total;
                entries.push(UploadEntry {
                    disk_path: path.clone(),
                    relative_path: name.to_owned(),
                    size_bytes: size,
                });
            }
        }
        PickSelection::Directory(root) => {
            let root_meta = fs::symlink_metadata(root).map_err(|_| "upload_directory_unreadable")?;
            if root_meta.file_type().is_symlink() || !root_meta.file_type().is_dir() {
                return Err("upload_directory_invalid".into());
            }
            let mut stack: Vec<(PathBuf, String, usize)> = vec![(root.clone(), String::new(), 0)];
            while let Some((dir_path, rel_prefix, depth)) = stack.pop() {
                let read_dir = fs::read_dir(&dir_path).map_err(|_| "upload_directory_unreadable")?;
                let mut children: Vec<(String, PathBuf)> = Vec::new();
                for item in read_dir {
                    let entry = item.map_err(|_| "upload_directory_unreadable")?;
                    let name = entry
                        .file_name()
                        .to_str()
                        .ok_or("upload_path_invalid")?
                        .to_owned();
                    children.push((name, entry.path()));
                }
                // 逆序压栈以保证出栈处理时按字典序稳定遍历。
                children.sort_by(|a, b| a.0.cmp(&b.0));

                let mut subdirs: Vec<(PathBuf, String, usize)> = Vec::new();
                for (name, path) in children {
                    let meta = fs::symlink_metadata(&path).map_err(|_| "upload_file_unreadable")?;
                    let ft = meta.file_type();
                    if ft.is_symlink() {
                        continue;
                    }
                    let rel = if rel_prefix.is_empty() {
                        name.clone()
                    } else {
                        format!("{rel_prefix}/{name}")
                    };
                    if ft.is_dir() {
                        if should_skip_dir_name(&name) {
                            continue;
                        }
                        if depth >= MAX_DIR_DEPTH {
                            return Err("upload_directory_too_deep".into());
                        }
                        if !security::is_safe_relative_path(&rel, false) {
                            return Err("upload_path_invalid".into());
                        }
                        subdirs.push((path, rel, depth + 1));
                    } else if ft.is_file() {
                        if !security::is_safe_relative_path(&rel, false) {
                            return Err("upload_path_invalid".into());
                        }
                        if entries.len() >= max_files {
                            return Err("upload_too_many_files".into());
                        }
                        let size = meta.len();
                        if size > max_single_file_bytes {
                            return Err("upload_file_too_large".into());
                        }
                        let next_total = total_bytes
                            .checked_add(size)
                            .ok_or("upload_total_too_large")?;
                        if next_total > max_total_bytes {
                            return Err("upload_total_too_large".into());
                        }
                        total_bytes = next_total;
                        entries.push(UploadEntry {
                            disk_path: path,
                            relative_path: rel,
                            size_bytes: size,
                        });
                    }
                }
                for sub in subdirs.into_iter().rev() {
                    stack.push(sub);
                }
            }
        }
    }

    if entries.is_empty() {
        return Err("upload_no_files_selected".into());
    }
    Ok((entries, total_bytes))
}

fn escape_multipart_quoted(value: &str) -> Result<String, String> {
    if value.chars().any(|c| matches!(c, '\r' | '\n' | '\0')) {
        return Err("upload_header_invalid".into());
    }
    Ok(value.replace('"', "%22"))
}

fn append_multipart_text_field(buf: &mut Vec<u8>, boundary: &str, name: &str, value: &str) {
    buf.extend_from_slice(b"--");
    buf.extend_from_slice(boundary.as_bytes());
    buf.extend_from_slice(b"\r\nContent-Disposition: form-data; name=\"");
    buf.extend_from_slice(name.as_bytes());
    buf.extend_from_slice(b"\"\r\n\r\n");
    buf.extend_from_slice(value.as_bytes());
    buf.extend_from_slice(b"\r\n");
}

fn append_upload_form_fields(buf: &mut Vec<u8>, boundary: &str, fields: &UploadFormFields) {
    if let Some(v) = fields.target_dir.as_deref() {
        append_multipart_text_field(buf, boundary, "target_dir", v);
    }
    if let Some(v) = fields.extract_archive {
        append_multipart_text_field(buf, boundary, "extract_archive", if v { "true" } else { "false" });
    }
    if let Some(v) = fields.commit_message.as_deref() {
        append_multipart_text_field(buf, boundary, "commit_message", v);
    }
    if let Some(v) = fields.expected_commit.as_deref() {
        append_multipart_text_field(buf, boundary, "expected_commit", v);
    }
    if let Some(v) = fields.branch.as_deref() {
        append_multipart_text_field(buf, boundary, "branch", v);
    }
    if let Some(v) = fields.display_name.as_deref() {
        append_multipart_text_field(buf, boundary, "display_name", v);
    }
    if let Some(v) = fields.default_branch.as_deref() {
        append_multipart_text_field(buf, boundary, "default_branch", v);
    }
    if let Some(v) = fields.expected_workspace_revision {
        append_multipart_text_field(buf, boundary, "expected_workspace_revision", &v.to_string());
    }
    if let Some(v) = fields.expected_project_revision {
        append_multipart_text_field(buf, boundary, "expected_project_revision", &v.to_string());
    }
}

fn validate_inline_filename(raw: &str) -> Result<&str, String> {
    if raw.is_empty()
        || raw.trim().is_empty()
        || raw.chars().count() > 255
        || raw.contains('/')
        || raw.contains('\\')
        || raw.contains("..")
        || matches!(raw, "." | "..")
        || raw.eq_ignore_ascii_case(".git")
        || raw.chars().any(|c| c.is_control())
    {
        return Err("upload_path_invalid".into());
    }
    let bytes = raw.as_bytes();
    if bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' {
        return Err("upload_path_invalid".into());
    }
    if !security::is_safe_relative_path(raw, false) {
        return Err("upload_path_invalid".into());
    }
    Ok(raw)
}

fn sanitize_inline_content_type(raw: Option<&str>) -> String {
    let Some(raw) = raw else {
        return "application/octet-stream".to_owned();
    };
    let media = raw.split(';').next().unwrap_or("").trim();
    let valid = !media.is_empty()
        && media.len() <= 128
        && media.contains('/')
        && media.bytes().all(|b| {
            b.is_ascii_alphanumeric() || matches!(b, b'/' | b'-' | b'.' | b'+' | b'_')
        });
    if valid {
        media.to_owned()
    } else {
        "application/octet-stream".to_owned()
    }
}

fn build_inline_multipart_payload<F>(
    boundary: &str,
    fields: &UploadFormFields,
    files: &[InlineUploadFile],
    max_files: usize,
    max_single_file_bytes: u64,
    max_total_bytes: u64,
    mut on_progress: F,
) -> Result<(Vec<u8>, usize, u64), String>
where
    F: FnMut(u64, &str),
{
    if files.is_empty() {
        return Err("upload_no_files_selected".into());
    }
    if files.len() > max_files {
        return Err("upload_too_many_files".into());
    }
    let single_limit_usize = usize::try_from(max_single_file_bytes)
        .map_err(|_| "upload_file_too_large".to_owned())?;
    let max_body_bytes = usize::try_from(max_total_bytes)
        .unwrap_or(usize::MAX)
        .saturating_add(MAX_MULTIPART_OVERHEAD_BYTES);

    let mut body = Vec::with_capacity(files.len().saturating_mul(256).saturating_add(1024));
    append_upload_form_fields(&mut body, boundary, fields);

    let mut total_bytes = 0u64;
    for item in files {
        let filename = validate_inline_filename(&item.filename)?;
        let safe_filename = escape_multipart_quoted(filename)?;
        let decoded = decode_base64_bounded(&item.content_base64, Some(single_limit_usize))?;
        let file_len = decoded.len() as u64;
        if file_len > max_single_file_bytes {
            return Err("upload_file_too_large".into());
        }
        total_bytes = total_bytes
            .checked_add(file_len)
            .ok_or("upload_total_too_large")?;
        if total_bytes > max_total_bytes {
            return Err("upload_total_too_large".into());
        }

        let content_type = sanitize_inline_content_type(item.content_type.as_deref());
        let header = format!(
            "--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{safe_filename}\"\r\nContent-Type: {content_type}\r\n\r\n"
        );
        let needed = header
            .len()
            .checked_add(decoded.len())
            .and_then(|v| v.checked_add(2))
            .ok_or("upload_total_too_large")?;
        if body.len().saturating_add(needed) > max_body_bytes {
            return Err("upload_total_too_large".into());
        }
        body.extend_from_slice(header.as_bytes());
        body.extend_from_slice(&decoded);
        body.extend_from_slice(b"\r\n");
        on_progress(total_bytes, filename);
    }

    let trailer_len = boundary.len().saturating_add(6);
    if body.len().saturating_add(trailer_len) > max_body_bytes {
        return Err("upload_total_too_large".into());
    }
    body.extend_from_slice(b"--");
    body.extend_from_slice(boundary.as_bytes());
    body.extend_from_slice(b"--\r\n");
    Ok((body, files.len(), total_bytes))
}

fn build_multipart_payload<F>(
    boundary: &str,
    fields: &UploadFormFields,
    entries: &[UploadEntry],
    max_single_file_bytes: u64,
    max_total_bytes: u64,
    mut on_progress: F,
) -> Result<(Vec<u8>, u64), String>
where
    F: FnMut(u64, &str),
{
    let estimated_files: u64 = entries.iter().map(|e| e.size_bytes).sum();
    let max_body_bytes = (max_total_bytes as usize).saturating_add(MAX_MULTIPART_OVERHEAD_BYTES);
    let initial_cap = (estimated_files as usize)
        .saturating_add(entries.len().saturating_mul(256))
        .saturating_add(1024)
        .min(max_body_bytes);
    let mut body = Vec::with_capacity(initial_cap);
    append_upload_form_fields(&mut body, boundary, fields);

    let mut total_read = 0u64;
    let mut chunk_buf = vec![0u8; IO_CHUNK_BYTES];
    for entry in entries {
        let safe_filename = escape_multipart_quoted(&entry.relative_path)?;
        body.extend_from_slice(b"--");
        body.extend_from_slice(boundary.as_bytes());
        body.extend_from_slice(b"\r\nContent-Disposition: form-data; name=\"files\"; filename=\"");
        body.extend_from_slice(safe_filename.as_bytes());
        body.extend_from_slice(b"\"\r\nContent-Type: application/octet-stream\r\n\r\n");

        let mut file = File::open(&entry.disk_path).map_err(|_| "upload_file_unreadable")?;
        let mut single_read = 0u64;
        loop {
            let n = file.read(&mut chunk_buf).map_err(|_| "upload_file_unreadable")?;
            if n == 0 {
                break;
            }
            single_read = single_read
                .checked_add(n as u64)
                .ok_or("upload_file_too_large")?;
            if single_read > max_single_file_bytes {
                return Err("upload_file_too_large".into());
            }
            total_read = total_read
                .checked_add(n as u64)
                .ok_or("upload_total_too_large")?;
            if total_read > max_total_bytes {
                return Err("upload_total_too_large".into());
            }
            if body.len().saturating_add(n) > max_body_bytes {
                return Err("upload_total_too_large".into());
            }
            body.extend_from_slice(&chunk_buf[..n]);
            on_progress(total_read, &entry.relative_path);
        }
        body.extend_from_slice(b"\r\n");
    }

    body.extend_from_slice(b"--");
    body.extend_from_slice(boundary.as_bytes());
    body.extend_from_slice(b"--\r\n");
    if body.len() > max_body_bytes {
        return Err("upload_total_too_large".into());
    }
    Ok((body, total_read))
}

fn sanitize_suggested_filename(raw: &str) -> String {
    let base = raw.rsplit(['/', '\\']).next().unwrap_or("");
    let cleaned: String = base
        .chars()
        .map(|c| {
            if c.is_control() || matches!(c, '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*') {
                '_'
            } else {
                c
            }
        })
        .collect();
    let trimmed = cleaned.trim().trim_end_matches('.');
    if trimmed.is_empty() || matches!(trimmed, "." | "..") {
        "download".to_owned()
    } else {
        trimmed.chars().take(180).collect()
    }
}

fn make_temp_download_path(dest: &Path) -> PathBuf {
    let seq = TEMP_FILE_SEQ.fetch_add(1, Ordering::Relaxed);
    let pid = std::process::id();
    let name = dest
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("download");
    let temp_name = format!(".{name}.cloudhelm-part-{pid}-{seq}");
    match dest.parent() {
        Some(parent) if !parent.as_os_str().is_empty() => parent.join(temp_name),
        _ => PathBuf::from(temp_name),
    }
}

fn commit_temp_file(tmp_path: &Path, dest_path: &Path) -> Result<(), String> {
    match fs::rename(tmp_path, dest_path) {
        Ok(()) => Ok(()),
        Err(_) => {
            if dest_path.exists() {
                fs::remove_file(dest_path).map_err(|_| "download_save_failed")?;
                fs::rename(tmp_path, dest_path).map_err(|_| "download_save_failed".to_owned())
            } else {
                Err("download_save_failed".into())
            }
        }
    }
}

fn normalize_content_type(headers: &reqwest::header::HeaderMap) -> String {
    let raw = headers
        .get(reqwest::header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    let media = raw.split(';').next().unwrap_or("").trim();
    if media.is_empty() || media.len() > 128 || media.chars().any(|c| c.is_control()) {
        "application/octet-stream".to_owned()
    } else {
        media.to_owned()
    }
}

fn check_hub_schema_header(response: &reqwest::Response) -> Result<(), String> {
    let status = response.status().as_u16();
    let schema = response
        .headers()
        .get("x-cloudhelm-api-schema")
        .and_then(|v| v.to_str().ok());
    if schema.is_none() && matches!(status, 502..=504) {
        return Err("hub_unreachable".into());
    }
    if schema != Some(API_SCHEMA) {
        return Err("api_schema_not_supported".into());
    }
    Ok(())
}

async fn format_error_response(mut response: reqwest::Response, fallback_code: &str) -> String {
    let status = response.status().as_u16();
    let mut bytes = Vec::new();
    while let Ok(Some(chunk)) = response.chunk().await {
        if bytes.len().saturating_add(chunk.len()) > MAX_ERROR_BODY_BYTES {
            break;
        }
        bytes.extend_from_slice(&chunk);
    }
    let body = serde_json::from_slice::<Value>(&bytes).unwrap_or_else(|_| json!({}));
    let reply = Reply {
        status,
        body,
        command_id: None,
        affected_domains: Vec::new(),
        affected_binding_ids: Vec::new(),
    };
    bridge::format_api_error_for_ipc(&reply, fallback_code)
}

/// 标准 RFC 4648 Base64 编码，不引入任何外部 crate 依赖。
pub(crate) fn encode_base64(input: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(input.len().div_ceil(3) * 4);
    for chunk in input.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = if chunk.len() > 1 { chunk[1] as u32 } else { 0 };
        let b2 = if chunk.len() > 2 { chunk[2] as u32 } else { 0 };
        let triple = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((triple >> 18) & 0x3f) as usize] as char);
        out.push(TABLE[((triple >> 12) & 0x3f) as usize] as char);
        if chunk.len() > 1 {
            out.push(TABLE[((triple >> 6) & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
        if chunk.len() > 2 {
            out.push(TABLE[(triple & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
    }
    out
}

fn decode_base64_char(byte: u8) -> Option<u8> {
    match byte {
        b'A'..=b'Z' => Some(byte - b'A'),
        b'a'..=b'z' => Some(byte - b'a' + 26),
        b'0'..=b'9' => Some(byte - b'0' + 52),
        b'+' => Some(62),
        b'/' => Some(63),
        _ => None,
    }
}

fn decode_base64_bounded(input: &str, max_bytes: Option<usize>) -> Result<Vec<u8>, String> {
    let estimated = (input.len() / 4)
        .checked_mul(3)
        .ok_or_else(|| "upload_base64_invalid".to_owned())?;
    let init_cap = match max_bytes {
        Some(limit) => estimated.min(limit).min(1024 * 1024),
        None => estimated.min(1024 * 1024),
    };
    let mut out = Vec::with_capacity(init_cap);
    let mut quad = [0u8; 4];
    let mut quad_len = 0usize;
    let mut finished_with_padding = false;

    for &byte in input.as_bytes() {
        if byte.is_ascii_whitespace() {
            continue;
        }
        if finished_with_padding {
            return Err("upload_base64_invalid".into());
        }
        quad[quad_len] = byte;
        quad_len += 1;
        if quad_len < 4 {
            continue;
        }
        quad_len = 0;

        let v0 = decode_base64_char(quad[0]).ok_or_else(|| "upload_base64_invalid".to_owned())?;
        let v1 = decode_base64_char(quad[1]).ok_or_else(|| "upload_base64_invalid".to_owned())?;

        if quad[2] == b'=' {
            if quad[3] != b'=' || (v1 & 0x0f) != 0 {
                return Err("upload_base64_invalid".into());
            }
            finished_with_padding = true;
            let next_len = out.len().checked_add(1).ok_or("upload_file_too_large")?;
            if max_bytes.is_some_and(|limit| next_len > limit) {
                return Err("upload_file_too_large".into());
            }
            out.push((v0 << 2) | (v1 >> 4));
        } else if quad[3] == b'=' {
            let v2 =
                decode_base64_char(quad[2]).ok_or_else(|| "upload_base64_invalid".to_owned())?;
            if (v2 & 0x03) != 0 {
                return Err("upload_base64_invalid".into());
            }
            finished_with_padding = true;
            let next_len = out.len().checked_add(2).ok_or("upload_file_too_large")?;
            if max_bytes.is_some_and(|limit| next_len > limit) {
                return Err("upload_file_too_large".into());
            }
            out.push((v0 << 2) | (v1 >> 4));
            out.push(((v1 & 0x0f) << 4) | (v2 >> 2));
        } else {
            let v2 =
                decode_base64_char(quad[2]).ok_or_else(|| "upload_base64_invalid".to_owned())?;
            let v3 =
                decode_base64_char(quad[3]).ok_or_else(|| "upload_base64_invalid".to_owned())?;
            let next_len = out.len().checked_add(3).ok_or("upload_file_too_large")?;
            if max_bytes.is_some_and(|limit| next_len > limit) {
                return Err("upload_file_too_large".into());
            }
            out.push((v0 << 2) | (v1 >> 4));
            out.push(((v1 & 0x0f) << 4) | (v2 >> 2));
            out.push(((v2 & 0x03) << 6) | v3);
        }
    }

    if quad_len != 0 {
        return Err("upload_base64_invalid".into());
    }
    Ok(out)
}

/// 标准 RFC 4648 Base64 解码，忽略 ASCII 空白并校验字符与填充，不引入任何外部 crate 依赖。
#[cfg(test)]
pub(crate) fn decode_base64(input: &str) -> Result<Vec<u8>, String> {
    decode_base64_bounded(input, None)
}

#[allow(clippy::too_many_arguments)]
async fn send_multipart_upload_once(
    app: &AppHandle,
    state: &HubState,
    session: &bridge::Session,
    route: &str,
    idem_key: &str,
    boundary: &str,
    transfer_id: &str,
    access_token: &str,
    body: Vec<u8>,
    files_count: usize,
    total_bytes: u64,
) -> Result<Reply, String> {
    bridge::selected_session(state, &session.generation)?;
    emit_progress(
        app,
        TransferProgressEvent {
            transfer_id: transfer_id.to_owned(),
            direction: "upload",
            phase: "uploading",
            sent_bytes: total_bytes,
            total_bytes: Some(total_bytes),
            current_file: None,
            files_count: Some(files_count),
        },
    );

    let client = transfer_client(600)?;
    let response = match client
        .post(format!("{}{}", session.base, route))
        .bearer_auth(access_token)
        .header("X-CloudHelm-Api-Schema", API_SCHEMA)
        .header("Idempotency-Key", idem_key)
        .header(
            reqwest::header::CONTENT_TYPE,
            format!("multipart/form-data; boundary={boundary}"),
        )
        .body(body)
        .send()
        .await
    {
        Ok(resp) => resp,
        Err(_) => {
            emit_progress(
                app,
                TransferProgressEvent {
                    transfer_id: transfer_id.to_owned(),
                    direction: "upload",
                    phase: "failed",
                    sent_bytes: 0,
                    total_bytes: Some(total_bytes),
                    current_file: None,
                    files_count: Some(files_count),
                },
            );
            return Err("request_unconfirmed".into());
        }
    };

    let reply = match bridge::bounded_reply(response).await {
        Ok(r) => r,
        Err(err) => {
            emit_progress(
                app,
                TransferProgressEvent {
                    transfer_id: transfer_id.to_owned(),
                    direction: "upload",
                    phase: "failed",
                    sent_bytes: 0,
                    total_bytes: Some(total_bytes),
                    current_file: None,
                    files_count: Some(files_count),
                },
            );
            return Err(err);
        }
    };
    bridge::selected_session(state, &session.generation)?;
    Ok(reply)
}

fn emit_upload_terminal_progress(
    app: &AppHandle,
    transfer_id: &str,
    ok: bool,
    total_bytes: u64,
    files_count: usize,
) {
    emit_progress(
        app,
        TransferProgressEvent {
            transfer_id: transfer_id.to_owned(),
            direction: "upload",
            phase: if ok { "completed" } else { "failed" },
            sent_bytes: if ok { total_bytes } else { 0 },
            total_bytes: Some(total_bytes),
            current_file: None,
            files_count: Some(files_count),
        },
    );
}

#[tauri::command]
#[allow(clippy::too_many_arguments)]
pub async fn hub_pick_and_upload_files(
    window: WebviewWindow,
    app: AppHandle,
    state: State<'_, HubState>,
    route: String,
    pick_mode: String,
    target_dir: Option<String>,
    extract_archive: Option<bool>,
    commit_message: Option<String>,
    expected_commit: Option<String>,
    branch: Option<String>,
    display_name: Option<String>,
    default_branch: Option<String>,
    expected_workspace_revision: Option<i64>,
    transfer_id: Option<String>,
    generation: Option<String>,
    idempotency_key: Option<String>,
    expected_project_revision: Option<i64>,
) -> Result<UploadResult, String> {
    security::trusted(&window)?;
    if !security::is_file_upload_route("POST", &route) {
        return Err("route_not_allowed".into());
    }
    let session = bridge::resolve_session(&state, generation.as_deref())?;
    let mode = parse_pick_mode(&pick_mode)?;
    let transfer_id = resolve_transfer_id(transfer_id, "upload")?;
    let idem_key = resolve_idempotency_key(idempotency_key)?;
    let form_fields = UploadFormFields {
        target_dir,
        extract_archive,
        commit_message,
        expected_commit,
        branch,
        display_name,
        default_branch,
        expected_workspace_revision,
        expected_project_revision,
    };
    validate_upload_form_fields(&form_fields)?;

    let selection = tauri::async_runtime::spawn_blocking(move || pick_upload_sources(mode))
        .await
        .map_err(|_| "file_dialog_failed".to_owned())?;
    if matches!(selection, PickSelection::Cancelled) {
        return Ok(UploadResult::cancelled());
    }
    bridge::selected_session(&state, &session.generation)?;

    emit_progress(
        &app,
        TransferProgressEvent {
            transfer_id: transfer_id.clone(),
            direction: "upload",
            phase: "scanning",
            sent_bytes: 0,
            total_bytes: None,
            current_file: None,
            files_count: None,
        },
    );

    let single_limit = if mode == PickMode::Archive {
        MAX_UPLOAD_TOTAL_BYTES
    } else {
        MAX_UPLOAD_SINGLE_FILE_BYTES
    };
    let boundary = generate_multipart_boundary();
    let app_for_pack = app.clone();
    let tid_for_pack = transfer_id.clone();
    let boundary_for_pack = boundary.clone();
    let fields_for_pack = form_fields.clone();
    let pack_result = tauri::async_runtime::spawn_blocking(move || {
        let (entries, scanned_total) = collect_upload_entries(
            &selection,
            MAX_UPLOAD_FILES,
            single_limit,
            MAX_UPLOAD_TOTAL_BYTES,
        )?;
        let files_count = entries.len();
        emit_progress(
            &app_for_pack,
            TransferProgressEvent {
                transfer_id: tid_for_pack.clone(),
                direction: "upload",
                phase: "preparing",
                sent_bytes: 0,
                total_bytes: Some(scanned_total),
                current_file: None,
                files_count: Some(files_count),
            },
        );
        let mut last_emit = Instant::now();
        let mut last_bytes = 0u64;
        let (body, actual_bytes) = build_multipart_payload(
            &boundary_for_pack,
            &fields_for_pack,
            &entries,
            single_limit,
            MAX_UPLOAD_TOTAL_BYTES,
            |read_bytes, rel_path| {
                let elapsed = last_emit.elapsed().as_millis() as u64;
                if read_bytes.saturating_sub(last_bytes) >= PROGRESS_THROTTLE_BYTES
                    || elapsed >= PROGRESS_THROTTLE_MS
                {
                    last_emit = Instant::now();
                    last_bytes = read_bytes;
                    emit_progress(
                        &app_for_pack,
                        TransferProgressEvent {
                            transfer_id: tid_for_pack.clone(),
                            direction: "upload",
                            phase: "preparing",
                            sent_bytes: read_bytes,
                            total_bytes: Some(scanned_total),
                            current_file: Some(rel_path.to_owned()),
                            files_count: Some(files_count),
                        },
                    );
                }
            },
        )?;
        Ok::<(Vec<UploadEntry>, Vec<u8>, usize, u64), String>((
            entries,
            body,
            files_count,
            actual_bytes,
        ))
    })
    .await
    .map_err(|_| "upload_prepare_failed".to_owned())?;

    let (entries, body, files_count, total_bytes) = match pack_result {
        Ok(v) => v,
        Err(err) => {
            emit_progress(
                &app,
                TransferProgressEvent {
                    transfer_id: transfer_id.clone(),
                    direction: "upload",
                    phase: "failed",
                    sent_bytes: 0,
                    total_bytes: None,
                    current_file: None,
                    files_count: None,
                },
            );
            return Err(err);
        }
    };

    let (access_token, token_version) = match session.ensure_fresh_access_token(&app, &state).await
    {
        Ok(pair) => pair,
        Err(err) => {
            emit_upload_terminal_progress(&app, &transfer_id, false, total_bytes, files_count);
            return Err(err);
        }
    };

    let mut reply = send_multipart_upload_once(
        &app,
        &state,
        &session,
        &route,
        &idem_key,
        &boundary,
        &transfer_id,
        &access_token,
        body,
        files_count,
        total_bytes,
    )
    .await?;

    if reply.status == 401 {
        let refreshed_token = match session
            .refresh_after_401(&app, &state, token_version)
            .await
        {
            Ok(token) => token,
            Err(err) => {
                emit_upload_terminal_progress(&app, &transfer_id, false, total_bytes, files_count);
                return Err(err);
            }
        };
        let retry_boundary = generate_multipart_boundary();
        let retry_boundary_for_pack = retry_boundary.clone();
        let retry_body = match tauri::async_runtime::spawn_blocking(move || {
            let (rebuilt, _) = build_multipart_payload(
                &retry_boundary_for_pack,
                &form_fields,
                &entries,
                single_limit,
                MAX_UPLOAD_TOTAL_BYTES,
                |_, _| {},
            )?;
            Ok::<Vec<u8>, String>(rebuilt)
        })
        .await
        {
            Ok(Ok(rebuilt)) => rebuilt,
            Ok(Err(err)) => {
                emit_upload_terminal_progress(&app, &transfer_id, false, total_bytes, files_count);
                return Err(err);
            }
            Err(_) => {
                emit_upload_terminal_progress(&app, &transfer_id, false, total_bytes, files_count);
                return Err("upload_prepare_failed".into());
            }
        };
        reply = send_multipart_upload_once(
            &app,
            &state,
            &session,
            &route,
            &idem_key,
            &retry_boundary,
            &transfer_id,
            &refreshed_token,
            retry_body,
            files_count,
            total_bytes,
        )
        .await?;
    }

    emit_upload_terminal_progress(
        &app,
        &transfer_id,
        (200..300).contains(&reply.status),
        total_bytes,
        files_count,
    );

    Ok(UploadResult {
        cancelled: false,
        status: Some(reply.status),
        body: Some(reply.body),
        transfer_id: Some(transfer_id),
        files_count: Some(files_count),
        total_bytes: Some(total_bytes),
    })
}

#[tauri::command]
#[allow(clippy::too_many_arguments)]
pub async fn hub_upload_inline_files(
    window: WebviewWindow,
    app: AppHandle,
    state: State<'_, HubState>,
    route: String,
    files: Vec<InlineUploadFile>,
    target_dir: Option<String>,
    expected_workspace_revision: Option<i64>,
    generation: Option<String>,
    transfer_id: Option<String>,
    idempotency_key: Option<String>,
) -> Result<InlineUploadResult, String> {
    security::trusted(&window)?;
    if !security::is_file_upload_route("POST", &route) {
        return Err("route_not_allowed".into());
    }
    let session = bridge::resolve_session(&state, generation.as_deref())?;
    if files.is_empty() {
        return Err("upload_no_files_selected".into());
    }
    if files.len() > MAX_INLINE_UPLOAD_FILES {
        return Err("upload_too_many_files".into());
    }
    let transfer_id = resolve_transfer_id(transfer_id, "upload")?;
    let idem_key = resolve_idempotency_key(idempotency_key)?;
    let form_fields = UploadFormFields {
        target_dir,
        extract_archive: Some(false),
        commit_message: None,
        expected_commit: None,
        branch: None,
        display_name: None,
        default_branch: None,
        expected_workspace_revision,
        expected_project_revision: None,
    };
    validate_upload_form_fields(&form_fields)?;

    let files_count_hint = files.len();
    emit_progress(
        &app,
        TransferProgressEvent {
            transfer_id: transfer_id.clone(),
            direction: "upload",
            phase: "preparing",
            sent_bytes: 0,
            total_bytes: None,
            current_file: None,
            files_count: Some(files_count_hint),
        },
    );

    let files = Arc::new(files);
    let boundary = generate_multipart_boundary();
    let app_for_pack = app.clone();
    let tid_for_pack = transfer_id.clone();
    let boundary_for_pack = boundary.clone();
    let files_for_pack = Arc::clone(&files);
    let fields_for_pack = form_fields.clone();
    let pack_result = tauri::async_runtime::spawn_blocking(move || {
        let mut last_emit = Instant::now();
        let mut last_bytes = 0u64;
        build_inline_multipart_payload(
            &boundary_for_pack,
            &fields_for_pack,
            &files_for_pack,
            MAX_INLINE_UPLOAD_FILES,
            MAX_INLINE_UPLOAD_SINGLE_FILE_BYTES,
            MAX_INLINE_UPLOAD_TOTAL_BYTES,
            |packed_bytes, filename| {
                let elapsed = last_emit.elapsed().as_millis() as u64;
                if packed_bytes.saturating_sub(last_bytes) >= PROGRESS_THROTTLE_BYTES
                    || elapsed >= PROGRESS_THROTTLE_MS
                {
                    last_emit = Instant::now();
                    last_bytes = packed_bytes;
                    emit_progress(
                        &app_for_pack,
                        TransferProgressEvent {
                            transfer_id: tid_for_pack.clone(),
                            direction: "upload",
                            phase: "preparing",
                            sent_bytes: packed_bytes,
                            total_bytes: None,
                            current_file: Some(filename.to_owned()),
                            files_count: Some(files_count_hint),
                        },
                    );
                }
            },
        )
    })
    .await
    .map_err(|_| "upload_prepare_failed".to_owned())?;

    let (body, files_count, total_bytes) = match pack_result {
        Ok(v) => v,
        Err(err) => {
            emit_progress(
                &app,
                TransferProgressEvent {
                    transfer_id: transfer_id.clone(),
                    direction: "upload",
                    phase: "failed",
                    sent_bytes: 0,
                    total_bytes: None,
                    current_file: None,
                    files_count: None,
                },
            );
            return Err(err);
        }
    };

    let (access_token, token_version) = match session.ensure_fresh_access_token(&app, &state).await
    {
        Ok(pair) => pair,
        Err(err) => {
            emit_upload_terminal_progress(&app, &transfer_id, false, total_bytes, files_count);
            return Err(err);
        }
    };

    let mut reply = send_multipart_upload_once(
        &app,
        &state,
        &session,
        &route,
        &idem_key,
        &boundary,
        &transfer_id,
        &access_token,
        body,
        files_count,
        total_bytes,
    )
    .await?;

    if reply.status == 401 {
        let refreshed_token = match session
            .refresh_after_401(&app, &state, token_version)
            .await
        {
            Ok(token) => token,
            Err(err) => {
                emit_upload_terminal_progress(&app, &transfer_id, false, total_bytes, files_count);
                return Err(err);
            }
        };
        let retry_boundary = generate_multipart_boundary();
        let retry_boundary_for_pack = retry_boundary.clone();
        let retry_body = match tauri::async_runtime::spawn_blocking(move || {
            let (rebuilt, _, _) = build_inline_multipart_payload(
                &retry_boundary_for_pack,
                &form_fields,
                &files,
                MAX_INLINE_UPLOAD_FILES,
                MAX_INLINE_UPLOAD_SINGLE_FILE_BYTES,
                MAX_INLINE_UPLOAD_TOTAL_BYTES,
                |_, _| {},
            )?;
            Ok::<Vec<u8>, String>(rebuilt)
        })
        .await
        {
            Ok(Ok(rebuilt)) => rebuilt,
            Ok(Err(err)) => {
                emit_upload_terminal_progress(&app, &transfer_id, false, total_bytes, files_count);
                return Err(err);
            }
            Err(_) => {
                emit_upload_terminal_progress(&app, &transfer_id, false, total_bytes, files_count);
                return Err("upload_prepare_failed".into());
            }
        };
        reply = send_multipart_upload_once(
            &app,
            &state,
            &session,
            &route,
            &idem_key,
            &retry_boundary,
            &transfer_id,
            &refreshed_token,
            retry_body,
            files_count,
            total_bytes,
        )
        .await?;
    }

    emit_upload_terminal_progress(
        &app,
        &transfer_id,
        (200..300).contains(&reply.status),
        total_bytes,
        files_count,
    );

    Ok(InlineUploadResult {
        status: reply.status,
        body: reply.body,
        transfer_id,
        files_count,
        total_bytes,
    })
}

#[tauri::command]
pub async fn hub_download_file(
    window: WebviewWindow,
    app: AppHandle,
    state: State<'_, HubState>,
    route: String,
    suggested_filename: String,
    transfer_id: Option<String>,
    generation: Option<String>,
) -> Result<DownloadResult, String> {
    security::trusted(&window)?;
    if !security::is_file_download_route("GET", &route) {
        return Err("route_not_allowed".into());
    }
    let session = bridge::resolve_session(&state, generation.as_deref())?;
    let transfer_id = resolve_transfer_id(transfer_id, "download")?;
    let safe_name = sanitize_suggested_filename(&suggested_filename);

    let dest_path = tauri::async_runtime::spawn_blocking(move || {
        rfd::FileDialog::new()
            .set_title("保存文件")
            .set_file_name(&safe_name)
            .save_file()
    })
    .await
    .map_err(|_| "file_dialog_failed".to_owned())?;

    let Some(dest_path) = dest_path else {
        return Ok(DownloadResult::cancelled());
    };
    bridge::selected_session(&state, &session.generation)?;

    emit_progress(
        &app,
        TransferProgressEvent {
            transfer_id: transfer_id.clone(),
            direction: "download",
            phase: "downloading",
            sent_bytes: 0,
            total_bytes: None,
            current_file: dest_path
                .file_name()
                .and_then(|s| s.to_str())
                .map(str::to_owned),
            files_count: Some(1),
        },
    );

    let emit_download_failed = || {
        emit_progress(
            &app,
            TransferProgressEvent {
                transfer_id: transfer_id.clone(),
                direction: "download",
                phase: "failed",
                sent_bytes: 0,
                total_bytes: None,
                current_file: None,
                files_count: None,
            },
        );
    };

    let (access_token, token_version) = match session.ensure_fresh_access_token(&app, &state).await
    {
        Ok(pair) => pair,
        Err(err) => {
            emit_download_failed();
            return Err(err);
        }
    };

    let client = transfer_client(600)?;
    let url = format!("{}{}", session.base, route);
    let mut response = match client
        .get(&url)
        .bearer_auth(&access_token)
        .header("X-CloudHelm-Api-Schema", API_SCHEMA)
        .send()
        .await
    {
        Ok(resp) => resp,
        Err(_) => {
            emit_download_failed();
            return Err("hub_unreachable".into());
        }
    };

    if let Err(err) = check_hub_schema_header(&response) {
        emit_download_failed();
        return Err(err);
    }

    if response.status().as_u16() == 401 {
        let refreshed_token = match session
            .refresh_after_401(&app, &state, token_version)
            .await
        {
            Ok(token) => token,
            Err(err) => {
                emit_download_failed();
                return Err(err);
            }
        };
        response = match client
            .get(&url)
            .bearer_auth(&refreshed_token)
            .header("X-CloudHelm-Api-Schema", API_SCHEMA)
            .send()
            .await
        {
            Ok(resp) => resp,
            Err(_) => {
                emit_download_failed();
                return Err("hub_unreachable".into());
            }
        };
        if let Err(err) = check_hub_schema_header(&response) {
            emit_download_failed();
            return Err(err);
        }
    }

    let status = response.status();
    if !status.is_success() {
        let err_msg = format_error_response(response, "download_failed").await;
        emit_download_failed();
        return Err(err_msg);
    }

    let content_type = normalize_content_type(response.headers());
    let total_bytes = response.content_length();
    let display_name = dest_path
        .file_name()
        .and_then(|s| s.to_str())
        .map(str::to_owned);

    let tmp_path = make_temp_download_path(&dest_path);
    let mut guard = TempFileGuard::new(tmp_path.clone());
    let file = File::create(&tmp_path).map_err(|_| "download_save_failed")?;
    let mut writer = BufWriter::with_capacity(IO_CHUNK_BYTES, file);
    let mut bytes_written = 0u64;
    let mut last_emit = Instant::now();
    let mut last_bytes = 0u64;

    loop {
        let chunk = match response.chunk().await {
            Ok(Some(c)) => c,
            Ok(None) => break,
            Err(_) => {
                drop(writer);
                emit_progress(
                    &app,
                    TransferProgressEvent {
                        transfer_id: transfer_id.clone(),
                        direction: "download",
                        phase: "failed",
                        sent_bytes: bytes_written,
                        total_bytes,
                        current_file: display_name.clone(),
                        files_count: Some(1),
                    },
                );
                return Err("download_stream_interrupted".into());
            }
        };
        if let Err(err) = bridge::selected_session(&state, &session.generation) {
            drop(writer);
            emit_progress(
                &app,
                TransferProgressEvent {
                    transfer_id: transfer_id.clone(),
                    direction: "download",
                    phase: "failed",
                    sent_bytes: bytes_written,
                    total_bytes,
                    current_file: display_name.clone(),
                    files_count: Some(1),
                },
            );
            return Err(err);
        }
        if writer.write_all(&chunk).is_err() {
            drop(writer);
            emit_progress(
                &app,
                TransferProgressEvent {
                    transfer_id: transfer_id.clone(),
                    direction: "download",
                    phase: "failed",
                    sent_bytes: bytes_written,
                    total_bytes,
                    current_file: display_name.clone(),
                    files_count: Some(1),
                },
            );
            return Err("download_save_failed".into());
        }
        bytes_written = bytes_written.saturating_add(chunk.len() as u64);
        let elapsed = last_emit.elapsed().as_millis() as u64;
        if bytes_written.saturating_sub(last_bytes) >= PROGRESS_THROTTLE_BYTES
            || elapsed >= PROGRESS_THROTTLE_MS
        {
            last_emit = Instant::now();
            last_bytes = bytes_written;
            emit_progress(
                &app,
                TransferProgressEvent {
                    transfer_id: transfer_id.clone(),
                    direction: "download",
                    phase: "downloading",
                    sent_bytes: bytes_written,
                    total_bytes,
                    current_file: display_name.clone(),
                    files_count: Some(1),
                },
            );
        }
    }

    if writer.flush().is_err() {
        drop(writer);
        emit_progress(
            &app,
            TransferProgressEvent {
                transfer_id: transfer_id.clone(),
                direction: "download",
                phase: "failed",
                sent_bytes: bytes_written,
                total_bytes,
                current_file: display_name.clone(),
                files_count: Some(1),
            },
        );
        return Err("download_save_failed".into());
    }
    let inner_file = match writer.into_inner() {
        Ok(f) => f,
        Err(_) => {
            emit_progress(
                &app,
                TransferProgressEvent {
                    transfer_id: transfer_id.clone(),
                    direction: "download",
                    phase: "failed",
                    sent_bytes: bytes_written,
                    total_bytes,
                    current_file: display_name.clone(),
                    files_count: Some(1),
                },
            );
            return Err("download_save_failed".into());
        }
    };
    let _ = inner_file.sync_all();
    drop(inner_file);

    if let Err(err) = bridge::selected_session(&state, &session.generation) {
        emit_progress(
            &app,
            TransferProgressEvent {
                transfer_id: transfer_id.clone(),
                direction: "download",
                phase: "failed",
                sent_bytes: bytes_written,
                total_bytes,
                current_file: display_name.clone(),
                files_count: Some(1),
            },
        );
        return Err(err);
    }
    if let Err(err) = commit_temp_file(&tmp_path, &dest_path) {
        emit_progress(
            &app,
            TransferProgressEvent {
                transfer_id: transfer_id.clone(),
                direction: "download",
                phase: "failed",
                sent_bytes: bytes_written,
                total_bytes,
                current_file: display_name.clone(),
                files_count: Some(1),
            },
        );
        return Err(err);
    }
    guard.disarm();

    emit_progress(
        &app,
        TransferProgressEvent {
            transfer_id: transfer_id.clone(),
            direction: "download",
            phase: "completed",
            sent_bytes: bytes_written,
            total_bytes: total_bytes.or(Some(bytes_written)),
            current_file: display_name,
            files_count: Some(1),
        },
    );

    Ok(DownloadResult {
        cancelled: false,
        saved_path: Some(dest_path.to_string_lossy().into_owned()),
        bytes_written: Some(bytes_written),
        content_type: Some(content_type),
        transfer_id: Some(transfer_id),
    })
}

#[tauri::command]
pub async fn hub_fetch_binary_preview(
    window: WebviewWindow,
    app: AppHandle,
    state: State<'_, HubState>,
    route: String,
    generation: Option<String>,
) -> Result<BinaryPreviewResult, String> {
    security::trusted(&window)?;
    if !security::is_file_raw_route("GET", &route) {
        return Err("route_not_allowed".into());
    }
    let session = bridge::resolve_session(&state, generation.as_deref())?;
    let url = format!("{}{}", session.base, route);
    let (access_token, token_version) = session.ensure_fresh_access_token(&app, &state).await?;
    let mut response = session
        .client
        .get(&url)
        .bearer_auth(&access_token)
        .header("X-CloudHelm-Api-Schema", API_SCHEMA)
        .timeout(Duration::from_secs(30))
        .send()
        .await
        .map_err(|_| "hub_unreachable")?;

    check_hub_schema_header(&response)?;
    if response.status().as_u16() == 401 {
        let refreshed_token = session
            .refresh_after_401(&app, &state, token_version)
            .await?;
        response = session
            .client
            .get(&url)
            .bearer_auth(&refreshed_token)
            .header("X-CloudHelm-Api-Schema", API_SCHEMA)
            .timeout(Duration::from_secs(30))
            .send()
            .await
            .map_err(|_| "hub_unreachable")?;
        check_hub_schema_header(&response)?;
    }
    let status = response.status();
    if !status.is_success() {
        return Err(format_error_response(response, "preview_fetch_failed").await);
    }
    if response
        .content_length()
        .is_some_and(|len| len > MAX_BINARY_PREVIEW_BYTES as u64)
    {
        return Err("preview_too_large".into());
    }

    let content_type = normalize_content_type(response.headers());
    let mut bytes = Vec::new();
    while let Some(chunk) = response
        .chunk()
        .await
        .map_err(|_| "preview_stream_interrupted")?
    {
        if bytes.len().saturating_add(chunk.len()) > MAX_BINARY_PREVIEW_BYTES {
            return Err("preview_too_large".into());
        }
        bytes.extend_from_slice(&chunk);
    }
    bridge::selected_session(&state, &session.generation)?;

    let size_bytes = bytes.len();
    let base64 = encode_base64(&bytes);
    Ok(BinaryPreviewResult {
        content_type,
        base64,
        size_bytes,
    })
}

#[cfg(test)]
mod tests {
    use super::{
        build_inline_multipart_payload, build_multipart_payload, collect_upload_entries,
        commit_temp_file, decode_base64, encode_base64, make_temp_download_path, parse_pick_mode,
        sanitize_suggested_filename, validate_inline_filename, validate_upload_form_fields,
        DownloadResult, InlineUploadFile, InlineUploadResult, PickMode, PickSelection,
        TempFileGuard, UploadFormFields, UploadResult, MAX_INLINE_UPLOAD_FILES,
        MAX_INLINE_UPLOAD_SINGLE_FILE_BYTES, MAX_INLINE_UPLOAD_TOTAL_BYTES, MAX_UPLOAD_FILES,
        MAX_UPLOAD_SINGLE_FILE_BYTES, MAX_UPLOAD_TOTAL_BYTES,
    };
    use crate::security::{is_file_download_route, is_file_raw_route, is_file_upload_route};
    use std::fs;
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicU64, Ordering};

    static TEST_DIR_SEQ: AtomicU64 = AtomicU64::new(1);

    fn create_temp_test_dir(tag: &str) -> PathBuf {
        let seq = TEST_DIR_SEQ.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "cloudhelm-file-transfer-{tag}-{}-{seq}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn empty_fields() -> UploadFormFields {
        UploadFormFields {
            target_dir: None,
            extract_archive: None,
            commit_message: None,
            expected_commit: None,
            branch: None,
            display_name: None,
            default_branch: None,
            expected_workspace_revision: None,
            expected_project_revision: None,
        }
    }

    #[test]
    fn base64_encoder_matches_rfc4648_vectors_and_binary_bytes() {
        for (plain, expected) in [
            (&b""[..], ""),
            (&b"f"[..], "Zg=="),
            (&b"fo"[..], "Zm8="),
            (&b"foo"[..], "Zm9v"),
            (&b"foob"[..], "Zm9vYg=="),
            (&b"fooba"[..], "Zm9vYmE="),
            (&b"foobar"[..], "Zm9vYmFy"),
            (&[0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a][..], "iVBORw0KGgo="),
        ] {
            assert_eq!(encode_base64(plain), expected);
        }
    }

    #[test]
    fn directory_traversal_skips_git_node_modules_and_enforces_limits() {
        let root = create_temp_test_dir("dir-filter");
        fs::create_dir_all(root.join(".git/objects")).unwrap();
        fs::write(root.join(".git/config"), b"secret-git-config").unwrap();
        fs::create_dir_all(root.join("node_modules/pkg")).unwrap();
        fs::write(root.join("node_modules/pkg/index.js"), b"module.exports = 1").unwrap();
        fs::create_dir_all(root.join("src/components")).unwrap();
        fs::write(root.join("src/components/App.tsx"), b"export const App = () => null;").unwrap();
        fs::write(root.join("README.md"), b"# CloudHelm\n").unwrap();

        let (entries, total) = collect_upload_entries(
            &PickSelection::Directory(root.clone()),
            MAX_UPLOAD_FILES,
            MAX_UPLOAD_SINGLE_FILE_BYTES,
            MAX_UPLOAD_TOTAL_BYTES,
        )
        .unwrap();
        let rels: Vec<&str> = entries.iter().map(|e| e.relative_path.as_str()).collect();
        assert_eq!(rels, vec!["README.md", "src/components/App.tsx"]);
        assert_eq!(total, (b"# CloudHelm\n".len() + b"export const App = () => null;".len()) as u64);

        // 文件数超限必须拒绝
        assert_eq!(
            collect_upload_entries(
                &PickSelection::Directory(root.clone()),
                1,
                MAX_UPLOAD_SINGLE_FILE_BYTES,
                MAX_UPLOAD_TOTAL_BYTES,
            )
            .err()
            .as_deref(),
            Some("upload_too_many_files")
        );

        // 单文件大小超限必须拒绝
        assert_eq!(
            collect_upload_entries(
                &PickSelection::Directory(root.clone()),
                MAX_UPLOAD_FILES,
                16,
                MAX_UPLOAD_TOTAL_BYTES,
            )
            .err()
            .as_deref(),
            Some("upload_file_too_large")
        );

        // 总大小超限必须拒绝
        assert_eq!(
            collect_upload_entries(
                &PickSelection::Directory(root.clone()),
                MAX_UPLOAD_FILES,
                MAX_UPLOAD_SINGLE_FILE_BYTES,
                20,
            )
            .err()
            .as_deref(),
            Some("upload_total_too_large")
        );

        // 仅含 .git 的目录过滤后应报 upload_no_files_selected
        let git_only = create_temp_test_dir("git-only");
        fs::create_dir_all(git_only.join(".git")).unwrap();
        fs::write(git_only.join(".git/HEAD"), b"ref: refs/heads/main\n").unwrap();
        assert_eq!(
            collect_upload_entries(
                &PickSelection::Directory(git_only.clone()),
                MAX_UPLOAD_FILES,
                MAX_UPLOAD_SINGLE_FILE_BYTES,
                MAX_UPLOAD_TOTAL_BYTES,
            )
            .err()
            .as_deref(),
            Some("upload_no_files_selected")
        );
        let _ = fs::remove_dir_all(&git_only);

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn multipart_payload_encodes_fields_and_relative_file_paths() {
        let root = create_temp_test_dir("multipart");
        fs::create_dir_all(root.join("docs")).unwrap();
        fs::write(root.join("docs/说明.md"), "你好 CloudHelm".as_bytes()).unwrap();
        fs::write(root.join("bin.dat"), [0x00, 0xff, 0x0d, 0x0a, 0x42]).unwrap();
        fs::write(root.join("empty.txt"), []).unwrap();

        let (entries, _) = collect_upload_entries(
            &PickSelection::Directory(root.clone()),
            MAX_UPLOAD_FILES,
            MAX_UPLOAD_SINGLE_FILE_BYTES,
            MAX_UPLOAD_TOTAL_BYTES,
        )
        .unwrap();

        let fields = UploadFormFields {
            target_dir: Some("packages/app".into()),
            extract_archive: Some(false),
            commit_message: Some("上传初始化源码".into()),
            expected_commit: Some("abc123def".into()),
            branch: Some("main".into()),
            display_name: Some("示例仓库".into()),
            default_branch: Some("main".into()),
            expected_workspace_revision: Some(7),
            expected_project_revision: Some(3),
        };
        validate_upload_form_fields(&fields).unwrap();

        let mut progress_hits = Vec::new();
        let boundary = "----CloudHelmTestBoundary0123456789";
        let (payload, total_read) = build_multipart_payload(
            boundary,
            &fields,
            &entries,
            MAX_UPLOAD_SINGLE_FILE_BYTES,
            MAX_UPLOAD_TOTAL_BYTES,
            |bytes, path| progress_hits.push((bytes, path.to_owned())),
        )
        .unwrap();

        assert_eq!(total_read, ("你好 CloudHelm".len() + 5) as u64);
        assert_eq!(progress_hits.len(), 2);

        let text_lossy = String::from_utf8_lossy(&payload);
        assert!(text_lossy.contains("name=\"target_dir\"\r\n\r\npackages/app\r\n"));
        assert!(text_lossy.contains("name=\"extract_archive\"\r\n\r\nfalse\r\n"));
        assert!(text_lossy.contains("name=\"commit_message\"\r\n\r\n上传初始化源码\r\n"));
        assert!(text_lossy.contains("name=\"expected_commit\"\r\n\r\nabc123def\r\n"));
        assert!(text_lossy.contains("name=\"branch\"\r\n\r\nmain\r\n"));
        assert!(text_lossy.contains("name=\"display_name\"\r\n\r\n示例仓库\r\n"));
        assert!(text_lossy.contains("name=\"default_branch\"\r\n\r\nmain\r\n"));
        assert!(text_lossy.contains("name=\"expected_workspace_revision\"\r\n\r\n7\r\n"));
        assert!(text_lossy.contains("name=\"expected_project_revision\"\r\n\r\n3\r\n"));
        assert!(text_lossy.contains("name=\"files\"; filename=\"bin.dat\"\r\nContent-Type: application/octet-stream\r\n\r\n"));
        assert!(text_lossy.contains("name=\"files\"; filename=\"docs/说明.md\"\r\nContent-Type: application/octet-stream\r\n\r\n你好 CloudHelm\r\n"));
        assert!(text_lossy.contains("name=\"files\"; filename=\"empty.txt\"\r\nContent-Type: application/octet-stream\r\n\r\n\r\n"));
        assert!(payload.ends_with(format!("--{boundary}--\r\n").as_bytes()));
        assert!(payload.windows(5).any(|w| w == [0x00, 0xff, 0x0d, 0x0a, 0x42]));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn cancellation_payloads_route_guards_and_form_validation_reject_unsafe_inputs() {
        let upload_cancel = serde_json::to_value(UploadResult::cancelled()).unwrap();
        assert_eq!(upload_cancel, serde_json::json!({ "cancelled": true }));
        let download_cancel = serde_json::to_value(DownloadResult::cancelled()).unwrap();
        assert_eq!(download_cancel, serde_json::json!({ "cancelled": true }));

        assert_eq!(parse_pick_mode("files"), Ok(PickMode::Files));
        assert_eq!(parse_pick_mode("directory"), Ok(PickMode::Directory));
        assert_eq!(parse_pick_mode("archive"), Ok(PickMode::Archive));
        assert_eq!(parse_pick_mode("symlink"), Err("pick_mode_invalid".into()));

        // 路由拦截校验：上传、下载、raw 预览互不越权
        assert!(is_file_upload_route("POST", "/api/projects/p1/repositories/r1/files/upload"));
        assert!(is_file_upload_route("POST", "/api/projects/p1/repositories/import-upload"));
        assert!(is_file_upload_route("POST", "/api/workspaces/ws-1/files/upload"));
        assert!(!is_file_upload_route("GET", "/api/workspaces/ws-1/files/upload"));
        assert!(!is_file_upload_route("POST", "/api/projects/p1/repositories/r1/raw"));

        assert!(is_file_download_route("GET", "/api/projects/p1/repositories/r1/archive?format=zip"));
        assert!(!is_file_raw_route("GET", "/api/projects/p1/repositories/r1/archive?format=zip"));
        assert!(is_file_raw_route("GET", "/api/projects/p1/repositories/r1/raw?path=assets/logo.png"));
        assert!(!is_file_raw_route("GET", "/api/projects/p1/repositories/r1/raw?path=../secret.png"));

        // 表单路径/分支注入防护
        let mut bad_dir = empty_fields();
        bad_dir.target_dir = Some("../escape".into());
        assert_eq!(validate_upload_form_fields(&bad_dir).err().as_deref(), Some("upload_target_dir_invalid"));

        let mut bad_branch = empty_fields();
        bad_branch.branch = Some("main/../evil".into());
        assert_eq!(validate_upload_form_fields(&bad_branch).err().as_deref(), Some("upload_branch_invalid"));

        let mut bad_commit = empty_fields();
        bad_commit.expected_commit = Some("abc\ndef".into());
        assert_eq!(validate_upload_form_fields(&bad_commit).err().as_deref(), Some("upload_commit_invalid"));

        // 建议文件名净化
        assert_eq!(sanitize_suggested_filename("../../etc/passwd"), "passwd");
        assert_eq!(sanitize_suggested_filename("repo:v1*?.zip"), "repo_v1__.zip");
        assert_eq!(sanitize_suggested_filename("..."), "download");
        assert_eq!(sanitize_suggested_filename("报告.tar.gz"), "报告.tar.gz");
    }

    #[test]
    fn temp_file_guard_cleans_up_on_failure_and_commits_on_success() {
        let dir = create_temp_test_dir("download-temp");
        let dest = dir.join("bundle.zip");

        // 失败路径：未 disarm 离开作用域自动清理残缺临时文件
        let abandoned = make_temp_download_path(&dest);
        {
            let _guard = TempFileGuard::new(abandoned.clone());
            fs::write(&abandoned, b"partial-data").unwrap();
            assert!(abandoned.exists());
        }
        assert!(!abandoned.exists(), "失败时应自动删除残缺临时文件");

        // 成功路径：覆盖已有文件并保留最终内容
        fs::write(&dest, b"old-content").unwrap();
        let tmp = make_temp_download_path(&dest);
        {
            let mut guard = TempFileGuard::new(tmp.clone());
            fs::write(&tmp, b"new-zip-bytes").unwrap();
            commit_temp_file(&tmp, &dest).unwrap();
            guard.disarm();
        }
        assert!(!tmp.exists());
        assert_eq!(fs::read(&dest).unwrap(), b"new-zip-bytes");

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn base64_decoder_roundtrips_ignores_whitespace_and_rejects_invalid_inputs() {
        // RFC 4648 标准向量与编解码往返
        for (plain, encoded) in [
            (&b""[..], ""),
            (&b"f"[..], "Zg=="),
            (&b"fo"[..], "Zm8="),
            (&b"foo"[..], "Zm9v"),
            (&b"foob"[..], "Zm9vYg=="),
            (&b"fooba"[..], "Zm9vYmE="),
            (&b"foobar"[..], "Zm9vYmFy"),
            (&[0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a][..], "iVBORw0KGgo="),
        ] {
            assert_eq!(decode_base64(encoded).unwrap(), plain);
            assert_eq!(decode_base64(&encode_base64(plain)).unwrap(), plain);
        }

        // 0..=255 全字节表与多长度往返
        let all_bytes: Vec<u8> = (0u8..=255u8).collect();
        let all_encoded = encode_base64(&all_bytes);
        assert_eq!(decode_base64(&all_encoded).unwrap(), all_bytes);

        // 忽略 ASCII 空白（空格、制表符、换行）
        assert_eq!(decode_base64("  \r\n\t  ").unwrap(), Vec::<u8>::new());
        assert_eq!(decode_base64("Zm 9v\r\nYm\tFy").unwrap(), b"foobar");

        // 非法字符、长度、填充位置与填充后尾随数据均必须拒绝
        for bad in [
            "Z",
            "Zg=",
            "Zg=A",
            "====",
            "=Zg=",
            "Z=g=",
            "Zg==AAAA",
            "Zm8=AAAA",
            "Zg@=",
            "Zm9v\u{0000}",
            "Zh==", // 非零填充位
            "Zm9=", // 非零填充位
        ] {
            assert_eq!(
                decode_base64(bad).err().as_deref(),
                Some("upload_base64_invalid"),
                "非法 Base64 应拒绝: {bad:?}"
            );
        }
    }

    #[test]
    fn inline_upload_validates_filenames_limits_and_encodes_multipart() {
        // 非法文件名必须全部拒绝
        let long_name = format!("{}.png", "a".repeat(252));
        for bad_name in [
            "",
            "   ",
            ".",
            "..",
            "../secret.txt",
            "sub/file.png",
            "sub\\file.png",
            "foo..bar.png",
            ".git",
            ".GIT",
            "bad\0name.png",
            "bad\nname.png",
            "C:foo.png",
            long_name.as_str(),
        ] {
            assert_eq!(
                validate_inline_filename(bad_name).err().as_deref(),
                Some("upload_path_invalid"),
                "非法文件名应拒绝: {bad_name:?}"
            );
        }

        // 合法文件名放行（含中文与空格）
        for ok_name in ["pasted-20261229-201005-1.png", "需求 说明.pdf", "data_v1.2.csv"] {
            assert_eq!(validate_inline_filename(ok_name).unwrap(), ok_name);
        }

        // 空文件列表拒绝
        let boundary = "----CloudHelmInlineTestBoundary";
        let fields = UploadFormFields {
            target_dir: Some("uploads".into()),
            extract_archive: Some(false),
            expected_workspace_revision: Some(12),
            ..empty_fields()
        };
        assert_eq!(
            build_inline_multipart_payload(
                boundary,
                &fields,
                &[],
                MAX_INLINE_UPLOAD_FILES,
                MAX_INLINE_UPLOAD_SINGLE_FILE_BYTES,
                MAX_INLINE_UPLOAD_TOTAL_BYTES,
                |_, _| {},
            )
            .err()
            .as_deref(),
            Some("upload_no_files_selected")
        );

        // 文件数量超限拒绝（> 64）
        let too_many: Vec<InlineUploadFile> = (0..=MAX_INLINE_UPLOAD_FILES)
            .map(|i| InlineUploadFile {
                filename: format!("f-{i}.txt"),
                content_base64: encode_base64(b"a"),
                content_type: Some("text/plain".into()),
            })
            .collect();
        assert_eq!(
            build_inline_multipart_payload(
                boundary,
                &fields,
                &too_many,
                MAX_INLINE_UPLOAD_FILES,
                MAX_INLINE_UPLOAD_SINGLE_FILE_BYTES,
                MAX_INLINE_UPLOAD_TOTAL_BYTES,
                |_, _| {},
            )
            .err()
            .as_deref(),
            Some("upload_too_many_files")
        );

        // 单文件解码超限拒绝
        let single_big = vec![InlineUploadFile {
            filename: "big.bin".into(),
            content_base64: encode_base64(&[0x55u8; 32]),
            content_type: None,
        }];
        assert_eq!(
            build_inline_multipart_payload(
                boundary,
                &fields,
                &single_big,
                MAX_INLINE_UPLOAD_FILES,
                16,
                MAX_INLINE_UPLOAD_TOTAL_BYTES,
                |_, _| {},
            )
            .err()
            .as_deref(),
            Some("upload_file_too_large")
        );

        // 总大小超限拒绝
        let total_big = vec![
            InlineUploadFile {
                filename: "a.bin".into(),
                content_base64: encode_base64(&[1u8; 12]),
                content_type: None,
            },
            InlineUploadFile {
                filename: "b.bin".into(),
                content_base64: encode_base64(&[2u8; 12]),
                content_type: None,
            },
        ];
        assert_eq!(
            build_inline_multipart_payload(
                boundary,
                &fields,
                &total_big,
                MAX_INLINE_UPLOAD_FILES,
                16,
                20,
                |_, _| {},
            )
            .err()
            .as_deref(),
            Some("upload_total_too_large")
        );

        // JSON 反序列化同时兼容 snake_case 与 camelCase
        let parsed_snake: InlineUploadFile = serde_json::from_value(serde_json::json!({
            "filename": "shot.png",
            "content_base64": "iVBORw0KGgo=",
            "content_type": "image/png"
        }))
        .unwrap();
        assert_eq!(parsed_snake.filename, "shot.png");
        assert_eq!(parsed_snake.content_type.as_deref(), Some("image/png"));

        let parsed_camel: InlineUploadFile = serde_json::from_value(serde_json::json!({
            "filename": "shot2.png",
            "contentBase64": "iVBORw0KGgo=",
            "contentType": "image/png"
        }))
        .unwrap();
        assert_eq!(parsed_camel.content_base64, "iVBORw0KGgo=");

        // 合法 inline multipart 编码验证（含二进制 PNG、空文件与恶意 Content-Type 净化）
        let png_sig = [0x89u8, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
        let inline_files = vec![
            InlineUploadFile {
                filename: "pasted-20261229-201005-1.png".into(),
                content_base64: encode_base64(&png_sig),
                content_type: Some("image/png; charset=binary".into()),
            },
            InlineUploadFile {
                filename: "备注.txt".into(),
                content_base64: encode_base64("你好世界".as_bytes()),
                content_type: Some("text/plain\r\nX-Evil: 1".into()),
            },
            InlineUploadFile {
                filename: "empty.log".into(),
                content_base64: String::new(),
                content_type: None,
            },
        ];

        let mut progress = Vec::new();
        let (payload, count, total_bytes) = build_inline_multipart_payload(
            boundary,
            &fields,
            &inline_files,
            MAX_INLINE_UPLOAD_FILES,
            MAX_INLINE_UPLOAD_SINGLE_FILE_BYTES,
            MAX_INLINE_UPLOAD_TOTAL_BYTES,
            |bytes, name| progress.push((bytes, name.to_owned())),
        )
        .unwrap();

        assert_eq!(count, 3);
        assert_eq!(total_bytes, (png_sig.len() + "你好世界".len()) as u64);
        assert_eq!(progress.len(), 3);
        assert_eq!(progress[0].1, "pasted-20261229-201005-1.png");
        assert_eq!(progress[2].0, total_bytes);

        let text_lossy = String::from_utf8_lossy(&payload);
        assert!(text_lossy.contains("name=\"target_dir\"\r\n\r\nuploads\r\n"));
        assert!(text_lossy.contains("name=\"extract_archive\"\r\n\r\nfalse\r\n"));
        assert!(text_lossy.contains("name=\"expected_workspace_revision\"\r\n\r\n12\r\n"));
        assert!(text_lossy.contains(
            "name=\"files\"; filename=\"pasted-20261229-201005-1.png\"\r\nContent-Type: image/png\r\n\r\n"
        ));
        assert!(text_lossy.contains(
            "name=\"files\"; filename=\"备注.txt\"\r\nContent-Type: application/octet-stream\r\n\r\n你好世界\r\n"
        ));
        assert!(!text_lossy.contains("X-Evil"));
        assert!(text_lossy.contains(
            "name=\"files\"; filename=\"empty.log\"\r\nContent-Type: application/octet-stream\r\n\r\n\r\n"
        ));
        assert!(payload.windows(png_sig.len()).any(|w| w == png_sig));
        assert!(payload.ends_with(format!("--{boundary}--\r\n").as_bytes()));

        // 返回体序列化结构校验
        let result_json = serde_json::to_value(InlineUploadResult {
            status: 200,
            body: serde_json::json!({ "uploaded_paths": ["uploads/pasted-20261229-201005-1.png"] }),
            transfer_id: "upload-1".into(),
            files_count: 1,
            total_bytes: 8,
        })
        .unwrap();
        assert_eq!(
            result_json,
            serde_json::json!({
                "status": 200,
                "body": { "uploaded_paths": ["uploads/pasted-20261229-201005-1.png"] },
                "transfer_id": "upload-1",
                "files_count": 1,
                "total_bytes": 8
            })
        );
    }
}
