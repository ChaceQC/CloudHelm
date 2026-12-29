//! Windows Desktop 本地加密对话缓存密码学原语：
//! Windows CNG AES-256-GCM + BCryptGenRandom + DPAPI（当前用户作用域）+ HKDF-SHA256 + zlib + zeroize。

use flate2::{read::ZlibDecoder, write::ZlibEncoder, Compression};
use sha2::{Digest, Sha256};
use std::{
    fmt::Write as _,
    fs,
    io::{Read, Write},
    path::Path,
    sync::atomic::{AtomicU64, Ordering},
};
use zeroize::Zeroizing;

pub const KEY_LEN: usize = 32;
pub const NONCE_LEN: usize = 12;
pub const TAG_LEN: usize = 16;
pub const DPAPI_ENTROPY: &[u8] = b"cloudhelm-desktop-conv-cache-kek-v1";
pub const KEK_FILE_NAME: &str = "kek.dpapi";
const WRAPPED_DEK_VERSION: u8 = 1;
const WRAPPED_DEK_LEN: usize = 1 + NONCE_LEN + TAG_LEN + KEY_LEN;

static TMP_SEQ: AtomicU64 = AtomicU64::new(1);

pub type KeyBytes = Zeroizing<[u8; KEY_LEN]>;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SealedBlob {
    pub nonce: [u8; NONCE_LEN],
    pub tag: [u8; TAG_LEN],
    pub ciphertext: Vec<u8>,
}

pub fn compute_scope_id(canonical_base: &str, user_id: &str) -> String {
    compute_scope_id_from_account(&format!("{canonical_base}|{user_id}"))
}

pub fn compute_scope_id_from_account(account: &str) -> String {
    let digest = Sha256::digest(account.as_bytes());
    let mut out = String::with_capacity(64);
    for b in digest {
        let _ = write!(&mut out, "{b:02x}");
    }
    out
}

pub fn scope_dir_name(scope_id: &str) -> &str {
    &scope_id[..scope_id.len().min(32)]
}

fn hmac_sha256(key: &[u8], data: &[u8]) -> KeyBytes {
    const BLOCK: usize = 64;
    let mut key_block = Zeroizing::new([0u8; BLOCK]);
    if key.len() > BLOCK {
        key_block[..KEY_LEN].copy_from_slice(&Sha256::digest(key));
    } else {
        key_block[..key.len()].copy_from_slice(key);
    }
    let (mut ipad, mut opad) = (Zeroizing::new([0x36u8; BLOCK]), Zeroizing::new([0x5cu8; BLOCK]));
    for i in 0..BLOCK {
        ipad[i] ^= key_block[i];
        opad[i] ^= key_block[i];
    }
    let mut inner = Sha256::new();
    inner.update(&*ipad);
    inner.update(data);
    let mut inner_digest = Zeroizing::new([0u8; KEY_LEN]);
    inner_digest.copy_from_slice(&inner.finalize());

    let mut outer = Sha256::new();
    outer.update(&*opad);
    outer.update(&*inner_digest);
    let mut out = Zeroizing::new([0u8; KEY_LEN]);
    out.copy_from_slice(&outer.finalize());
    out
}

pub fn hkdf_sha256_32(salt: &[u8], ikm: &[u8], info: &[u8]) -> KeyBytes {
    let zero_salt = [0u8; KEY_LEN];
    let prk = hmac_sha256(if salt.is_empty() { &zero_salt[..] } else { salt }, ikm);
    let mut expand_input = Zeroizing::new(Vec::with_capacity(info.len() + 1));
    expand_input.extend_from_slice(info);
    expand_input.push(1u8);
    hmac_sha256(&*prk, &expand_input)
}

pub fn derive_session_key(
    account_dek: &[u8; KEY_LEN],
    scope_id: &str,
    project_id: &str,
    session_id: &str,
) -> KeyBytes {
    let info = format!("cloudhelm-conv-v1|{project_id}|{session_id}");
    hkdf_sha256_32(scope_id.as_bytes(), account_dek, info.as_bytes())
}

