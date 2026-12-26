//! Madosho.rules v0 experimental compiler/evaluator. No filesystem or HTTP I/O here.
//! Single-pass terminal routing with bounded nested condition scopes.
use regex::{Regex,RegexBuilder,Captures};
use crate::routing;
use std::{cell::Cell,fs::File,sync::Arc};
const MAX_FILE:usize=16*1024;
const MAX_RULES:usize=64;
const MAX_OUTPUT:usize=8192;
#[derive(Debug,PartialEq,Eq)]
pub struct Diagnostic{pub line:usize,pub code:&'static str}
type Result<T>=std::result::Result<T,Diagnostic>;
fn err(line:usize,code:&'static str)->Diagnostic{Diagnostic{line,code}}
#[derive(Debug,PartialEq,Eq)]
pub enum Decision{
    Pass,
    Deny,
    Return{status:u16},
    Rewrite{path:String,query:Option<String>},
    Redirect{location:String,status:u16},
}
#[derive(Clone,Copy)]
enum Kind{Deny,Rewrite,Redirect,Return(u16)}
#[derive(Default)]
struct Flags{nc:bool,qsa:bool,qsd:bool,terminal:bool,status:Option<u16>}
enum Piece{Literal(String),Capture(usize)}
struct Target{path:Vec<Piece>,query:Option<Vec<Piece>>}
struct Rule{kind:Kind,pattern:Regex,target:Option<Target>,flags:Flags,scopes:Vec<Arc<Condition>>}
pub struct Policy{rules:Vec<Rule>,needs_fs:bool,cache:crate::http_cache::Rules,authorization:Option<bool>}
fn tokens(s:&str,line:usize)->Result<Vec<String>>{
    let mut out=Vec::new();
    let mut iter=s.chars().peekable();
    while let Some(c)=iter.next(){
        if c.is_ascii_whitespace(){continue}
        let mut token=String::new();
        if c=='"'{
            let mut closed=false;
            while let Some(c)=iter.next(){
                if c=='"'{closed=true;break}
                if c=='\\'&&iter.peek()==Some(&'"'){iter.next();token.push('"');}
                else{token.push(c);}
            }
            if !closed||iter.peek().is_some_and(|c|!c.is_ascii_whitespace()){return Err(err(line,"E_QUOTE"))}
        }else{
            token.push(c);
            while iter.peek().is_some_and(|c|!c.is_ascii_whitespace()){
                let c=iter.next().unwrap();
                if c=='"'{return Err(err(line,"E_QUOTE"))}
                token.push(c);
            }
        }
        out.push(token);
        if out.len()>32{return Err(err(line,"E_ARGUMENTS"))}
    }
    Ok(out)
}
enum Atom{File,Directory,Method(String),Path(Regex)}
struct Term{negated:bool,atom:Atom}
struct Condition{alternatives:Vec<Vec<Term>>}
struct Context<'a>{
    path:&'a str,method:&'a str,root:Option<&'a File>,
    kind:Cell<Option<std::result::Result<routing::PathKind,()>>>,
}
impl<'a> Context<'a>{
    fn new(path:&'a str,method:&'a str,root:Option<&'a File>)->Self{
        Self{path,method,root,kind:Cell::new(None)}
    }
    fn kind(&self)->std::result::Result<routing::PathKind,()>{
        if let Some(k)=self.kind.get(){return k}
        let result=self.root.ok_or(()).and_then(|root|routing::path_kind(root,self.path).map_err(|_|()));
        self.kind.set(Some(result));result
    }
}
impl Condition{
    fn matches(&self,ctx:&Context<'_>)->std::result::Result<bool,()>{
        // Evaluate every term even after a false/true result: an unsafe
        // filesystem probe cannot be hidden by a short-circuit branch.
        let mut any=false;
        for terms in &self.alternatives{
            let mut all=true;
            for term in terms{
                let yes=match &term.atom{
                    Atom::File=>ctx.kind()?==routing::PathKind::File,
                    Atom::Directory=>ctx.kind()?==routing::PathKind::Directory,
                    Atom::Method(m)=>ctx.method==m,
                    Atom::Path(re)=>re.is_match(ctx.path),
                };
                all&=yes!=term.negated;
            }
            any|=all;
        }
        Ok(any)
    }
}
fn regex(pattern:&str,nc:bool,line:usize)->Result<Regex>{
    if pattern.is_empty()||pattern.len()>1024{return Err(err(line,"E_PATTERN_SIZE"))}
    RegexBuilder::new(pattern).case_insensitive(nc).size_limit(128*1024)
        .dfa_size_limit(128*1024).nest_limit(32).build().map_err(|_|err(line,"E_PATTERN"))
}
fn condition(t:&[String],line:usize)->Result<(Condition,bool)>{
    if t.is_empty(){return Err(err(line,"E_CONDITION"))}
    let mut alternatives=vec![Vec::new()];let mut i=0;let mut needs_fs=false;let mut count=0;
    loop{
        let negated=t.get(i).is_some_and(|s|s=="Not");
        if negated{i+=1;}
        let atom=match t.get(i).map(String::as_str){
            Some("File")=>{needs_fs=true;Atom::File},
            Some("Directory")=>{needs_fs=true;Atom::Directory},
            Some("Method")=>{
                i+=1;let m=t.get(i).ok_or_else(||err(line,"E_CONDITION"))?;
                if m.is_empty()||m.len()>32||!m.bytes().all(|b|b.is_ascii_uppercase()||b==b'-'){return Err(err(line,"E_METHOD"))}
                Atom::Method(m.clone())
            },
            Some("Path")=>{
                i+=1;let p=t.get(i).ok_or_else(||err(line,"E_CONDITION"))?;
                Atom::Path(regex(p,false,line)?)
            },
            _=>return Err(err(line,"E_CONDITION")),
        };
        count+=1;if count>8{return Err(err(line,"E_CONDITION_LIMIT"))}
        alternatives.last_mut().unwrap().push(Term{negated,atom});
        i+=1;if i==t.len(){break}
        match t[i].as_str(){
            "And"=>{},
            "Or"=>alternatives.push(Vec::new()),
            _=>return Err(err(line,"E_CONDITION_OPERATOR")),
        }
        i+=1;
    }
    Ok((Condition{alternatives},needs_fs))
}
impl Rule{
    fn applies(&self,ctx:&Context<'_>)->std::result::Result<bool,()>{
        let mut all=true;
        for scope in &self.scopes{all&=scope.matches(ctx)?;}
        Ok(all)
    }
}
fn flags(raw:Option<&String>,line:usize)->Result<Flags>{
    let mut f=Flags::default();
    let Some(raw)=raw else{return Ok(f)};
    let list=raw.strip_prefix('[').and_then(|s|s.strip_suffix(']')).ok_or_else(||err(line,"E_FLAGS"))?;
    for flag in list.split(','){
        match flag{
            "NC" if !f.nc=>f.nc=true,
            "QSA" if !f.qsa=>f.qsa=true,
            "QSD" if !f.qsd=>f.qsd=true,
            "L"|"END" if !f.terminal=>f.terminal=true,
            "R=301"|"R=302"|"R=303"|"R=307"|"R=308" if f.status.is_none()=>f.status=flag[2..].parse().ok(),
            _=>return Err(err(line,"E_FLAG")),
        }
    }
    if f.qsa&&f.qsd{return Err(err(line,"E_QUERY_CONFLICT"))}
    Ok(f)
}
fn pieces(s:&str,captures:usize,line:usize)->Result<Vec<Piece>>{
    let mut parts=Vec::new();let mut literal=String::new();let mut chars=s.chars().peekable();
    while let Some(c)=chars.next(){
        if c!='$'{literal.push(c);continue}
        if chars.peek()==Some(&'$'){chars.next();literal.push('$');continue}
        let Some(n)=chars.next().and_then(|c|c.to_digit(10))else{return Err(err(line,"E_CAPTURE"))};
        if n==0||n as usize>=captures||chars.peek().is_some_and(|c|c.is_ascii_digit()){return Err(err(line,"E_CAPTURE"))}
        if !literal.is_empty(){parts.push(Piece::Literal(std::mem::take(&mut literal)));}
        parts.push(Piece::Capture(n as usize));
    }
    if !literal.is_empty(){parts.push(Piece::Literal(literal));}
    Ok(parts)
}
fn target(s:&str,captures:usize,line:usize)->Result<Target>{
    if !s.starts_with('/')||s.starts_with("//")||s.len()>2048||
        s.bytes().any(|b|!(33..=126).contains(&b)||matches!(b,b'\\'|b'#'|b'"')){
        return Err(err(line,"E_TARGET"))
    }
    let (path,query)=s.split_once('?').map_or((s,None),|(p,q)|(p,Some(q)));
    if path.contains('%'){return Err(err(line,"E_TARGET_ENCODING"))}
    let path=pieces(path,captures,line)?;
    // Validate literal shape now; every actual expansion is validated again.
    let sample=path.iter().map(|p|match p{Piece::Literal(v)=>v.as_str(),Piece::Capture(_)=>"x"}).collect::<String>();
    if routing::normalize(&sample).is_none(){return Err(err(line,"E_TARGET_PATH"))}
    Ok(Target{path,query:query.map(|q|pieces(q,captures,line)).transpose()?})
}
fn append_encoded(out:&mut String,s:&str,path:bool){
    const HEX:&[u8]=b"0123456789ABCDEF";
    for b in s.bytes(){
        if b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.'|b'~')||(path&&b==b'/'){out.push(b as char);}
        else{out.push('%');out.push(HEX[(b>>4) as usize] as char);out.push(HEX[(b&15) as usize] as char);}
        if out.len()>MAX_OUTPUT{break}
    }
}
fn expand(parts:&[Piece],caps:&Captures<'_>,path:bool)->Option<String>{
    let mut out=String::new();
    for part in parts{
        match part{
            Piece::Literal(s)=>out.push_str(s),
            Piece::Capture(i)=>append_encoded(&mut out,caps.get(*i).map_or("",|m|m.as_str()),path),
        }
        if out.len()>MAX_OUTPUT{return None}
    }
    Some(out)
}
impl Policy{
    pub fn is_empty(&self)->bool{self.rules.is_empty()&&!self.cache.active()&&self.authorization!=Some(false)}
    pub fn forward_authorization(&self)->bool{self.authorization.unwrap_or(true)}
    pub fn cache(&self)->&crate::http_cache::Rules{&self.cache}
    pub fn compile(source:&str)->Result<Self>{
        if source.len()>MAX_FILE{return Err(err(0,"E_SIZE"))}
        if source.bytes().any(|b|b<32&&!matches!(b,b'\t'|b'\r'|b'\n')||b==127){return Err(err(0,"E_CONTROL"))}
        let mut rules=Vec::new();let mut scopes=Vec::new();let mut needs_fs=false;let mut blocks=0;let mut cache=crate::http_cache::Rules::default();let mut authorization=None;
        for (i,raw) in source.lines().enumerate(){
            let line=i+1;let raw=raw.trim();
            if raw.is_empty()||raw.starts_with('#'){continue}
            let t=tokens(raw,line)?;
            if t.first().is_some_and(|s|s=="}"){
                if t.len()!=1||scopes.pop().is_none(){return Err(err(line,"E_BLOCK"))}
                continue
            }
            if t.first().is_some_and(|s|s=="When"){
                blocks+=1;
                if blocks>32||scopes.len()>=4{return Err(err(line,"E_BLOCK_LIMIT"))}
                if t.len()<3||t.last().is_none_or(|s|s!="{"){return Err(err(line,"E_BLOCK"))}
                let (c,fs)=condition(&t[1..t.len()-1],line)?;
                needs_fs|=fs;scopes.push(Arc::new(c));continue
            }
            if t.first().is_some_and(|s|s=="Authorization"){
                if !scopes.is_empty(){return Err(err(line,"E_AUTHORIZATION_SCOPE"))}
                if authorization.is_some(){return Err(err(line,"E_AUTHORIZATION_DUPLICATE"))}
                authorization=match t.get(1).map(String::as_str){
                    Some("On") if t.len()==2=>Some(true),
                    Some("Off") if t.len()==2=>Some(false),
                    _=>return Err(err(line,"E_AUTHORIZATION_ARGUMENTS")),
                };
                continue
            }
            if t.first().is_some_and(|s|matches!(s.as_str(),"Cache"|"NoCache")){
                if !scopes.is_empty(){return Err(err(line,"E_CACHE_SCOPE"))}
                cache.add(&t).map_err(|code|err(line,code))?;
                continue
            }
            if rules.len()>=MAX_RULES{return Err(err(line,"E_RULE_LIMIT"))}
            if t.first().is_some_and(|s|s=="Return"){
                let status=t.get(1).and_then(|s|s.parse::<u16>().ok()).filter(|n|matches!(n,204|403|404|410|503)).ok_or_else(||err(line,"E_RETURN"))?;
                if t.len()!=2{return Err(err(line,"E_ARGUMENTS"))}
                rules.push(Rule{kind:Kind::Return(status),pattern:regex("^",false,line)?,target:None,flags:Flags::default(),scopes:scopes.clone()});
                continue
            }
            let kind=match t.first().map(String::as_str){
                Some("Deny")=>Kind::Deny,Some("Rewrite")=>Kind::Rewrite,Some("Redirect")=>Kind::Redirect,
                _=>return Err(err(line,"E_DIRECTIVE")),
            };
            let required=if matches!(kind,Kind::Deny){2}else{3};
            if t.len()<required||t.len()>required+1{return Err(err(line,"E_ARGUMENTS"))}
            let f=flags(t.get(required),line)?;
            if matches!(kind,Kind::Deny)&&(f.qsa||f.qsd||f.status.is_some()||f.terminal)||
                matches!(kind,Kind::Rewrite)&&f.status.is_some(){return Err(err(line,"E_FLAG_DIRECTIVE"))}
            let pattern=regex(&t[1],f.nc,line)?;
            let target=if matches!(kind,Kind::Deny){None}else{Some(target(&t[2],pattern.captures_len(),line)?)};
            rules.push(Rule{kind,pattern,target,flags:f,scopes:scopes.clone()});
        }
        if !scopes.is_empty(){return Err(err(source.lines().count(),"E_BLOCK_UNCLOSED"))}
        Ok(Self{rules,needs_fs,cache,authorization})
    }
    pub fn needs_fs(&self)->bool{self.needs_fs}
    fn denied(&self,ctx:&Context<'_>)->std::result::Result<bool,()>{
        for r in &self.rules{
            if matches!(r.kind,Kind::Deny)&&r.pattern.is_match(ctx.path)&&r.applies(ctx)?{return Ok(true)}
        }
        Ok(false)
    }
    // Input path is the original encoded HTTP path; never bypass shared policy.
    // Denies are absolute (including on the output), regardless of rule order.
    #[cfg(test)]
    pub fn evaluate(&self,raw:&str,query:Option<&str>)->Decision{self.evaluate_with(raw,query,"GET",None)}
    pub fn evaluate_with(&self,raw:&str,query:Option<&str>,method:&str,root:Option<&File>)->Decision{
        let Some(path)=routing::normalize(raw)else{return Decision::Deny};
        if query.is_some_and(|q|q.len()>MAX_OUTPUT||q.bytes().any(|b|!(33..=126).contains(&b)||b==b'#')){return Decision::Deny}
        let ctx=Context::new(&path,method,root);
        if !matches!(self.denied(&ctx),Ok(false)){return Decision::Deny}
        for rule in &self.rules{
            if matches!(rule.kind,Kind::Deny){continue}
            let Some(caps)=rule.pattern.captures(&path)else{continue};
            match rule.applies(&ctx){Ok(true)=>{},Ok(false)=>continue,Err(_)=>return Decision::Deny}
            if let Kind::Return(status)=rule.kind{return Decision::Return{status}}
            let Some(target)=&rule.target else{continue};
            let Some(output)=expand(&target.path,&caps,true)else{return Decision::Deny};
            let Some(normal)=routing::normalize(&output)else{return Decision::Deny};
            if !matches!(self.denied(&Context::new(&normal,method,root)),Ok(false)){return Decision::Deny}
            let mut q=match &target.query{
                Some(parts)=>match expand(parts,&caps,false){Some(q)=>Some(q),None=>return Decision::Deny},
                None if !rule.flags.qsd=>query.map(str::to_owned),
                None=>None,
            };
            if rule.flags.qsa&&target.query.is_some(){
                if let Some(original)=query.filter(|q|!q.is_empty()){
                    let q=q.get_or_insert_with(String::new);
                    if !q.is_empty(){q.push('&');}q.push_str(original);
                }
            }
            if q.as_ref().is_some_and(|q|q.len()>MAX_OUTPUT){return Decision::Deny}
            if matches!(rule.kind,Kind::Redirect){
                let mut location=output;
                if let Some(q)=q{location.push('?');location.push_str(&q);}
                if location.len()>MAX_OUTPUT{return Decision::Deny}
                return Decision::Redirect{location,status:rule.flags.status.unwrap_or(302)}
            }
            return Decision::Rewrite{path:normal.into_owned(),query:q}
        }
        Decision::Pass
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn rules_and_queries(){
        let p=Policy::compile("Deny ^/private(?:/|$)\nRewrite ^/products/([0-9]+)$ /index.php?id=$1 [L,QSA]\nRedirect ^/old$ /new [R=301,L]").unwrap();
        assert_eq!(p.evaluate("/products/12",Some("lang=it")),Decision::Rewrite{path:"/index.php".into(),query:Some("id=12&lang=it".into())});
        assert_eq!(p.evaluate("/old",Some("a=1")),Decision::Redirect{location:"/new?a=1".into(),status:301});
        assert_eq!(p.evaluate("/private/x",None),Decision::Deny);
        assert_eq!(p.evaluate("/other",None),Decision::Pass);
    }
    #[test]fn boundaries_and_encoding(){
        let p=Policy::compile("Rewrite ^/a/(.*)$ /index.php?q=$1\nRedirect ^/b/(.*)$ /$1\nDeny ^/secret(?:/|$)").unwrap();
        assert_eq!(p.evaluate("/a/x&admin=1",None),Decision::Rewrite{path:"/index.php".into(),query:Some("q=x%26admin%3D1".into())});
        for raw in ["/b/secret","/b/.env","/b/Madosho.rules","/b/Madosho.rules.errors.log","/b/vendor/a","/a/%2f","/a/%252e","/a/../x"]{assert_eq!(p.evaluate(raw,None),Decision::Deny,"{raw}");}
        assert_eq!(p.evaluate("/b/a%20b",None),Decision::Redirect{location:"/a%20b".into(),status:302});
    }
    #[test]fn invalid_file_rejected_as_whole(){
        for text in ["Rewrite ^/x$ //evil.example [L]","Rewrite ^/x$ /../x","Rewrite ^/x$ /index.php?q=$1","Rewrite ^/x$ /x [QSA,QSD]","Deny [","Deny ^/x [R=301]","When Method POST {","Redirect ^/x$ https://evil.example","Deny ^/x\nBogus x","Rewrite ^/x$ /x [Z]"]{
            assert!(Policy::compile(text).is_err(),"{text}");
        }
        assert!(Policy::compile(&"Deny ^/x\n".repeat(65)).is_err());
        assert!(Policy::compile(&"x".repeat(MAX_FILE+1)).is_err());
        assert_eq!(Policy::compile("").unwrap().evaluate("/x",None),Decision::Pass);
    }

