//! Filesystem observation only. No routing or runtime admission is performed here.
use std::{
    collections::BTreeMap,
    ffi::CString,
    fs::File,
    io::{self, Read},
    os::{fd::{AsRawFd, FromRawFd}, unix::fs::MetadataExt},
    path::{Component, Path, PathBuf},
};

const MADOSHO_LIMIT: u64 = 64 * 1024;
const EXTRA_LIMIT: usize = 64;
const MADOSHO: &str = "Madosho";
pub(crate) type ExtraStamp = (u64, u64, u32, u64, i64, i64, i64, i64);
pub(crate) type Extras = BTreeMap<PathBuf, Option<ExtraStamp>>;

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Observer {
    #[serde(default)]
    extra_files: Vec<String>,
    #[serde(default)]
    exclude: Vec<String>,
}

// Reject aliases before normalizing: duplicate names must not silently merge.
fn extra_path(s: &str) -> io::Result<PathBuf> {
    let components=s.strip_prefix('/').unwrap_or(s);
    if s.is_empty() || s.len() > 1024 || components.split('/').count() > 32
        || components.split('/').any(|part| matches!(part, "" | "." | ".." | MADOSHO | ".tensekai-generation"))
        || s.bytes().any(|b| b.is_ascii_control() || b == b'\\')
    {
        return Err(invalid("invalid observer extra file"));
    }
    Ok(PathBuf::from(s))
}

#[derive(Default, PartialEq, Eq)]
pub(crate) struct Settings {
    pub isekai: Option<bool>,
    pub kage: Option<bool>,
    pub kage_plus: Option<bool>,
    pub streaming_routes: Vec<String>,
    pub extra: Vec<PathBuf>,
    pub exclude: Vec<PathBuf>,
}

pub(crate) fn parse(source: &str) -> io::Result<Settings> {
    let value = match source.parse::<toml::Table>() {
        Ok(value) => value,
        Err(_) => {
            let declared = source.lines().map(str::trim).any(|line| {
                line.split_once('=').is_some_and(|(k, _)| {
                    matches!(k.trim(), "isekai" | "\"isekai\"" | "'isekai'" | "kage" | "\"kage\"" | "'kage'" | "kage_plus" | "\"kage_plus\"" | "'kage_plus'")
                }) || line.starts_with("[observer") || line.split_once('=').is_some_and(|(k,_)|matches!(k.trim(),"streaming_routes"|"\"streaming_routes\""|"'streaming_routes'"))
            });
            return if declared { Err(invalid("invalid observer Madosho")) }
                else { Ok(Settings::default()) };
        }
    };
    let isekai = value.get("isekai").map(|v| v.as_bool().ok_or_else(|| invalid("isekai must be boolean"))).transpose()?;
    let kage=value.get("kage").map(|v|v.as_bool().ok_or_else(||invalid("kage must be boolean"))).transpose()?;
    let kage_plus=value.get("kage_plus").map(|v|v.as_bool().ok_or_else(||invalid("kage_plus must be boolean"))).transpose()?;
    if (kage.is_some()||kage_plus.is_some())&&isekai!=Some(true){return Err(invalid("Kage requires isekai=true"));}
    if kage==Some(false)&&kage_plus==Some(true){return Err(invalid("kage_plus=true requires Kage"));}
    let mut streaming_routes=value.get("streaming_routes").map(|v|{
        let routes=v.as_array().ok_or_else(||invalid("streaming_routes must be an array"))?;
        if routes.len()>64{return Err(invalid("too many streaming routes"))}
        routes.iter().map(|x|{
            let path=x.as_str().ok_or_else(||invalid("streaming route must be a string"))?;
            if path.len()>1024||!path.starts_with('/')||path.contains("//")||
                (path!="/"&&path.ends_with('/'))||
                path.split('/').any(|part|matches!(part,"."|".."))||
                !path.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'/'|b'_'|b'-'|b'.'|b'~')){
                return Err(invalid("streaming route requires exact canonical path"))
            }
            Ok(path.to_owned())
        }).collect::<io::Result<Vec<_>>>()
    }).transpose()?.unwrap_or_default();
    if !streaming_routes.is_empty()&&isekai!=Some(true){return Err(invalid("streaming routes require isekai=true"));}
    streaming_routes.sort_unstable();
    if streaming_routes.windows(2).any(|p|p[0]==p[1]){return Err(invalid("duplicate streaming route"));}
    let observer = value.get("observer").cloned().map(|v| {
        v.try_into::<Observer>().map_err(|_| invalid("invalid observer section"))
    }).transpose()?;
    let (mut extra,mut exclude)=observer.map_or_else(||(Vec::new(),Vec::new()),|obs|(obs.extra_files,obs.exclude));
    if extra.len() > EXTRA_LIMIT || (isekai != Some(true) && !extra.is_empty()) {
        return Err(invalid("observer.extra_files requires isekai=true and at most 64 files"));
    }
    if exclude.len()>EXTRA_LIMIT || (isekai.is_none()&&!exclude.is_empty()){return Err(invalid("observer.exclude requires an explicit mode and at most 64 paths"))}
    exclude.sort_unstable();
    if exclude.windows(2).any(|p|p[0]==p[1]){return Err(invalid("duplicate observer exclusion"))}
    extra.sort_unstable();
    if extra.windows(2).any(|p| p[0] == p[1]) {
        return Err(invalid("duplicate observer extra file"));
    }
    Ok(Settings {
        isekai,
        kage,
        kage_plus,
        streaming_routes,
        extra: extra.iter().map(|s| extra_path(s)).collect::<io::Result<_>>()?,
        exclude: exclude.iter().map(|s| extra_path(s)).collect::<io::Result<_>>()?,
    })
}

