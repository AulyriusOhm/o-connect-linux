mod alerts;
pub use alerts::Alerts;
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    path::Path,
    process::{Command, Stdio},
};
use uuid::Uuid;

const DIR: &str = "/sdcard/Download/OConnect";
const GUARD: &str = "set -e; test ! -L /sdcard/Download; test ! -L /sdcard/Download/OConnect;";
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Phone {
    serial: String,
    transport: u64,
    pub model: String,
}
#[derive(Debug, PartialEq)]
pub struct Entry {
    pub name: String,
    pub size: u64,
}
fn select(text: &str) -> io::Result<Phone> {
    let mut usb = text
        .lines()
        .map(|l| l.split_ascii_whitespace().collect::<Vec<_>>())
        .filter(|f| {
            f.iter()
                .skip(2)
                .any(|s| s.starts_with("usb:") && s.len() > 4)
        });
    let fields = usb
        .next()
        .ok_or_else(|| io::Error::other("Aucun téléphone USB détecté."))?;
    if usb.next().is_some() {
        return Err(io::Error::other("Gardez un seul téléphone USB branché."));
    }
    match fields[1] {
        "device" => {}
        "unauthorized" => {
            return Err(io::Error::other(
                "Déverrouillez le téléphone et autorisez le débogage USB.",
            ));
        }
        "no" => {
            return Err(io::Error::other(
                "Vérifiez les règles udev et les droits USB.",
            ));
        }
        _ => {
            return Err(io::Error::other(
                "Téléphone hors ligne. Rebranchez le câble.",
            ));
        }
    }
    let field = |key: &str| fields[2..].iter().find_map(|s| s.strip_prefix(key));
    let transport = field("transport_id:")
        .and_then(|v| v.parse().ok())
        .filter(|v| *v > 0)
        .ok_or_else(|| io::Error::other("Transport ADB absent. Mettez ADB à jour."))?;
    let serial = fields[0];
    if !serial
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
        || text
            .lines()
            .filter(|l| l.split_ascii_whitespace().next() == Some(serial))
            .count()
            != 1
    {
        return Err(io::Error::other("Identifiant du téléphone ambigu."));
    }
    Ok(Phone {
        serial: serial.into(),
        transport,
        model: field("model:")
            .unwrap_or("Téléphone Android")
            .replace('_', " "),
    })
}
fn adb(args: &[&str], seconds: u32) -> io::Result<String> {
    let mut p = Command::new("timeout")
        .args(["-k", "2", &seconds.to_string(), "adb"])
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()?;
    let mut bytes = Vec::new();
    let read = p
        .stdout
        .take()
        .unwrap()
        .take(1048577)
        .read_to_end(&mut bytes);
    if read.is_err() || bytes.len() > 1048576 {
        let _ = p.kill();
        let _ = p.wait();
        read?;
        return Err(io::Error::other("Réponse ADB trop longue."));
    }
    match p.wait()?.code() {
        Some(0) => String::from_utf8(bytes).map_err(io::Error::other),
        Some(127) => Err(io::Error::other(
            "ADB introuvable. Installez les outils Android.",
        )),
        Some(124 | 137) => Err(io::Error::other("Délai USB dépassé.")),
        _ => Err(io::Error::other(
            "Échec ADB. Vérifiez le câble, les autorisations et le fichier de destination.",
        )),
    }
}
pub fn detect() -> io::Result<Phone> {
    select(&adb(&["devices", "-l"], 8)?)
}
fn valid(name: &str) -> bool {
    !matches!(name, "" | "." | "..") && !name.contains('/') && !name.chars().any(char::is_control)
}
fn quote(s: &str) -> String {
    format!("'{}'", s.replace('\'', "'\\''"))
}
fn parse_list(text: &str) -> io::Result<Vec<Entry>> {
    let mut files = vec![];
    let mut parts = text.split_terminator('\0');
    while let Some(name) = parts.next() {
        let size = parts
            .next()
            .and_then(|n| n.parse().ok())
            .ok_or_else(|| io::Error::other("Liste de fichiers invalide."))?;
        if valid(name) {
            files.push(Entry {
                name: name.into(),
                size,
            });
        }
    }
    Ok(files)
}
impl Phone {
    fn check(&self) -> io::Result<()> {
        if detect()? != *self {
            return Err(io::Error::other(
                "Le téléphone a changé. Relancez la détection.",
            ));
        }
        Ok(())
    }
    fn run(&self, args: &[&str], timeout: u32) -> io::Result<String> {
        let id = self.transport.to_string();
        let mut cmd = vec!["-t", &id];
        cmd.extend_from_slice(args);
        adb(&cmd, timeout)
    }
    fn shell(&self, script: &str, timeout: u32) -> io::Result<String> {
        self.run(&["shell", "-T", &format!("{GUARD} {script}")], timeout)
    }
    pub fn files(&self) -> io::Result<Vec<Entry>> {
        self.check()?;
        let list=self.shell(&format!(r#"test -d {DIR} || exit 0; cd {DIR}; for f in ./* ./.[!.]* ./..?*; do if test -f "$f" && test ! -L "$f"; then size=$(stat -c %s "$f"); printf '%s\0%s\0' "${{f#./}}" "$size"; fi; done"#),15)?;
        parse_list(&list)
    }
    fn verify(&self, remote: &str, local: &Path) -> io::Result<()> {
        let mut input = File::options()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW)
            .open(local)?;
        let mut hash = Sha256::new();
        let mut buffer = [0; 65536];
        loop {
            let n = input.read(&mut buffer)?;
            if n == 0 {
                break;
            }
            hash.update(&buffer[..n]);
        }
        let digest = hash
            .finalize()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>();
        let output = self.shell(
            &format!("test ! -L {remote}; test -f {remote}; sha256sum < {remote}"),
            600,
        )?;
        if output.split_whitespace().next() != Some(&digest) {
            return Err(io::Error::other("La vérification SHA-256 a échoué."));
        }
        Ok(())
    }
    pub fn send(&self, path: &Path) -> io::Result<()> {
        let name = path
            .file_name()
            .and_then(|n| n.to_str())
            .filter(|n| valid(n))
            .ok_or_else(|| io::Error::other("Nom invalide."))?;
        if !path.is_absolute()
            || path.canonicalize()? != path
            || !fs::symlink_metadata(path)?.is_file()
        {
            return Err(io::Error::other(
                "Choisissez un fichier ordinaire sans lien symbolique.",
            ));
        }
        let mut source = File::options()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(path)?;
        if !source.metadata()?.is_file() {
            return Err(io::Error::other("Fichier invalide."));
        }
        let temp = tempfile::tempdir()?;
        let local = temp.path().join("data");
        let mut out = OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open(&local)?;
        io::copy(&mut source, &mut out)?;
        out.flush()?;
        drop(out);
        self.check()?;
        let remote = quote(&format!("{DIR}/{name}"));
        let stage = format!("{DIR}/.tmp-{}", Uuid::new_v4());
        let absent = format!("test ! -e {remote}; test ! -L {remote};");
        self.shell(&format!("mkdir -p {DIR}; {absent} mkdir {stage}"), 15)?;
        let result: io::Result<()> = (|| {
            let data = format!("{stage}/data");
            self.run(
                &[
                    "push",
                    local
                        .to_str()
                        .ok_or_else(|| io::Error::other("Chemin temporaire invalide"))?,
                    &data,
                ],
                600,
            )?;
            self.verify(&data, &local)?;
            self.shell(&format!("test ! -L {stage}; {absent} mv -n {data} {remote}; test ! -e {data}; test -f {remote}; test ! -L {remote}"),15)?;
            Ok(())
        })();
        let cleanup = self.shell(
            &format!("test ! -L {stage}; rm -f {stage}/data; rmdir {stage}"),
            15,
        );
        result?;
        cleanup?;
        Ok(())
    }
    pub fn receive(&self, name: &str, path: &Path) -> io::Result<()> {
        if !valid(name) || !path.is_absolute() {
            return Err(io::Error::other("Nom invalide."));
        }
        let parent = path
            .parent()
            .ok_or_else(|| io::Error::other("Destination invalide."))?;
        if parent.canonicalize()? != parent || path.try_exists()? {
            return Err(io::Error::other(
                "Choisissez un nouveau fichier dans un dossier sans lien symbolique.",
            ));
        }
        self.check()?;
        let remote = format!("{DIR}/{name}");
        let quoted = quote(&remote);
        self.shell(&format!("test ! -L {quoted}; test -f {quoted}"), 15)?;
        let dir = tempfile::tempdir_in(parent)?;
        fs::set_permissions(dir.path(), fs::Permissions::from_mode(0o700))?;
        let local = dir.path().join("data");
        self.run(
            &[
                "pull",
                &remote,
                local
                    .to_str()
                    .ok_or_else(|| io::Error::other("Chemin non UTF-8"))?,
            ],
            600,
        )?;
        if !fs::symlink_metadata(&local)?.is_file() {
            return Err(io::Error::other("Fichier reçu invalide."));
        }
        self.verify(&quoted, &local)?;
        fs::set_permissions(&local, fs::Permissions::from_mode(0o600))?;
        fs::hard_link(local, path)
    }
    pub fn mirror(&self) -> io::Result<std::process::Child> {
        self.check()?;
        Command::new("scrcpy")
            .args([
                "--serial",
                &self.serial,
                "--no-clipboard-autosync",
                "--no-audio",
                "--window-title=Écho · Miroir USB",
            ])
            .stdin(Stdio::null())
            .spawn()
            .map_err(|e| io::Error::other(format!("Impossible de lancer scrcpy : {e}")))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    const DEVICE: &str = "abc device usb:1-1 model:Find_X transport_id:5";
    #[test]
    fn usb_only() {
        let p = select(&format!("192.168.1.1:5555 device transport_id:1\n{DEVICE}")).unwrap();
        assert_eq!(p.model, "Find X");
        assert_eq!(p.transport, 5);
        assert!(select("wifi device transport_id:1").is_err());
        assert!(select(&format!("{DEVICE}\n{DEVICE}")).is_err());
        assert!(select("a unauthorized usb:3 transport_id:3").is_err());
        assert_ne!(p, select(&DEVICE.replace(":5", ":6")).unwrap());
    }
    #[test]
    fn safe_names() {
        assert_eq!(quote("l'été"), "'l'\\''été'");
        assert!(parse_list("../x\0x\0").is_err());
        assert_eq!(
            parse_list("../x\0\u{31}\0test.pdf\0\u{32}\0").unwrap(),
            vec![Entry {
                name: "test.pdf".into(),
                size: 2
            }]
        );
    }
}
