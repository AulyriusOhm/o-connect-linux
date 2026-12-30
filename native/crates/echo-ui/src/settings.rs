use serde::{Deserialize, Serialize};
use std::{
    env, fs, io,
    os::unix::fs::DirBuilderExt,
    path::{Path, PathBuf},
};

#[derive(Default, Serialize, Deserialize, Clone, PartialEq, Debug)]
#[serde(default)]
pub struct Settings {
    pub theme: String,
    pub icon: String,
    pub disconnect_on_close: bool,
}

pub fn path() -> io::Result<PathBuf> {
    let root = env::var_os("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .or_else(|| env::var_os("HOME").map(|h| PathBuf::from(h).join(".config")))
        .ok_or_else(|| io::Error::other("Dossier de configuration introuvable"))?;
    Ok(root.join("oconnect/native.json"))
}
impl Settings {
    pub fn load(file: &Path) -> io::Result<Self> {
        match fs::symlink_metadata(file) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(Self::default()),
            Ok(m) if m.is_file() && m.len() <= 4096 => {
                Ok(serde_json::from_slice(&fs::read(file)?)?)
            }
            Ok(_) => Err(io::Error::other("Fichier de préférences invalide")),
            Err(e) => Err(e),
        }
    }
    pub fn save(&self, file: &Path) -> io::Result<()> {
        let dir = file
            .parent()
            .ok_or_else(|| io::Error::other("Chemin invalide"))?;
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(dir)?;
        let temp = tempfile::NamedTempFile::new_in(dir)?;
        serde_json::to_writer(&temp, self)?;
        temp.persist(file)?;
        Ok(())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{PermissionsExt, symlink};
    #[test]
    fn private_preferences() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let file = dir.path().join("oconnect/native.json");
        let mut prefs = Settings::load(&file)?;
        assert!(!prefs.disconnect_on_close);
        prefs.disconnect_on_close = true;
        prefs.theme = "Marée".into();
        prefs.save(&file)?;
        assert_eq!(Settings::load(&file)?, prefs);
        assert_eq!(fs::metadata(&file)?.permissions().mode() & 0o077, 0);
        let link = dir.path().join("link");
        symlink(file, &link)?;
        assert!(Settings::load(&link).is_err());
        Ok(())
    }
}
