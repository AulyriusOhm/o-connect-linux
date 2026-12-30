use crate::theme::ICONS;
use std::{
    io::Write,
    path::{Path, PathBuf},
    process::Command,
    thread,
};
use url::Url;

fn folder() -> Option<PathBuf> {
    Some(PathBuf::from(std::env::var_os("HOME")?).join("Downloads/OPlusConnect"))
}

fn item_uri(dir: &Path, name: &str) -> Option<String> {
    if Path::new(name).file_name()?.to_str()? != name {
        return None;
    }
    let file = dir.join(name);
    if !file.symlink_metadata().ok()?.is_file() {
        return None;
    }
    Some(Url::from_file_path(file).ok()?.into())
}

fn reveal(files: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let dir = folder().ok_or("Dossier personnel absent")?;
    std::fs::create_dir_all(&dir)?;
    let items = files
        .iter()
        .filter_map(|name| item_uri(&dir, name))
        .collect::<Vec<_>>();
    if !items.is_empty()
        && let Ok(bus) = zbus::blocking::Connection::session()
        && bus
            .call_method(
                Some("org.freedesktop.FileManager1"),
                "/org/freedesktop/FileManager1",
                Some("org.freedesktop.FileManager1"),
                "ShowItems",
                &(items, ""),
            )
            .is_ok()
    {
        return Ok(());
    }
    if !Command::new("xdg-open").arg(dir).status()?.success() {
        return Err("Ouverture du dossier impossible".into());
    }
    Ok(())
}

pub fn open(files: Vec<String>) {
    thread::spawn(move || {
        if let Err(e) = reveal(&files) {
            eprintln!("Écho · {e}");
        }
    });
}

pub fn notify(files: Vec<String>, icon: usize) {
    if files.is_empty() {
        return;
    }
    thread::spawn(move || {
        let title = if files.len() == 1 {
            "Fichier reçu".to_owned()
        } else {
            format!("{} fichiers reçus", files.len())
        };
        let body = if files.len() == 1 {
            files[0]
                .replace('&', "&amp;")
                .replace('<', "&lt;")
                .replace('>', "&gt;")
        } else {
            "Afficher dans le dossier".into()
        };
        let mut note = notify_rust::Notification::new();
        note.appname("Écho")
            .summary(&title)
            .body(&body)
            .action("default", "Afficher dans le dossier")
            .action("show", "Afficher dans le dossier");
        let icon_file = tempfile::Builder::new().suffix(".png").tempfile();
        if let Ok(mut file) = icon_file.as_ref()
            && file.write_all(ICONS[icon].1).is_ok()
            && let Some(path) = file.path().to_str()
        {
            note.icon(path);
        }
        match note.show() {
            Ok(handle) => handle.wait_for_action(|action| {
                if matches!(action, "default" | "show") {
                    open(files);
                }
            }),
            Err(e) => eprintln!("Écho · notification impossible : {e}"),
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reveals_only_local_files_and_escapes_urls() {
        let dir = tempfile::tempdir().unwrap();
        let name = "Été #1.jpg";
        std::fs::write(dir.path().join(name), b"test").unwrap();
        assert!(
            item_uri(dir.path(), name)
                .unwrap()
                .ends_with("%C3%89t%C3%A9%20%231.jpg")
        );
        for bad in ["/etc/passwd", "../secret", "missing"] {
            assert_eq!(item_uri(dir.path(), bad), None);
        }
    }
}