pub fn random_key() -> Result<KeyBytes, String> {
    let mut key = Zeroizing::new([0u8; KEY_LEN]);
    fill_random(&mut *key)?;
    Ok(key)
}

pub fn random_nonce() -> Result<[u8; NONCE_LEN], String> {
    let mut nonce = [0u8; NONCE_LEN];
    fill_random(&mut nonce)?;
    Ok(nonce)
}

pub fn wrap_account_dek(
    device_kek: &[u8; KEY_LEN],
    scope_id: &str,
    dek: &[u8; KEY_LEN],
) -> Result<Vec<u8>, String> {
    let aad = format!("cloudhelm-conv-dek-v1|{scope_id}");
    let sealed = aes_gcm_encrypt(device_kek, aad.as_bytes(), dek)?;
    let mut out = Vec::with_capacity(WRAPPED_DEK_LEN);
    out.push(WRAPPED_DEK_VERSION);
    out.extend_from_slice(&sealed.nonce);
    out.extend_from_slice(&sealed.tag);
    out.extend_from_slice(&sealed.ciphertext);
    Ok(out)
}

pub fn unwrap_account_dek(
    device_kek: &[u8; KEY_LEN],
    scope_id: &str,
    wrapped: &[u8],
) -> Result<KeyBytes, String> {
    if wrapped.len() != WRAPPED_DEK_LEN || wrapped[0] != WRAPPED_DEK_VERSION {
        return Err("crypto_dek_invalid".into());
    }
    let aad = format!("cloudhelm-conv-dek-v1|{scope_id}");
    let plain = aes_gcm_decrypt(
        device_kek,
        aad.as_bytes(),
        &wrapped[1..1 + NONCE_LEN],
        &wrapped[1 + NONCE_LEN..1 + NONCE_LEN + TAG_LEN],
        &wrapped[1 + NONCE_LEN + TAG_LEN..],
    )?;
    if plain.len() != KEY_LEN {
        return Err("crypto_dek_invalid".into());
    }
    let mut key = Zeroizing::new([0u8; KEY_LEN]);
    key.copy_from_slice(&plain);
    Ok(key)
}

pub fn compress_and_seal(key: &[u8; KEY_LEN], aad: &[u8], plaintext: &[u8]) -> Result<SealedBlob, String> {
    let mut encoder = ZlibEncoder::new(Vec::new(), Compression::fast());
    encoder.write_all(plaintext).map_err(|_| "crypto_compress_failed")?;
    let compressed = Zeroizing::new(encoder.finish().map_err(|_| "crypto_compress_failed")?);
    aes_gcm_encrypt(key, aad, &compressed)
}

pub fn open_and_decompress(
    key: &[u8; KEY_LEN],
    aad: &[u8],
    nonce: &[u8],
    tag: &[u8],
    ciphertext: &[u8],
    max_plain_bytes: usize,
) -> Result<Zeroizing<Vec<u8>>, String> {
    let compressed = aes_gcm_decrypt(key, aad, nonce, tag, ciphertext)?;
    let mut limited = ZlibDecoder::new(compressed.as_slice()).take((max_plain_bytes as u64).saturating_add(1));
    let mut out = Zeroizing::new(Vec::new());
    limited.read_to_end(&mut out).map_err(|_| "crypto_decompress_failed")?;
    if out.len() > max_plain_bytes {
        return Err("crypto_decompress_limit_exceeded".into());
    }
    Ok(out)
}

