//! Shared path policy for standalone routing and Madosho.rules.
use std::{borrow::Cow,ffi::CString,fs::File,io::{self,Read},os::fd::{AsRawFd,FromRawFd},path::Path};
pub const MAX_STATIC:usize=16*1024*1024;
const MAX_PATH:usize=8192;

fn hex(b:u8)->Option<u8>{
    match b{b'0'..=b'9'=>Some(b-b'0'),b'a'..=b'f'=>Some(b-b'a'+10),b'A'..=b'F'=>Some(b-b'A'+10),_=>None}
}
// Security-only fingerprints of the four historical private configuration
// filenames, ASCII-case-insensitive. They cannot be served, and are never
// parsed or recognized as current configuration. Length+first-byte
// prefilter keeps unrelated hot-path segments out of the hash computation.
// A collision can only deny an additional path, never authorize a private one.
fn retired_private_filename(segment:&str)->bool{
    let target=match (segment.len(),segment.as_bytes().first().map(|b|b.to_ascii_lowercase())){
        (9,Some(b's'))=>0xf406845d6c86c047u64,
        (12,Some(b'p'))=>0x84dc200ebf034e75,
        (20,Some(b's'))=>0x9f8e2fd664c76260,
        (23,Some(b'p'))=>0x3436a211fa7c0df6,
        _=>return false,
    };
    segment.bytes().fold(0xcbf29ce484222325u64,|hash,b|
        (hash^u64::from(b.to_ascii_lowercase())).wrapping_mul(0x100000001b3))==target
}
// Decode once. Preserve original encoded URI separately for PHP.
// Reject ambiguous separators, double encoding and protected segments.
pub fn normalize(raw:&str)->Option<Cow<'_,str>>{
    if raw.len()>MAX_PATH || !raw.starts_with('/') {return None}
    let decoded=if raw.contains('%'){
        let bytes=raw.as_bytes();let mut out=Vec::with_capacity(bytes.len());let mut i=0;
        while i<bytes.len(){
            let b=bytes[i];
            if b==b'%'{
                let value=(hex(*bytes.get(i+1)?)?<<4)|hex(*bytes.get(i+2)?)?;
                if matches!(value,b'/'|b'\\'|b'%'|b'?'|b'#') {return None}
                out.push(value);i+=3;
            }else{out.push(b);i+=1;}
        }
        Cow::Owned(String::from_utf8(out).ok()?)
    }else{Cow::Borrowed(raw)};
    if decoded.contains("//") || decoded.bytes().any(|b|b<32||b==127||matches!(b,b'\\'|b'%'|b'?'|b'#')) {return None}
    for segment in decoded.split('/'){
        if segment.starts_with('.') || segment.eq_ignore_ascii_case("vendor") ||
            segment.eq_ignore_ascii_case("Madosho.rules") ||
            segment.eq_ignore_ascii_case("Madosho.rules.errors.log") ||
            retired_private_filename(segment) ||
            segment.eq_ignore_ascii_case("Madosho") ||
            segment.eq_ignore_ascii_case("composer.json") ||
            segment.eq_ignore_ascii_case("composer.lock") {return None}
    }
    // PHP-like names may only be a final, exact lowercase .php extension.
    // The dispatcher independently requires an approved entrypoint.
    let mut segments=decoded.split('/').peekable();
    while let Some(segment)=segments.next(){
        let lower=segment.to_ascii_lowercase();
        if lower.contains(".php") && !(segments.peek().is_none() && segment.ends_with(".php") &&
            lower.matches(".php").count()==1){return None}
        if [".phtml",".phar",".phps",".rs",".toml",".ini",".sql",".bak"].iter().any(|ext|
            lower.ends_with(ext)||lower.contains(&format!("{ext}."))) {return None}
    }
    Some(decoded)
}

// Explicitly configured nested index.php files define independent URL mounts.
// Longest segment-boundary prefix wins. Compile once; the HTTP path does not
// allocate, probe the filesystem or mistake /api2 for a child of /api.
pub struct MountTable<T>{entries:Vec<(String,T)>}
impl<T> MountTable<T>{
    pub fn from_entrypoints(entries:impl IntoIterator<Item=(String,T)>)->Self{
        let mut entries:Vec<_>=entries.into_iter().filter_map(|(name,value)|{
            let prefix=name.strip_suffix("/index.php")?;
            if prefix.is_empty(){return None}
            Some((prefix.to_owned(),value))
        }).collect();
        entries.sort_unstable_by(|a,b|b.0.len().cmp(&a.0.len()));
        Self{entries}
    }
    pub fn resolve(&self,path:&str)->Option<&T>{
        self.entries.iter().find(|(prefix,_)|path==prefix.as_str()||
            path.strip_prefix(prefix.as_str()).is_some_and(|tail|tail.starts_with('/')))
            .map(|(_,value)|value)
    }
}

