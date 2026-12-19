//! Narrow, buffered FastCGI responder transport for standalone classic_fpm_socket.
use axum::http::{header, HeaderMap, HeaderName, HeaderValue, StatusCode};
use std::{borrow::Cow, io, path::Path};
use tokio::{io::{AsyncReadExt, AsyncWriteExt}, net::UnixStream};

const BEGIN_REQUEST:u8=1;
const END_REQUEST:u8=3;
const PARAMS:u8=4;
const STDIN:u8=5;
const STDOUT:u8=6;
const STDERR:u8=7;
const MAX_PARAMS:usize=64*1024;
const MAX_HEADERS:usize=32*1024;
const MAX_RESPONSE:usize=8*1024*1024;
const MAX_RECORDS:usize=4096;
fn invalid()->io::Error { io::Error::new(io::ErrorKind::InvalidData,"invalid FastCGI response or limits exceeded") }

fn wire_length(out:&mut Vec<u8>,len:usize){
    if len<128 {out.push(len as u8)} else {out.extend_from_slice(&((len as u32)|0x8000_0000).to_be_bytes());}
}
fn allowed(name:&str)->bool{
    // Explicit conventional CGI values only. Never let input supply PHP_VALUE,
    // PHP_ADMIN_VALUE, PATH_INFO, or arbitrary environment settings.
    matches!(name,
        "REQUEST_METHOD"|"REQUEST_URI"|"QUERY_STRING"|"SCRIPT_FILENAME"|"SCRIPT_NAME"|"PHP_SELF"|
        "DOCUMENT_ROOT"|"SERVER_PROTOCOL"|"SERVER_SOFTWARE"|"SERVER_NAME"|"SERVER_PORT"|
        "REMOTE_ADDR"|"REMOTE_PORT"|"REQUEST_SCHEME"|"CONTENT_TYPE"|"CONTENT_LENGTH"|"HTTPS"|
        "HTTP_HOST"|"HTTP_COOKIE"|"HTTP_AUTHORIZATION"|"HTTP_ACCEPT"|"HTTP_ACCEPT_LANGUAGE"|
        "HTTP_ACCEPT_ENCODING"|"HTTP_USER_AGENT"|"HTTP_REFERER"|"HTTP_ORIGIN"|"HTTP_RANGE"|
        "HTTP_IF_MATCH"|"HTTP_IF_NONE_MATCH"|"HTTP_IF_MODIFIED_SINCE"|"HTTP_IF_UNMODIFIED_SINCE"|
        "HTTP_IF_RANGE"|"HTTP_X_REQUESTED_WITH"|"HTTP_X_CSRF_TOKEN"|"HTTP_X_XSRF_TOKEN")
}
fn encode(vars:&[(Cow<'static,str>,String)])->io::Result<Vec<u8>> {
    let mut out=Vec::new();
    let values=vars.iter().map(|(name,val)|(name.as_ref(),val.as_str())).filter(|(name,_)|allowed(name))
        .chain([("GATEWAY_INTERFACE","CGI/1.1"),("REDIRECT_STATUS","200")]);
    for (name,val) in values{
        if out.len()+name.len()+val.len()+8>MAX_PARAMS||val.as_bytes().contains(&0){return Err(invalid())}
        wire_length(&mut out,name.len());wire_length(&mut out,val.len());
        out.extend_from_slice(name.as_bytes());out.extend_from_slice(val.as_bytes());
    }
    Ok(out)
}
async fn write_record(stream:&mut UnixStream,kind:u8,payload:&[u8])->io::Result<()> {
    let [high,low]=(payload.len() as u16).to_be_bytes();
    stream.write_all(&[1,kind,0,1,high,low,0,0]).await?;
    stream.write_all(payload).await
}
pub struct Response{pub status:StatusCode,pub headers:HeaderMap,pub body:Vec<u8>}
pub async fn respond(socket:&Path,vars:&[(Cow<'static,str>,String)],body:&[u8])->io::Result<Response>{
    let params=encode(vars)?;
    let mut stream=UnixStream::connect(socket).await?;
    write_record(&mut stream,BEGIN_REQUEST,&[0,1,0,0,0,0,0,0]).await?;
    for chunk in params.chunks(65535){write_record(&mut stream,PARAMS,chunk).await?;}
    write_record(&mut stream,PARAMS,&[]).await?;
    for chunk in body.chunks(65535){write_record(&mut stream,STDIN,chunk).await?;}
    write_record(&mut stream,STDIN,&[]).await?;
    let mut out=Vec::new();
    let mut stderr=0usize;
    let mut record=vec![0;65535+255];
    let mut ended=false;
    let mut stdout_closed=false;
    for _ in 0..MAX_RECORDS{
        let mut h=[0;8];
        stream.read_exact(&mut h).await?;
        let len=u16::from_be_bytes([h[4],h[5]]) as usize;
        if h[0]!=1||h[2..4]!=[0,1]{return Err(invalid())}
        stream.read_exact(&mut record[..len+usize::from(h[6])]).await?;
        match h[1]{
            STDOUT if !stdout_closed=>{
                if len==0{stdout_closed=true;}
                if out.len()+len>MAX_HEADERS+MAX_RESPONSE{return Err(invalid())}
                out.extend_from_slice(&record[..len]);
            },
            STDERR=>{stderr+=len;if stderr>MAX_HEADERS{return Err(invalid())}},
            END_REQUEST if len==8&&record[..5]==[0;5]=>{ended=true;break},
            _=>return Err(invalid())
        }
    }
    if !ended{return Err(invalid())}
    parse(out)
}
fn parse(mut out:Vec<u8>)->io::Result<Response>{
    let sep=out[..out.len().min(MAX_HEADERS)].windows(4).position(|s|s==b"\r\n\r\n").ok_or_else(invalid)?;
    let mut headers=HeaderMap::new();
    let mut status=None;
    for line in out[..sep].split(|&b|b==b'\n'){
        let line=line.strip_suffix(b"\r").unwrap_or(line);
        let colon=line.iter().position(|&b|b==b':').ok_or_else(invalid)?;
        let name=HeaderName::from_bytes(&line[..colon]).map_err(|_|invalid())?;
        let value=&line[colon+1..];
        let value=&value[value.iter().take_while(|b|matches!(**b,b' '|b'\t')).count()..];
        if name=="status"{
            if status.is_some()||value.len()<3||(value.len()>3&&value[3]!=b' '){return Err(invalid())}
            let parsed=StatusCode::from_bytes(&value[..3]).map_err(|_|invalid())?;
            if !(200..=599).contains(&parsed.as_u16()){return Err(invalid())}
            status=Some(parsed);
        }else if !crate::private_delivery::is_control(name.as_str())&&
            (name==header::CONNECTION||(!crate::hop_by_hop(name.as_str())&&name!=header::CONTENT_LENGTH)){
            headers.append(name,HeaderValue::from_bytes(value).map_err(|_|invalid())?);
        }
    }
    for name in crate::connection_tokens(&headers){headers.remove(name);}
    headers.remove(header::CONNECTION);
    let status=status.unwrap_or_else(||if headers.contains_key(header::LOCATION){StatusCode::FOUND}else{StatusCode::OK});
    let body=out.split_off(sep+4);
    if body.len()>MAX_RESPONSE{return Err(invalid())}
    Ok(Response{status,headers,body})
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn bounds_and_filters_request_parameters(){
        let vars=[(Cow::Borrowed("SCRIPT_FILENAME"),"/srv/app/public/index.php".into()),(Cow::Borrowed("PHP_VALUE"),"sentinel".into()),
                  (Cow::Borrowed("HTTP_PROXY"),"sentinel".into())];
        let params=encode(&vars).unwrap();
        assert!(!params.windows(8).any(|x|x==b"sentinel"));
        assert!(encode(&[(Cow::Borrowed("HTTP_COOKIE"),"x".repeat(MAX_PARAMS))]).is_err());
        let mut buf=Vec::new();wire_length(&mut buf,127);wire_length(&mut buf,128);
        assert_eq!(buf,[127,128,0,0,128]);
    }
    #[test]
    fn parses_status_and_repeated_fields_without_hop_headers(){
        let r=parse(b"Status: 201 Created\r\nSet-Cookie: a=1\r\nSet-Cookie: b=2\r\nConnection: x-private\r\nX-Private: sentinel\r\nContent-Length: 99\r\n\r\nabc".to_vec()).unwrap();
        assert_eq!(r.status,StatusCode::CREATED);
        assert_eq!(r.headers.get_all(header::SET_COOKIE).iter().count(),2);
        assert!(!r.headers.contains_key("x-private")&&!r.headers.contains_key(header::CONTENT_LENGTH));
        assert_eq!(r.body,b"abc");
        assert!(parse(b"Status: 201 Created\r\nStatus: 400 Bogus\r\n\r\n".to_vec()).is_err());
    }
}