pub fn load_or_create_device_kek(cache_root: &Path) -> Result<KeyBytes, String> {
    fs::create_dir_all(cache_root).map_err(|_| "crypto_kek_unavailable")?;
    mark_not_content_indexed(cache_root);
    let kek_path = cache_root.join(KEK_FILE_NAME);
    if kek_path.exists() {
        return read_device_kek(&kek_path);
    }
    let kek = random_key()?;
    let protected = dpapi_protect(&*kek, DPAPI_ENTROPY)?;
    let tmp_path = cache_root.join(format!(
        "{KEK_FILE_NAME}.tmp.{}.{}",
        std::process::id(),
        TMP_SEQ.fetch_add(1, Ordering::Relaxed)
    ));
    fs::write(&tmp_path, &protected).map_err(|_| "crypto_kek_unavailable")?;
    if fs::rename(&tmp_path, &kek_path).is_err() {
        let _ = fs::remove_file(&tmp_path);
        return if kek_path.exists() { read_device_kek(&kek_path) } else { Err("crypto_kek_unavailable".into()) };
    }
    Ok(kek)
}

fn read_device_kek(kek_path: &Path) -> Result<KeyBytes, String> {
    let protected = fs::read(kek_path).map_err(|_| "crypto_kek_unavailable")?;
    let plain = dpapi_unprotect(&protected, DPAPI_ENTROPY)?;
    if plain.len() != KEY_LEN {
        return Err("crypto_kek_invalid".into());
    }
    let mut kek = Zeroizing::new([0u8; KEY_LEN]);
    kek.copy_from_slice(&plain);
    Ok(kek)
}

#[cfg(windows)]
mod platform {
    use super::{SealedBlob, KEY_LEN, NONCE_LEN, TAG_LEN};
    use std::{ffi::c_void, os::windows::ffi::OsStrExt, path::Path, ptr};
    use windows_sys::Win32::{
        Foundation::{LocalFree, STATUS_SUCCESS},
        Security::Cryptography::{
            BCryptCloseAlgorithmProvider, BCryptDecrypt, BCryptDestroyKey, BCryptEncrypt,
            BCryptGenRandom, BCryptGenerateSymmetricKey, BCryptGetProperty,
            BCryptOpenAlgorithmProvider, BCryptSetProperty, BCRYPT_AES_ALGORITHM,
            BCRYPT_ALG_HANDLE, BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO,
            BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO_VERSION, BCRYPT_CHAINING_MODE,
            BCRYPT_KEY_HANDLE, BCRYPT_OBJECT_LENGTH, BCRYPT_USE_SYSTEM_PREFERRED_RNG,
            CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB, CryptProtectData, CryptUnprotectData,
        },
        Storage::FileSystem::{
            GetFileAttributesW, SetFileAttributesW, FILE_ATTRIBUTE_NOT_CONTENT_INDEXED,
            INVALID_FILE_ATTRIBUTES,
        },
    };
    use zeroize::{Zeroize, Zeroizing};

    const CHAIN_MODE_GCM_UTF16: &[u16] = &[
        b'C' as u16, b'h' as u16, b'a' as u16, b'i' as u16, b'n' as u16, b'i' as u16,
        b'n' as u16, b'g' as u16, b'M' as u16, b'o' as u16, b'd' as u16, b'e' as u16,
        b'G' as u16, b'C' as u16, b'M' as u16, 0,
    ];