pub fn mime(p:&Path)->Option<&'static str>{
    match p.extension()?.to_str()?.to_ascii_lowercase().as_str(){
        "html"|"htm"=>Some("text/html; charset=utf-8"),"css"=>Some("text/css"),"js"|"mjs"=>Some("text/javascript"),
        "json"=>Some("application/json"),"txt"=>Some("text/plain; charset=utf-8"),"wasm"=>Some("application/wasm"),
        "svg"=>Some("image/svg+xml"),"avif"=>Some("image/avif"),"pdf"=>Some("application/pdf"),
        "mp4"=>Some("video/mp4"),"webm"=>Some("video/webm"),"mp3"=>Some("audio/mpeg"),"ogg"=>Some("audio/ogg"),
        "png"=>Some("image/png"),
        "jpg"|"jpeg"=>Some("image/jpeg"),"gif"=>Some("image/gif"),"webp"=>Some("image/webp"),
        "ico"=>Some("image/x-icon"),"woff"=>Some("font/woff"),"woff2"=>Some("font/woff2"),
        "ttf"=>Some("font/ttf"),"otf"=>Some("font/otf"),"bmp"=>Some("image/bmp"),"tif"|"tiff"=>Some("image/tiff"),
        "wav"=>Some("audio/wav"),"flac"=>Some("audio/flac"),"m4a"=>Some("audio/mp4"),"oga"=>Some("audio/ogg"),
        "ogv"=>Some("video/ogg"),"webmanifest"=>Some("application/manifest+json"),
        _=>None
    }
}
#[repr(C)]
struct OpenHow{flags:u64,mode:u64,resolve:u64}
// Linux openat2 atomically enforces the pinned public root boundary.
// No symlink following (including in-root symlinks); fail closed on ENOSYS.
pub fn open_regular(root:&File,path:&str)->io::Result<File>{
    let relative=path.strip_prefix('/').ok_or_else(||io::Error::from(io::ErrorKind::InvalidInput))?;
    let name=CString::new(relative).map_err(|_|io::Error::from(io::ErrorKind::InvalidInput))?;
    const RESOLVE_NO_MAGICLINKS:u64=0x02;
    const RESOLVE_NO_SYMLINKS:u64=0x04;
    const RESOLVE_BENEATH:u64=0x08;
    let how=OpenHow{
        flags:(libc::O_RDONLY|libc::O_CLOEXEC|libc::O_NONBLOCK) as u64,mode:0,
        resolve:RESOLVE_BENEATH|RESOLVE_NO_SYMLINKS|RESOLVE_NO_MAGICLINKS,
    };
    let fd=unsafe{libc::syscall(libc::SYS_openat2,root.as_raw_fd(),name.as_ptr(),&how,std::mem::size_of::<OpenHow>())};
    if fd<0{return Err(io::Error::last_os_error())}
    let file=unsafe{File::from_raw_fd(fd as i32)};
    let meta=file.metadata()?;
    if !meta.is_file(){return Err(io::Error::from(io::ErrorKind::InvalidData))}
    Ok(file)
}
// Open a directory from the pinned public root without following symlinks.
pub fn open_directory(root:&File,path:&str)->io::Result<File>{
    if path=="/"{return root.try_clone()}
    let relative=path.strip_prefix('/').ok_or_else(||io::Error::from(io::ErrorKind::InvalidInput))?;
    let name=CString::new(relative).map_err(|_|io::Error::from(io::ErrorKind::InvalidInput))?;
    let how=OpenHow{flags:(libc::O_RDONLY|libc::O_DIRECTORY|libc::O_CLOEXEC|libc::O_NONBLOCK) as u64,mode:0,resolve:0x02|0x04|0x08};
    let fd=unsafe{libc::syscall(libc::SYS_openat2,root.as_raw_fd(),name.as_ptr(),&how,std::mem::size_of::<OpenHow>())};
    if fd<0{return Err(io::Error::last_os_error())}
    Ok(unsafe{File::from_raw_fd(fd as i32)})
}
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub enum PathKind{Missing,File,Directory}
// Metadata-only condition probe, confined to the same pinned public root.
// O_PATH avoids opening FIFO/device data; symlinks and special objects are
// errors, not "missing" (otherwise Not File could accidentally admit them).
pub fn path_kind(root:&File,path:&str)->io::Result<PathKind>{
    if path=="/"{return Ok(PathKind::Directory)}
    let relative=path.strip_prefix('/').ok_or_else(||io::Error::from(io::ErrorKind::InvalidInput))?;
    let name=CString::new(relative).map_err(|_|io::Error::from(io::ErrorKind::InvalidInput))?;
    let how=OpenHow{flags:(libc::O_PATH|libc::O_CLOEXEC) as u64,mode:0,resolve:0x02|0x04|0x08};
    let fd=unsafe{libc::syscall(libc::SYS_openat2,root.as_raw_fd(),name.as_ptr(),&how,std::mem::size_of::<OpenHow>())};
    if fd<0{
        let e=io::Error::last_os_error();
        if e.kind()==io::ErrorKind::NotFound||e.raw_os_error()==Some(libc::ENOTDIR){return Ok(PathKind::Missing)}
        return Err(e)
    }
    let file=unsafe{File::from_raw_fd(fd as i32)};
    let m=file.metadata()?;
    if m.is_file(){Ok(PathKind::File)}else if m.is_dir(){Ok(PathKind::Directory)}
    else{Err(io::Error::from(io::ErrorKind::InvalidData))}
}
pub fn read_static(root:&File,path:&str,head:bool)->io::Result<(u64,Vec<u8>)>{
    let file=open_regular(root,path)?;
    let meta=file.metadata()?;
    if meta.len()>MAX_STATIC as u64{return Err(io::Error::from(io::ErrorKind::InvalidData))}
    if head{return Ok((meta.len(),Vec::new()))}
    let mut data=Vec::with_capacity(meta.len() as usize);
    file.take(MAX_STATIC as u64+1).read_to_end(&mut data)?;
    if data.len()>MAX_STATIC{return Err(io::Error::from(io::ErrorKind::InvalidData))}
    Ok((data.len() as u64,data))
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn independent_nested_front_controllers(){
        let mounts=MountTable::from_entrypoints([
            ("/index.php".into(),"root"),("/api/index.php".into(),"api"),
            ("/api2/index.php".into(),"api2"),("/api/admin/index.php".into(),"admin"),
            ("/api/tool.php".into(),"tool"),
        ]);
        for (path,want) in [("/api",Some("api")),("/api/",Some("api")),
            ("/api/v1/users",Some("api")),("/api2/v1",Some("api2")),
            ("/api/admin/x",Some("admin")),("/api/admin2",Some("api")),
            ("/apix",None),("/",None),("/front/profile",None)]{
            assert_eq!(mounts.resolve(path).copied(),want,"{path}");
        }
    }

    #[test]fn retired_private_configuration_is_still_denied(){
        for stem in [b"\x50\x48\x72\x75\x6e\x6e\x65\x72\x46\x69\x6c\x65".as_slice(),
                     b"\x53\x61\x6b\x65\x72\x46\x69\x6c\x65".as_slice()]{
            let name=std::str::from_utf8(stem).unwrap();
            for variant in [name.to_owned(),name.to_ascii_lowercase(),name.to_ascii_uppercase()]{
                assert!(normalize(&format!("/{variant}")).is_none());
                assert!(normalize(&format!("/nested/{variant}.errors.log")).is_none());
            }
        }
    }
    #[test]fn canonical_path_policy(){
        for path in ["/../x","/%2e%2e/x","/%252e%252e/x","/a%2fb","/a%5cb","/a%00b","/a%0ab","/a%ff","/a%","//host/x","/x//y","/a%23b","/a%3fb","/.env","/%76endor/x","/Madosho.rules","/madosho.rules.ERRORS.LOG","/x.php.css","/INDEX.PHP","/x.php/path","/composer.lock"]{
            assert!(normalize(path).is_none(),"{path}");
        }
        for (raw,expected) in [("/","/"),("/index.php","/index.php"),("/%69ndex.php","/index.php"),("/hello%20world","/hello world"),("/%E6%97%A5%E6%9C%AC.css","/日本.css"),("/a+b","/a+b"),("/a/","/a/"),("/api/index.php","/api/index.php")]{
            assert_eq!(normalize(raw).unwrap(),expected);
        }
    }
}
