use super::{Phone, quote};
use sha2::{Digest, Sha256};
use std::{collections::HashSet, io};

#[derive(Default)]
pub struct Alerts {
    seen: Option<HashSet<[u8; 32]>>,
}
fn package(key: &str) -> Option<&str> {
    if key.len() > 1024 || key.contains('\'') || key.chars().any(char::is_control) {
        return None;
    }
    let mut parts = key.split('|');
    if parts.next()? != "0" {
        return None;
    }
    let app = parts.next()?;
    if matches!(app, "" | "android" | "com.android.systemui")
        || !app
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.".contains(&b))
    {
        return None;
    }
    parts.next()?.parse::<i32>().ok()?;
    parts.next()?;
    parts.next()?.parse::<u32>().ok()?;
    Some(app)
}
fn visible(app: &str, record: &str) -> bool {
    let header = record.lines().next().unwrap_or_default();
    let field = |key: &str| header.split_whitespace().find_map(|s| s.strip_prefix(key));
    let flags = field("flags=").and_then(|v| match v.strip_prefix("0x") {
        Some(hex) => u32::from_str_radix(hex, 16).ok(),
        None => v.parse().ok(),
    });
    header.starts_with("NotificationRecord(")
        && field("pkg=") == Some(app)
        && matches!(field("importance="), Some("3" | "4" | "5"))
        && flags.is_some_and(|f| f & 0x242 == 0)
        && !header.contains("vis=SECRET")
        && !record
            .lines()
            .any(|l| l.trim_start().starts_with("mIntercept=true"))
}
impl Alerts {
    pub fn poll(&mut self, phone: &Phone) -> io::Result<Vec<String>> {
        phone.check()?;
        let list = phone.run(&["shell", "-T", "cmd notification list"], 5)?;
        if list.lines().any(|line| {
            ["Error", "Exception", "Permission Denial", "Unknown command"]
                .iter()
                .any(|s| line.starts_with(s))
        }) {
            return Err(io::Error::other("Lecture des alertes refusée par Android."));
        }
        let mut seen = HashSet::new();
        let mut fresh = vec![];
        for key in list.lines() {
            if let Some(app) = package(key) {
                let id: [u8; 32] = Sha256::digest(key).into();
                if seen.insert(id) && self.seen.as_ref().is_some_and(|last| !last.contains(&id)) {
                    fresh.push((app, key));
                }
            }
        }
        self.seen = Some(seen);
        let mut apps = vec![];
        for (app, key) in fresh.into_iter().rev().take(5) {
            let record = phone.run(
                &[
                    "shell",
                    "-T",
                    &format!("cmd notification get {}", quote(key)),
                ],
                5,
            )?;
            if visible(app, &record) {
                apps.push(app.to_owned());
            }
        }
        Ok(apps)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn filter_alerts() {
        assert_eq!(package("0|com.example|2|null|42"), Some("com.example"));
        assert_eq!(package("0|com.example|2|'|42"), None);
        assert_eq!(package("10|com.example|2|null|42"), None);
        let row = "NotificationRecord(0 pkg=com.example flags=0x0 importance=4 vis=PRIVATE )";
        assert!(visible("com.example", row));
        for change in [
            row.replace("PRIVATE", "SECRET"),
            row.replace("0x0", "0x40"),
            format!("{row}\nmIntercept=true"),
            row.replace("=4", "=1"),
        ] {
            assert!(!visible("com.example", &change));
        }
    }
}