    struct AlgGuard(BCRYPT_ALG_HANDLE);
    impl Drop for AlgGuard {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe { BCryptCloseAlgorithmProvider(self.0, 0); }
            }
        }
    }

    // `handle` 在 `_key_object` 之前声明，确保先销毁 CNG 句柄再清零底层缓冲区。
    struct KeyGuard {
        handle: BCRYPT_KEY_HANDLE,
        _key_object: Zeroizing<Vec<u8>>,
    }
    impl Drop for KeyGuard {
        fn drop(&mut self) {
            if !self.handle.is_null() {
                unsafe { BCryptDestroyKey(self.handle); }
            }
        }
    }

    fn open_aes_gcm_key(key: &[u8; KEY_LEN]) -> Result<(AlgGuard, KeyGuard), String> {
        let mut alg_raw: BCRYPT_ALG_HANDLE = ptr::null_mut();
        let st = unsafe { BCryptOpenAlgorithmProvider(&mut alg_raw, BCRYPT_AES_ALGORITHM, ptr::null(), 0) };
        if st != STATUS_SUCCESS || alg_raw.is_null() {
            return Err("crypto_provider_unavailable".into());
        }
        let alg = AlgGuard(alg_raw);
        let st = unsafe {
            BCryptSetProperty(
                alg.0 as _,
                BCRYPT_CHAINING_MODE,
                CHAIN_MODE_GCM_UTF16.as_ptr() as *const u8,
                (CHAIN_MODE_GCM_UTF16.len() * 2) as u32,
                0,
            )
        };
        if st != STATUS_SUCCESS {
            return Err("crypto_mode_unavailable".into());
        }
        let (mut obj_len, mut written) = (0u32, 0u32);
        let st = unsafe {
            BCryptGetProperty(
                alg.0 as _,
                BCRYPT_OBJECT_LENGTH,
                (&mut obj_len as *mut u32) as *mut u8,
                std::mem::size_of::<u32>() as u32,
                &mut written,
                0,
            )
        };
        if st != STATUS_SUCCESS || obj_len == 0 {
            return Err("crypto_key_init_failed".into());
        }
        let mut key_object = Zeroizing::new(vec![0u8; obj_len as usize]);
        let mut key_raw: BCRYPT_KEY_HANDLE = ptr::null_mut();
        let st = unsafe {
            BCryptGenerateSymmetricKey(
                alg.0, &mut key_raw, key_object.as_mut_ptr(), obj_len, key.as_ptr(), KEY_LEN as u32, 0,
            )
        };
        if st != STATUS_SUCCESS || key_raw.is_null() {
            return Err("crypto_key_init_failed".into());
        }
        Ok((alg, KeyGuard { handle: key_raw, _key_object: key_object }))
    }

    fn make_auth_info(
        nonce: &mut [u8; NONCE_LEN],
        aad: &[u8],
        tag: &mut [u8; TAG_LEN],
    ) -> Result<BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO, String> {
        let aad_len = u32::try_from(aad.len()).map_err(|_| "crypto_input_too_large")?;
        let mut info = BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO::default();
        info.cbSize = std::mem::size_of::<BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO>() as u32;
        info.dwInfoVersion = BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO_VERSION;
        info.pbNonce = nonce.as_mut_ptr();
        info.cbNonce = NONCE_LEN as u32;
        info.pbAuthData = if aad.is_empty() { ptr::null_mut() } else { aad.as_ptr() as *mut u8 };
        info.cbAuthData = aad_len;
        info.pbTag = tag.as_mut_ptr();
        info.cbTag = TAG_LEN as u32;
        Ok(info)
    }

    fn make_blob(bytes: &[u8]) -> Result<CRYPT_INTEGER_BLOB, String> {
        Ok(CRYPT_INTEGER_BLOB {
            cbData: u32::try_from(bytes.len()).map_err(|_| "crypto_input_too_large")?,
            pbData: if bytes.is_empty() { ptr::null_mut() } else { bytes.as_ptr() as *mut u8 },
        })
    }

    pub fn fill_random(buf: &mut [u8]) -> Result<(), String> {
        if buf.is_empty() {
            return Ok(());
        }
        let len = u32::try_from(buf.len()).map_err(|_| "crypto_rng_failed")?;
        let st = unsafe { BCryptGenRandom(ptr::null_mut(), buf.as_mut_ptr(), len, BCRYPT_USE_SYSTEM_PREFERRED_RNG) };
        if st != STATUS_SUCCESS { Err("crypto_rng_failed".into()) } else { Ok(()) }
    }

    pub fn aes_gcm_encrypt(key: &[u8; KEY_LEN], aad: &[u8], plaintext: &[u8]) -> Result<SealedBlob, String> {
        let in_len = u32::try_from(plaintext.len()).map_err(|_| "crypto_input_too_large")?;
        let (_alg, key_guard) = open_aes_gcm_key(key)?;
        let (mut nonce, mut tag) = (super::random_nonce()?, [0u8; TAG_LEN]);
        let auth_info = make_auth_info(&mut nonce, aad, &mut tag)?;
        let mut ciphertext = vec![0u8; plaintext.len()];
        let mut written = 0u32;
        let in_ptr = if plaintext.is_empty() { ptr::null() } else { plaintext.as_ptr() };
        let out_ptr = if ciphertext.is_empty() { ptr::null_mut() } else { ciphertext.as_mut_ptr() };
        let st = unsafe {
            BCryptEncrypt(
                key_guard.handle, in_ptr, in_len, (&auth_info as *const _) as *const c_void,
                ptr::null_mut(), 0, out_ptr, in_len, &mut written, 0,
            )
        };
        if st != STATUS_SUCCESS || written != in_len {
            return Err("crypto_encrypt_failed".into());
        }
        Ok(SealedBlob { nonce, tag, ciphertext })
    }

    pub fn aes_gcm_decrypt(
        key: &[u8; KEY_LEN],
        aad: &[u8],
        nonce: &[u8],
        tag: &[u8],
        ciphertext: &[u8],
    ) -> Result<Zeroizing<Vec<u8>>, String> {
        if nonce.len() != NONCE_LEN || tag.len() != TAG_LEN {
            return Err("crypto_decrypt_failed".into());
        }
        let in_len = u32::try_from(ciphertext.len()).map_err(|_| "crypto_input_too_large")?;
        let (_alg, key_guard) = open_aes_gcm_key(key)?;
        let (mut nonce_buf, mut tag_buf) = ([0u8; NONCE_LEN], [0u8; TAG_LEN]);
        nonce_buf.copy_from_slice(nonce);
        tag_buf.copy_from_slice(tag);
        let auth_info = make_auth_info(&mut nonce_buf, aad, &mut tag_buf)?;
        let mut plaintext = Zeroizing::new(vec![0u8; ciphertext.len()]);
        let mut written = 0u32;
        let in_ptr = if ciphertext.is_empty() { ptr::null() } else { ciphertext.as_ptr() };
        let out_ptr = if plaintext.is_empty() { ptr::null_mut() } else { plaintext.as_mut_ptr() };
        let st = unsafe {
            BCryptDecrypt(
                key_guard.handle, in_ptr, in_len, (&auth_info as *const _) as *const c_void,
                ptr::null_mut(), 0, out_ptr, in_len, &mut written, 0,
            )
        };
        if st != STATUS_SUCCESS || written != in_len {
            return Err("crypto_decrypt_failed".into());
        }
        Ok(plaintext)
    }

    pub fn dpapi_protect(plaintext: &[u8], entropy: &[u8]) -> Result<Vec<u8>, String> {
        let (data_in, ent_blob) = (make_blob(plaintext)?, make_blob(entropy)?);
        let ent_ptr = if entropy.is_empty() { ptr::null() } else { &ent_blob as *const _ };
        let mut data_out = CRYPT_INTEGER_BLOB::default();
        // 仅使用当前登录用户作用域（不设 CRYPTPROTECT_LOCAL_MACHINE）。
        let ok = unsafe {
            CryptProtectData(&data_in, ptr::null(), ent_ptr, ptr::null(), ptr::null(), CRYPTPROTECT_UI_FORBIDDEN, &mut data_out)
        };
        if ok == 0 || data_out.pbData.is_null() {
            return Err("crypto_dpapi_protect_failed".into());
        }
        let out = unsafe { std::slice::from_raw_parts(data_out.pbData, data_out.cbData as usize).to_vec() };
        unsafe { LocalFree(data_out.pbData as _); }
        Ok(out)
    }

    pub fn dpapi_unprotect(ciphertext: &[u8], entropy: &[u8]) -> Result<Zeroizing<Vec<u8>>, String> {
        let (data_in, ent_blob) = (make_blob(ciphertext)?, make_blob(entropy)?);
        let ent_ptr = if entropy.is_empty() { ptr::null() } else { &ent_blob as *const _ };
        let mut data_out = CRYPT_INTEGER_BLOB::default();
        let ok = unsafe {
            CryptUnprotectData(&data_in, ptr::null_mut(), ent_ptr, ptr::null(), ptr::null(), CRYPTPROTECT_UI_FORBIDDEN, &mut data_out)
        };
        if ok == 0 || data_out.pbData.is_null() {
            return Err("crypto_dpapi_unprotect_failed".into());
        }
        let plain = unsafe {
            let slice = std::slice::from_raw_parts_mut(data_out.pbData, data_out.cbData as usize);
            let copied = Zeroizing::new(slice.to_vec());
            slice.zeroize();
            LocalFree(data_out.pbData as _);
            copied
        };
        Ok(plain)
    }

    pub fn mark_not_content_indexed(path: &Path) {
        let mut wide: Vec<u16> = path.as_os_str().encode_wide().collect();
        wide.push(0);
        unsafe {
            let attrs = GetFileAttributesW(wide.as_ptr());
            if attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_NOT_CONTENT_INDEXED) == 0 {
                let _ = SetFileAttributesW(wide.as_ptr(), attrs | FILE_ATTRIBUTE_NOT_CONTENT_INDEXED);
            }
        }
    }
}

