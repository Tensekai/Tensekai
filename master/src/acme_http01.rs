//! Dedicated bounded HTTP-01 responder. Never routes to PHP or the web root.
use serde::Deserialize;
use std::{collections::HashMap,fs::OpenOptions,io::{self,Read},net::SocketAddr,os::unix::fs::OpenOptionsExt,path::{Path,PathBuf},sync::Arc,time::Duration};
use tokio::{io::{AsyncReadExt,AsyncWriteExt},net::{TcpListener,TcpStream},sync::Semaphore,time::timeout};
type Result<T>=std::result::Result<T,Box<dyn std::error::Error>>;
#[path="../../src/acme_files.rs"]
mod files;
use files::{PREFIX,protected};
pub(crate) use files::token;
pub(crate) use files::{challenge_dir,read_token};
const MAX_HEADER:usize=8192;
const DEADLINE:Duration=Duration::from_secs(3);
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config{listen:SocketAddr,hosts:HashMap<String,PathBuf>,#[serde(default)] public_http:bool,#[serde(default)] redirect_https:bool}
fn bad(msg:&'static str)->io::Error{io::Error::new(io::ErrorKind::InvalidData,msg)}
// Parse exactly one bodyless origin-form GET. No decoding, redirects,
// proxy headers, generic file service or application fallback.
#[derive(Debug,PartialEq,Eq)]
pub(crate) enum Target<'a>{Challenge(&'a str),Redirect(&'a str)}
pub(crate) fn parse_request(data:&[u8],redirect:bool)->io::Result<(String,Target<'_>)>{
    let text=std::str::from_utf8(data).map_err(|_|bad("invalid header"))?;
    let (head,tail)=text.split_once("\r\n\r\n").ok_or_else(||bad("incomplete header"))?;
    if !tail.is_empty(){return Err(bad("unexpected request body or pipeline"))}
    let mut lines=head.split("\r\n");
    let first=lines.next().ok_or_else(||bad("missing request line"))?;
    let mut parts=first.split(' ');
    let method=parts.next().ok_or_else(||bad("missing method"))?;
    if method!="GET"&&!(redirect&&method=="HEAD"){return Err(bad("GET or enabled HEAD required"))}
    let target=parts.next().ok_or_else(||bad("missing target"))?;
    if !matches!(parts.next(),Some("HTTP/1.1"|"HTTP/1.0"))||parts.next().is_some(){return Err(bad("invalid HTTP version"))}
    let t=if let Some(t)=target.strip_prefix(PREFIX){
        if method!="GET"||!token(t){return Err(bad("invalid challenge token"))}
        Target::Challenge(t)
    }else{
        // Fixed HTTPS scheme and host from the configured allowlist;
        // origin-form paths only, no absolute URLs, fragments or backslashes.
        if !redirect||!target.starts_with('/')||target.starts_with("//")||
            target.bytes().any(|b|!b.is_ascii_graphic()||matches!(b,b'\\'|b'#'))||
            target.parse::<axum::http::uri::PathAndQuery>().is_err(){
            return Err(bad("invalid redirect target"))
        }
        Target::Redirect(target)
    };
    let mut host=None;let mut length=false;
    for line in lines{
        let (k,v)=line.split_once(':').ok_or_else(||bad("invalid header field"))?;
        let name=axum::http::HeaderName::from_bytes(k.as_bytes()).map_err(|_|bad("invalid header name"))?;
        if v.bytes().any(|b|b<32&&b!=9||b==127){return Err(bad("invalid header value"))}
        let v=v.trim_matches([' ','\t']);
        if name==axum::http::header::HOST{
            if host.is_some(){return Err(bad("duplicate Host"))}
            if v.contains('@'){return Err(bad("userinfo not allowed"))}
            let a=v.parse::<axum::http::uri::Authority>().map_err(|_|bad("invalid Host"))?;
            if !crate::handoff::valid_host(a.host()){return Err(bad("invalid host name"))}
            host=Some(a.host().to_ascii_lowercase());
        }else if name==axum::http::header::TRANSFER_ENCODING||name==axum::http::header::EXPECT{
            return Err(bad("unsupported request framing"))
        }else if name==axum::http::header::CONTENT_LENGTH{
            if length||v!="0"{return Err(bad("body not allowed"))}length=true;
        }
    }
    Ok((host.ok_or_else(||bad("missing Host"))?,t))
}
#[cfg(test)]
fn request(data:&[u8])->io::Result<(String,&str)>{
    match parse_request(data,false)?{
        (host,Target::Challenge(t))=>Ok((host,t)),
        _=>Err(bad("challenge required"))
    }
}
async fn handle(mut stream:TcpStream,hosts:Arc<HashMap<String,PathBuf>>,redirect:bool)->io::Result<()>{
    let mut buf=[0u8;MAX_HEADER];let mut n=0;
    loop{
        if n==buf.len(){return Err(bad("header too large"))}
        let got=stream.read(&mut buf[n..]).await?;
        if got==0{return Ok(())}n+=got;
        if buf[..n].windows(4).any(|x|x==b"\r\n\r\n"){break}
    }
    let (status,body,location)=match parse_request(&buf[..n],redirect){
        Ok((host,target))=>match hosts.get(&host){
            Some(dir)=>match target{
                Target::Challenge(t)=>match read_token(dir,t){
                    Ok(body)=>("200 OK",body,String::new()),
                    Err(_)=>("404 Not Found",Vec::new(),String::new())
                },
                Target::Redirect(path)=>("308 Permanent Redirect",Vec::new(),format!("Location: https://{host}{path}\r\n"))
            },
            None=>("404 Not Found",Vec::new(),String::new())
        },
        Err(_)=>("400 Bad Request",Vec::new(),String::new())
    };
    let head=format!("HTTP/1.1 {status}\r\n{location}Content-Type: application/octet-stream\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",body.len());
    stream.write_all(head.as_bytes()).await?;stream.write_all(&body).await?;stream.shutdown().await
}
pub fn run(args:&[String])->Result<()>{
    if args.len()!=1{return Err("usage: sakerphp tls challenge-serve CONFIG_TOML".into())}
    if unsafe{libc::geteuid()}==0{return Err("ACME HTTP-01 responder must run as non-root".into())}
    let path=Path::new(&args[0]);protected(path,false)?;
    let file=OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(path)?;
    let mut text=String::new();file.take(65537).read_to_string(&mut text)?;
    if text.len()>65536{return Err("ACME config too large".into())}
    let cfg:Config=toml::from_str(&text)?;
    if cfg.listen.port()==0||cfg.hosts.is_empty()||cfg.hosts.len()>256||
        (!cfg.public_http&&(!cfg.listen.ip().is_loopback()||cfg.listen.port()<1024))||
        (cfg.public_http&&cfg.listen.port()<1024&&cfg.listen.port()!=80){
        return Err("HTTP-01 responder requires explicit public_http for non-loopback or port 80, and 1..256 hosts".into())
    }
    let mut hosts=HashMap::new();
    for (host,webroot) in cfg.hosts{
        if !crate::handoff::valid_host(&host){return Err("invalid ACME host".into())}
        protected(&webroot,true)?;
        let dir=webroot.join(".well-known/acme-challenge");protected(&dir,true)?;
        if hosts.insert(host.to_ascii_lowercase(),dir).is_some(){return Err("duplicate ACME host".into())}
    }
    let rt=tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build()?;
    rt.block_on(async move{
        let listener=TcpListener::bind(cfg.listen).await?;
        let hosts=Arc::new(hosts);let slots=Arc::new(Semaphore::new(64));let redirect=cfg.redirect_https;
        let mut term=tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
        println!("TENSEKAI_ACME_HTTP01_READY {} public={} redirect_https={}",cfg.listen,cfg.public_http,redirect);
        loop{
            tokio::select!{
                _=term.recv()=>break,
                accepted=listener.accept()=>{
                    let (stream,_)=accepted?;
                    let Ok(permit)=slots.clone().try_acquire_owned()else{continue};
                    let hosts=hosts.clone();
                    tokio::spawn(async move{let _permit=permit;let _=timeout(DEADLINE,handle(stream,hosts,redirect)).await;});
                }
            }
        }
        Ok::<(),io::Error>(())
    })?;
    Ok(())
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn redirect_origin_and_host(){
        let valid=b"GET /path?x=1 HTTP/1.1\r\nHost: A.test:8080\r\n\r\n";
        assert_eq!(parse_request(valid,true).unwrap(),("a.test".into(),Target::Redirect("/path?x=1")));
        for target in ["//evil.test","https://evil.test/","/\\evil.test","/a#b","/.well-known/acme-challenge/../secret"]{
            let req=format!("GET {target} HTTP/1.1\r\nHost: a.test\r\n\r\n");
            assert!(parse_request(req.as_bytes(),true).is_err(),"{target}");
        }
        assert!(parse_request(b"GET / HTTP/1.1\r\nHost: attacker@a.test\r\n\r\n",true).is_err());
        assert!(parse_request(valid,false).is_err());
    }
    #[test]
    fn strict_origin_request(){
        let t="abcdefghijklmnopqrstuvwxyz0123456789";
        let valid=format!("GET {PREFIX}{t} HTTP/1.1\r\nHost: A.test:80\r\n\r\n");
        assert_eq!(request(valid.as_bytes()).unwrap(),("a.test".into(),t));
        for invalid in [
            valid.replace("GET","POST"),valid.replace(t,"../secret"),valid.replace(t,"a%2fb"),
            valid.replace(t,&format!("{t}?q=1")),valid.replace("Host: A.test:80","Host: a.test\r\nHost: b.test"),
            valid.replace("Host: A.test:80","Host: a.test\r\nTransfer-Encoding: chunked"),
            valid.replace("Host: A.test:80","Host: a.test\r\nContent-Length: 1"),format!("{valid}x")
        ]{assert!(request(invalid.as_bytes()).is_err(),"{invalid}");}
    }
}
