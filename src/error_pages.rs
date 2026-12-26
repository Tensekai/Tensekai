//! Built-in browser-facing server errors; no reflected request data.
use axum::{body::Body,http::{header,HeaderValue,Response,StatusCode}};
use crate::response_policy::ApplicationResponse;
#[derive(Clone,Copy)]
pub struct CustomError;
const MARK:&str=include_str!("../branding/tensekai-mark.svg");
pub fn apply(response:&mut Response<Body>,html:bool,head:bool){
    let status=response.status();
    if !matches!(status.as_u16(),400|401|403|404|405|408|413|429|500|502|503|504)||
        response.extensions().get::<ApplicationResponse>().is_some()||response.extensions().get::<CustomError>().is_some(){return}
    response.headers_mut().insert(header::CACHE_CONTROL,HeaderValue::from_static("no-store"));
    response.headers_mut().remove(header::EXPIRES);
    response.headers_mut().append(header::VARY,HeaderValue::from_static("Accept"));
    if !html{return}
    let reason=status.canonical_reason().unwrap_or("Request failed");
    let body=format!(r#"<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{} {}</title><style>body{{margin:0;background:#f5f8fa;color:#182b37;font:16px system-ui,sans-serif;min-height:100vh;display:grid;place-items:center}}main{{padding:2rem;max-width:36rem}}svg{{width:64px;height:64px}}h1{{font-size:2.4rem}}footer{{color:#49616d}}</style></head><body><main>{}<h1>{} {}</h1><p>The server could not complete this request.</p><footer>Tensekai PHP</footer></main></body></html>"#,status.as_u16(),reason,MARK,status.as_u16(),reason);
    let len=body.len();
    *response.body_mut()=if head{Body::empty()}else{Body::from(body)};
    let h=response.headers_mut();
    for n in [header::CONTENT_ENCODING,header::CONTENT_RANGE,header::ETAG,header::LAST_MODIFIED,header::ACCEPT_RANGES,header::EXPIRES]{h.remove(n);}
    h.insert(header::CACHE_CONTROL,HeaderValue::from_static("no-store"));
    h.insert(header::CONTENT_TYPE,HeaderValue::from_static("text/html; charset=utf-8"));
    h.insert(header::CONTENT_LENGTH,HeaderValue::from_str(&len.to_string()).unwrap());
    h.insert(header::X_CONTENT_TYPE_OPTIONS,HeaderValue::from_static("nosniff"));
    h.insert(header::CONTENT_SECURITY_POLICY,HeaderValue::from_static("default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"));
    h.insert(header::REFERRER_POLICY,HeaderValue::from_static("no-referrer"));
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn browser_and_app(){
        let mut r=Response::builder().status(404).body(Body::empty()).unwrap();
        apply(&mut r,true,true);
        assert_eq!(r.headers()[header::CONTENT_TYPE],"text/html; charset=utf-8");
        assert_eq!(r.headers()[header::CACHE_CONTROL],"no-store");
        let mut r=Response::builder().status(404).body(Body::from("app")).unwrap();
        r.extensions_mut().insert(ApplicationResponse);
        apply(&mut r,true,false);
        assert!(!r.headers().contains_key(header::CONTENT_TYPE));
    }
}