#[cfg(not(windows))]
mod platform {
    use super::{SealedBlob, KEY_LEN};
    use std::path::Path;
    use zeroize::Zeroizing;

    pub fn fill_random(_buf: &mut [u8]) -> Result<(), String> { Err("crypto_platform_unsupported".into()) }
    pub fn aes_gcm_encrypt(_k: &[u8; KEY_LEN], _a: &[u8], _p: &[u8]) -> Result<SealedBlob, String> { Err("crypto_platform_unsupported".into()) }
    pub fn aes_gcm_decrypt(_k: &[u8; KEY_LEN], _a: &[u8], _n: &[u8], _t: &[u8], _c: &[u8]) -> Result<Zeroizing<Vec<u8>>, String> { Err("crypto_platform_unsupported".into()) }
    pub fn dpapi_protect(_p: &[u8], _e: &[u8]) -> Result<Vec<u8>, String> { Err("crypto_platform_unsupported".into()) }
    pub fn dpapi_unprotect(_c: &[u8], _e: &[u8]) -> Result<Zeroizing<Vec<u8>>, String> { Err("crypto_platform_unsupported".into()) }
    pub fn mark_not_content_indexed(_path: &Path) {}
}

pub use platform::{
    aes_gcm_decrypt, aes_gcm_encrypt, dpapi_protect, dpapi_unprotect, fill_random,
    mark_not_content_indexed,
};