    #[test]fn nested_conditions_and_precedence(){
        let p=Policy::compile("When Method POST Or Method GET And Path ^/api/ {\nWhen Not Path ^/api/private {\nReturn 410\n}\n}\nDeny ^/api/blocked").unwrap();
        assert!(!p.needs_fs());
        assert_eq!(p.evaluate_with("/else",None,"POST",None),Decision::Return{status:410});
        assert_eq!(p.evaluate("/api/item",None),Decision::Return{status:410});
        assert_eq!(p.evaluate("/else",None),Decision::Pass);
        assert_eq!(p.evaluate("/api/private",None),Decision::Pass);
        assert_eq!(p.evaluate("/api/blocked",None),Decision::Deny);
        for raw in ["When File {\n","}\n","When Not Not File {\n}\n","When Method GET And {\n}\n","When Method get {\n}\n","When File Or {\n}\n","Return 200","Return 404 [L]"]{assert!(Policy::compile(raw).is_err(),"{raw}");}
        let fs=Policy::compile("When Not File And Not Directory {\nRewrite ^/.*$ /index.php\n}").unwrap();
        assert!(fs.needs_fs());
        assert_eq!(fs.evaluate("/missing",None),Decision::Deny);
    }

    #[test]fn cache_grammar(){
        use crate::http_cache::Eligibility;
        let p=Policy::compile("Cache On\nCache Prefix /products TTL=60\nNoCache Exact /products/availability").unwrap();
        assert!(!p.is_empty());
        assert_eq!(p.cache().select("/products/1","/index.php"),Some(Eligibility::Explicit(60)));
        assert_eq!(p.cache().select("/products/availability","/index.php"),None);
        for text in ["Cache Headers On","Cache Headers Off","Cache On\nCache Off","Cache Exact /x TTL=0","Cache Exact /.env TTL=60","When File {\nCache On\n}","NoCache Exact /x TTL=60"]{assert!(Policy::compile(text).is_err(),"{text}");}
    }

    #[test]fn authorization_policy(){
        assert!(Policy::compile("").unwrap().forward_authorization());
        assert!(Policy::compile("Authorization On").unwrap().forward_authorization());
        let off=Policy::compile("Authorization Off").unwrap();
        assert!(!off.forward_authorization()&&!off.is_empty());
        for invalid in ["Authorization","Authorization off","Authorization On extra","Authorization Off\nAuthorization On","When File {\nAuthorization Off\n}"]{
            assert!(Policy::compile(invalid).is_err(),"{invalid}");
        }
    }
}