// Preserve the admission contract: the dedicated observer stanza adds no
// authority, and unrelated/unknown declarations remain unqualified.
pub(crate) fn observer_opt_in(source: &str) -> bool {
    source.parse::<toml::Table>().ok().is_some_and(|table| {
        (table.contains_key("observer")||table.contains_key("kage")||table.contains_key("kage_plus")||table.contains_key("streaming_routes"))
            && table.keys().all(|k| matches!(k.as_str(), "isekai" | "observer" | "kage" | "kage_plus" | "streaming_routes"))
            && parse(source).is_ok_and(|settings| settings.isekai == Some(true))
    })
}

fn child(directory: &File, name: &std::ffi::OsStr, dir: bool) -> io::Result<File> {
    use std::os::unix::ffi::OsStrExt;
    let name = CString::new(name.as_bytes())?;
    let flags = libc::O_CLOEXEC | libc::O_NOFOLLOW | libc::O_PATH
        | if dir { libc::O_DIRECTORY } else { 0 };
    let fd = unsafe { libc::openat(directory.as_raw_fd(), name.as_ptr(), flags) };
    if fd < 0 { return Err(io::Error::last_os_error()); }
    Ok(unsafe { File::from_raw_fd(fd) })
}

fn file_stamp(file: &File) -> io::Result<ExtraStamp> {
    let m = file.metadata()?;
    if !m.is_file() || m.nlink() != 1 {
        return Err(invalid("observer needs a regular file without hard links"));
    }
    Ok((m.dev(), m.ino(), m.mode(), m.len(), m.mtime(), m.mtime_nsec(), m.ctime(), m.ctime_nsec()))
}

pub(crate) fn settings(directory: &File) -> io::Result<Settings> {
    let pinned = match child(directory, MADOSHO.as_ref(), false) {
        Ok(file) => file,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Settings::default()),
        Err(e) => return Err(e),
    };
    let before = file_stamp(&pinned)?;
    if before.3 > MADOSHO_LIMIT {
        return Err(invalid("observer Madosho exceeds size limit"));
    }
    // Reopen the exact checked inode, never a replacement pathname.
    let mut content = String::new();
    let f = File::open(format!("/proc/self/fd/{}", pinned.as_raw_fd()))?;
    f.take(MADOSHO_LIMIT + 1).read_to_string(&mut content)?;
    let unchanged = child(directory, MADOSHO.as_ref(), false)
        .and_then(|file| file_stamp(&file)).is_ok_and(|after| before == after);
    if content.len() as u64 > MADOSHO_LIMIT || !unchanged {
        return Err(invalid("observer Madosho changed while reading"));
    }
    parse(&content)
}

// Absolute spellings are reduced to relative paths against the pinned
// authorized directory. All later opens still use openat + O_NOFOLLOW;
// accepting an absolute spelling grants no new filesystem authority.
pub(crate) fn normalize_paths(root:&File,paths:&[PathBuf])->io::Result<Vec<PathBuf>>{
    let mut result=Vec::with_capacity(paths.len());
    let root_path=std::fs::read_link(format!("/proc/self/fd/{}",root.as_raw_fd()))?;
    for path in paths{
        let rel=if path.is_absolute(){path.strip_prefix(&root_path).map_err(|_|invalid("observer path outside authorized root"))?}else{path.as_path()};
        if rel.as_os_str().is_empty()||!rel.components().all(|p|matches!(p,Component::Normal(_))){
            return Err(invalid("invalid relative observer path"))
        }
        result.push(rel.to_owned());
    }
    result.sort_unstable();
    if result.windows(2).any(|p|p[0]==p[1]){return Err(invalid("duplicate normalized observer path"))}
    Ok(result)
}
pub(crate) fn subdir(root: &File, relative: &Path) -> io::Result<File> {
    let mut current = root.try_clone()?;
    for p in relative.components() {
        let Component::Normal(name) = p else { return Err(invalid("invalid observer directory")); };
        current = child(&current, name, true)?;
    }
    Ok(current)
}