#[cfg(test)]
mod tests {
    use super::*;

    fn hex(bytes: &[u8]) -> String {
        let mut s = String::with_capacity(bytes.len() * 2);
        for b in bytes {
            let _ = write!(&mut s, "{b:02x}");
        }
        s
    }

    #[test]
    fn hkdf_sha256_matches_rfc5869_vector() {
        let ikm = [0x0bu8; 22];
        let salt = [0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0a, 0x0b, 0x0c];
        let info = [0xf0, 0xf1, 0xf2, 0xf3, 0xf4, 0xf5, 0xf6, 0xf7, 0xf8, 0xf9];
        assert_eq!(
            hex(&*hkdf_sha256_32(&salt, &ikm, &info)),
            "3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf"
        );
        let dek = Zeroizing::new([0x42u8; KEY_LEN]);
        assert_ne!(&*derive_session_key(&dek, "s-a", "p1", "c1"), &*derive_session_key(&dek, "s-a", "p1", "c2"));
        assert_ne!(&*derive_session_key(&dek, "s-a", "p1", "c1"), &*derive_session_key(&dek, "s-b", "p1", "c1"));
    }

    #[test]
    fn aes_gcm_roundtrip_random_nonce_and_tamper_rejection() {
        let key = random_key().expect("生成随机密钥应成功");
        let aad = b"v1|scope|proj|task|sess|turn|1";
        let plain = b"{\"text\":\"CloudHelm \xe5\xaf\xb9\xe8\xaf\x9d\xe6\xb5\x8b\xe8\xaf\x95\"}";

        let s1 = aes_gcm_encrypt(&key, aad, plain).expect("首次加密应成功");
        let s2 = aes_gcm_encrypt(&key, aad, plain).expect("二次加密应成功");
        assert_ne!(s1.nonce, s2.nonce, "每次加密必须生成不同随机 Nonce");
        assert_ne!(s1.ciphertext, s2.ciphertext);
        assert_eq!(&*aes_gcm_decrypt(&key, aad, &s1.nonce, &s1.tag, &s1.ciphertext).unwrap(), plain);

        let empty = aes_gcm_encrypt(&key, aad, b"").expect("空明文加密应成功");
        assert!(aes_gcm_decrypt(&key, aad, &empty.nonce, &empty.tag, &empty.ciphertext).unwrap().is_empty());

        let mut bad_ct = s1.ciphertext.clone();
        bad_ct[0] ^= 0x01;
        assert!(aes_gcm_decrypt(&key, aad, &s1.nonce, &s1.tag, &bad_ct).is_err());

        let mut bad_tag = s1.tag;
        bad_tag[TAG_LEN - 1] ^= 0x80;
        assert!(aes_gcm_decrypt(&key, aad, &s1.nonce, &bad_tag, &s1.ciphertext).is_err());

        let mut bad_nonce = s1.nonce;
        bad_nonce[0] ^= 0x40;
        assert!(aes_gcm_decrypt(&key, aad, &bad_nonce, &s1.tag, &s1.ciphertext).is_err());

        assert!(aes_gcm_decrypt(&key, b"v1|scope|proj|task|sess|turn|2", &s1.nonce, &s1.tag, &s1.ciphertext).is_err());
        assert!(aes_gcm_decrypt(&random_key().unwrap(), aad, &s1.nonce, &s1.tag, &s1.ciphertext).is_err());
    }

