use std::path::Path;
use std::process::{Command, Stdio};

pub fn store_secret(service: &str, account: &str, secret: &str) -> Result<(), String> {
    let mut child = Command::new("secret-tool")
        .args(["store", "--label", service, "service", service, "account", account])
        .stdin(Stdio::piped())
        .spawn()
        .map_err(|_| "secret-tool not found. Install libsecret-tools (e.g. sudo apt install libsecret-tools).".to_string())?;
    if let Some(mut stdin) = child.stdin.take() {
        use std::io::Write;
        let _ = stdin.write_all(secret.as_bytes());
    }
    let status = child.wait().map_err(|e| format!("secret-tool failed: {e}"))?;
    if status.success() { Ok(()) } else { Err("secret-tool store failed".into()) }
}

pub fn lookup_secret(service: &str, account: &str) -> Result<String, String> {
    let out = Command::new("secret-tool")
        .args(["lookup", "service", service, "account", account])
        .output()
        .map_err(|_| "secret-tool not found. Install libsecret-tools.".to_string())?;
    if out.status.success() {
        Ok(String::from_utf8_lossy(&out.stdout).trim().to_string())
    } else {
        Err("Secret not found in keyring".into())
    }
}

pub fn export_encrypted_backup(json_bytes: &[u8], passphrase: &str, out_path: &Path) -> Result<(), String> {
    let mut child = Command::new("openssl")
        .args(["enc", "-aes-256-cbc", "-pbkdf2", "-salt", "-out"])
        .arg(out_path)
        .args(["-pass", "env:AGYFILES_BACKUP_PASS"])
        .env("AGYFILES_BACKUP_PASS", passphrase)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("openssl not available: {e}"))?;
    if let Some(mut stdin) = child.stdin.take() {
        use std::io::Write;
        stdin
            .write_all(json_bytes)
            .map_err(|e| format!("Write to openssl stdin failed: {e}"))?;
    }
    let out = child
        .wait_with_output()
        .map_err(|e| format!("openssl wait failed: {e}"))?;
    if out.status.success() { Ok(()) } else { Err("openssl encryption failed".into()) }
}

pub fn import_encrypted_backup(in_path: &Path, passphrase: &str) -> Result<Vec<u8>, String> {
    let out = Command::new("openssl")
        .args(["enc", "-d", "-aes-256-cbc", "-pbkdf2", "-in"])
        .arg(in_path)
        .args(["-pass", "env:AGYFILES_BACKUP_PASS"])
        .env("AGYFILES_BACKUP_PASS", passphrase)
        .output()
        .map_err(|e| format!("openssl not available: {e}"))?;
    if out.status.success() {
        Ok(out.stdout)
    } else {
        Err("Decryption failed (wrong passphrase or corrupt backup)".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_encrypted_backup_roundtrip() {
        let tmp = std::env::temp_dir().join("agyfiles_backup_test.enc");
        let payload = br#"{"hosts":["hpc.example.edu"]}"#;
        export_encrypted_backup(payload, "test-pass-123", &tmp).unwrap();
        assert!(!tmp.with_extension("tmp_plain.json").exists());
        let dec = import_encrypted_backup(&tmp, "test-pass-123").unwrap();
        assert_eq!(dec, payload);
        let _ = std::fs::remove_file(&tmp);
    }
}