fn extra_stamp(scope: &File, app: &Path, path: &Path, check_boundaries: bool) -> io::Result<ExtraStamp> {
    if path.is_absolute()||!path.components().all(|p|matches!(p,Component::Normal(_)))||app.as_os_str().is_empty() || path.starts_with(app) {
        return Err(invalid("extra file must be outside the application in an authorized observer root"));
    }
    let mut parent = scope.try_clone()?;
    let mut scanned = PathBuf::new();
    let mut parts = path.components().peekable();
    while let Some(Component::Normal(name)) = parts.next() {
        scanned.push(name);
        if parts.peek().is_none() {
            return file_stamp(&child(&parent, name, false)?);
        }
        parent = child(&parent, name, true).map_err(|e| {
            if matches!(e.raw_os_error(), Some(libc::ENOTDIR) | Some(libc::ELOOP)) {
                invalid("extra file parent is not a regular directory")
            } else {
                e
            }
        })?;
        if check_boundaries && !app.starts_with(&scanned) && settings(&parent)?.isekai.is_some() {
            return Err(invalid("extra file crosses another application boundary"));
        }
    }
    Err(invalid("missing observer extra file path"))
}

pub(crate) fn extras<'a>(
    scope: &File,
    app: &Path,
    paths: impl IntoIterator<Item = &'a PathBuf>,
    check_boundaries: bool,
) -> io::Result<Extras> {
    paths.into_iter().map(|path| {
        let stamp = match extra_stamp(scope, app, path, check_boundaries) {
            Ok(stamp) => Some(stamp),
            Err(e) if e.kind() == io::ErrorKind::NotFound => None,
            Err(e) => return Err(e),
        };
        Ok((path.clone(), stamp))
    }).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn streaming_routes_are_exact_and_explicit(){
        assert!(parse("isekai=true").unwrap().streaming_routes.is_empty());
        assert_eq!(parse("isekai=true\nstreaming_routes=['/events','/downloads/report']").unwrap().streaming_routes,vec!["/downloads/report","/events"]);
        for invalid in ["/a/*","/a?b=1","//a","/a/../b","/a/%2f","/a/","abc"]{
            assert!(parse(&format!("isekai=true\nstreaming_routes=['{invalid}']")).is_err(),"{invalid}");
        }
        assert!(parse("isekai=false\nstreaming_routes=['/a']").is_err());
        assert!(parse("isekai=true\nstreaming_routes=['/a','/a']").is_err());
    }
    #[test]
    fn watch_list_validates_paths_and_does_not_change_admission_authority() {
        assert!(observer_opt_in("isekai=true\n[observer]\nextra_files=[\"www/api/index.php\"]"));
        assert!(observer_opt_in("isekai=true\nkage=false"));
        assert_eq!(parse("isekai=true\nkage=false").unwrap().kage,Some(false));
        assert!(parse("isekai=false\nkage=true").is_err());
        assert!(observer_opt_in("isekai=true\nkage_plus=false"));
        assert_eq!(parse("isekai=true\nkage_plus=false").unwrap().kage_plus,Some(false));
        assert!(parse("isekai=false\nkage_plus=true").is_err());
        assert!(parse("isekai=true\nkage=false\nkage_plus=true").is_err());
        assert!(!observer_opt_in("isekai=true\nkage_plus='true'"));
        assert!(!observer_opt_in("isekai=true\n[observer]\nextra_files=[\"../outside.php\"]"));
        assert!(!observer_opt_in("isekai=true\nunknown=true\n[observer]"));
        assert!(!observer_opt_in("isekai=false\n[observer]"));
        assert!(parse("rewrite = \"/local\"").unwrap().isekai.is_none());
        assert!(parse("isekai=false").unwrap().isekai==Some(false));
        assert!(extra_path("www//index.php").is_err());
        assert_eq!(extra_path("/www/index.php").unwrap(),PathBuf::from("/www/index.php"));
        assert!(extra_path("/www/../other/index.php").is_err());
        assert!(parse("isekai=true\n[observer]\nexclude=['storage/uploads','debug.txt']").is_ok());
        assert!(parse("isekai=false\n[observer]\nexclude=['debug.txt']").is_ok());
        assert!(parse("isekai=true\n[observer]\nexclude=['Madosho']").is_err());
        assert!(extra_path("www/api/Madosho").is_err());
        assert!(parse("isekai=true\n[observer]\nextra_files=[\"www/a\",\"www/a\"]").is_err());
    }
}