    #[test]
    fn compress_seal_and_dpapi_and_dek_wrap_roundtrip() {
        let (kek, dek) = (random_key().unwrap(), random_key().unwrap());
        let scope = compute_scope_id("https://hub.example.test", "user-1");
        assert_eq!((scope.len(), scope_dir_name(&scope).len()), (64, 32));

        let wrapped = wrap_account_dek(&kek, &scope, &dek).unwrap();
        assert_eq!(&*unwrap_account_dek(&kek, &scope, &wrapped).unwrap(), &*dek);
        assert!(unwrap_account_dek(&kek, "other-scope", &wrapped).is_err());

        let payload = b"{\"kind\":\"assistant_text\",\"payload\":{\"text\":\"hello world hello world\"}}";
        let aad = b"v1|scope|proj|task|sess|turn|7";
        let sealed = compress_and_seal(&dek, aad, payload).unwrap();
        assert_eq!(&*open_and_decompress(&dek, aad, &sealed.nonce, &sealed.tag, &sealed.ciphertext, 1024 * 1024).unwrap(), payload);

        let dpapi_blob = dpapi_protect(&*kek, DPAPI_ENTROPY).expect("DPAPI 封装应成功");
        assert_ne!(dpapi_blob.as_slice(), &*kek);
        assert_eq!(dpapi_unprotect(&dpapi_blob, DPAPI_ENTROPY).unwrap().as_slice(), &*kek);
        assert!(dpapi_unprotect(&dpapi_blob, b"wrong-entropy").is_err());

        let tmp_dir = std::env::temp_dir().join(format!(
            "cloudhelm-kek-test-{}-{}",
            std::process::id(),
            TMP_SEQ.fetch_add(1, Ordering::Relaxed)
        ));
        let k_first = load_or_create_device_kek(&tmp_dir).unwrap();
        assert_eq!(&*k_first, &*load_or_create_device_kek(&tmp_dir).unwrap());
        let _ = fs::remove_dir_all(&tmp_dir);
    }
}
