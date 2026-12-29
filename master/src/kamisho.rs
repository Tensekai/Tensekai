//! Name the installed Kami configuration without rewriting an existing
//! administrator file. Exact installed paths only; other explicit paths are
//! never redirected. Existing files, even invalid ones, retain precedence.
use std::{fs,io,path::{Path,PathBuf}};
pub(crate) const CURRENT:&str="/etc/tensekai/kamisho.toml";
pub(crate) const LEGACY:&str="/etc/tensekai/master.toml";
fn select(requested:&Path,current:&Path,legacy:&Path)->PathBuf{
    let other=if requested==current{legacy}else if requested==legacy{current}else{return requested.to_owned()};
    if !matches!(fs::symlink_metadata(requested),Err(e) if e.kind()==io::ErrorKind::NotFound){return requested.to_owned()}
    // Never redirect to an invalid, symlinked or otherwise non-regular
    // alternate. The normal supervisor checks provide the full ownership,
    // path and schema policy after selection.
    if fs::symlink_metadata(other).is_ok_and(|m|m.is_file()&&!m.file_type().is_symlink()){return other.to_owned()}
    requested.to_owned()
}
pub(crate) fn resolve(requested:&Path)->PathBuf{
    select(requested,Path::new(CURRENT),Path::new(LEGACY))
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn legacy_and_current_names_preserve_operator_choice(){
        let base=std::env::temp_dir().join(format!("tensekai-kamisho-{}",std::process::id()));
        fs::create_dir(&base).unwrap();
        let current=base.join("kamisho.toml");let legacy=base.join("master.toml");let custom=base.join("custom.toml");
        assert_eq!(select(&custom,&current,&legacy),custom);
        fs::write(&legacy,b"old configuration").unwrap();
        assert_eq!(select(&current,&current,&legacy),legacy);
        assert_eq!(select(&legacy,&current,&legacy),legacy);
        fs::write(&current,b"new configuration").unwrap();
        assert_eq!(select(&current,&current,&legacy),current);
        assert_eq!(select(&legacy,&current,&legacy),legacy);
        fs::remove_file(&legacy).unwrap();
        assert_eq!(select(&legacy,&current,&legacy),current);
        assert_eq!(fs::read(&current).unwrap(),b"new configuration");
        std::os::unix::fs::symlink(base.join("missing"),&legacy).unwrap();
        assert_eq!(select(&legacy,&current,&legacy),legacy);
        fs::remove_dir_all(&base).unwrap();
    }
}
