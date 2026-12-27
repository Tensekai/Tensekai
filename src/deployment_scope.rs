//! Administrator-published intent, consumed only during managed launch.
//! Never opens or executes tenant PHP; pinned app file hashes are assertions
//! to be checked by the unprivileged owner before any neutral preparation.
use serde::Deserialize;
use sha2::{Digest,Sha256};
use std::{collections::BTreeMap,io,path::{Component,Path,PathBuf}};

pub(crate) const MAX:usize=32*1024;
// An administrator may name a reviewed profile, never a command or path.
// A recognized profile is not a readiness receipt or a routing capability.
#[derive(Clone,Copy,Debug,Default,Deserialize,PartialEq,Eq)]
pub(crate) enum OwnerProfile{
    #[default]
    #[serde(rename="literal-v1")]
    Literal,
    #[serde(rename="wordpress-early-frontend-v1")]
    WordPressEarlyFrontend,
}

const WORDPRESS_PROFILE_OFFER_PREFIX:&[u8]=b"TNSWPE1:";
impl OwnerProfile{
    pub(crate) fn wordpress_offer(self)->Option<Vec<u8>>{
        if self!=Self::WordPressEarlyFrontend{return None}
        let mut out=WORDPRESS_PROFILE_OFFER_PREFIX.to_vec();
        out.extend_from_slice(wordpress_early_recipe_sha256().as_bytes());
        Some(out)
    }

    #[allow(dead_code)]
    pub(crate) fn accepts_offer(self,offer:&[u8])->bool{
        match self.wordpress_offer(){
            Some(expected)=>offer==expected,
            None=>!offer.starts_with(WORDPRESS_PROFILE_OFFER_PREFIX),
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Manifest{
    schema:u32,
    release_sha256:String,
    runtime_sha256:String,
    entrypoint:PathBuf,
    entrypoint_sha256:String,
    #[serde(default)]
    owner_profile:OwnerProfile,
    owner_recipe_sha256:Option<String>,
    #[serde(default)]
    dependencies:BTreeMap<PathBuf,String>,
}

fn invalid()->io::Error{io::Error::other("invalid administrator admission scope")}
fn valid_digest(s:&str)->bool{s.len()==64&&s.bytes().all(|b|matches!(b,b'0'..=b'9'|b'a'..=b'f'))}
// No tenant-supplied path participates. These three repository-owned
// components are the previously qualified experimental early recipe;
// hashing their bytes is a startup compatibility check, not execution.
pub(crate) fn wordpress_early_recipe_sha256()->String{
    let mut h=Sha256::new();
    field(&mut h,b"tensekai.wordpress.early.recipe.v1");
    for bytes in [
        include_bytes!("../engine/isekai-memory/retired-wordpress-adapter/src/Frontend.php").as_slice(),
        include_bytes!("../engine/isekai-memory/wordpress-early-bootstrap.php").as_slice(),
        include_bytes!("../engine/isekai-memory/wordpress-early-dispatch.php").as_slice(),
    ]{field(&mut h,bytes);}
    format!("{:x}",h.finalize())
}
fn relative(path:&Path)->bool{
    !path.as_os_str().is_empty()&&path.as_os_str().len()<=1024&&
        path.components().all(|p|matches!(p,Component::Normal(_)))&&path.to_str().is_some_and(|s|{
            !s.bytes().any(|b|b<32||b==127||b==b'\\')&&s.split('/').all(|p|!p.is_empty()&&p!="."&&p!="..")
        })
}

impl Manifest{
    pub(crate) fn parse(bytes:&str)->io::Result<Self>{
        if bytes.len()>MAX{return Err(invalid())}
        let m:Self=toml::from_str(bytes).map_err(|_|invalid())?;
        if m.schema!=1||!relative(&m.entrypoint)||m.entrypoint.extension().and_then(|v|v.to_str())!=Some("php")||
            !valid_digest(&m.release_sha256)||!valid_digest(&m.runtime_sha256)||!valid_digest(&m.entrypoint_sha256)||
            (m.owner_profile==OwnerProfile::WordPressEarlyFrontend&&m.entrypoint.file_name().and_then(|v|v.to_str())!=Some("index.php"))||
            m.dependencies.len()>64||
            m.dependencies.iter().any(|(p,d)|p==&m.entrypoint||!relative(p)||!valid_digest(d)){
            return Err(invalid())
        }
        let valid_recipe=match m.owner_profile{
            OwnerProfile::Literal=>m.owner_recipe_sha256.is_none(),
            OwnerProfile::WordPressEarlyFrontend=>
                m.owner_recipe_sha256.as_deref()==Some(wordpress_early_recipe_sha256().as_str()),
        };
        if !valid_recipe{return Err(invalid())}
        Ok(m)
    }
    pub(crate) fn owner_profile(&self)->OwnerProfile{self.owner_profile}

    pub(crate) fn entrypoint(&self)->&Path{&self.entrypoint}

    pub(crate) fn pins(&self)->impl Iterator<Item=(&Path,&str)>{
        std::iter::once((self.entrypoint.as_path(),self.entrypoint_sha256.as_str()))
            .chain(self.dependencies.iter().map(|(p,d)|(p.as_path(),d.as_str())))
    }

    pub(crate) fn entrypoint_digest(&self)->[u8;32]{
        let mut out=[0;32];
        for (i,value) in out.iter_mut().enumerate(){
            *value=u8::from_str_radix(&self.entrypoint_sha256[i*2..i*2+2],16).expect("validated source digest");
        }
        out
    }

    pub(crate) fn runtime_digest(&self)->&str{&self.runtime_sha256}

    pub(crate) fn verify_route<'a>(&self,public:&Path,urls:impl IntoIterator<Item=&'a str>)->io::Result<()>{
        if !relative(public){return Err(invalid())}
        if !urls.into_iter().any(|s|{
            // The WordPress classifier qualifies the root front controller only.
            // A same-named script mounted below a subdirectory remains Classic.
            if self.owner_profile==OwnerProfile::WordPressEarlyFrontend&&s!="/index.php"{return false}
            s.strip_prefix('/').is_some_and(|r|relative(Path::new(r))&&public.join(r)==self.entrypoint)
        }){return Err(invalid())}
        Ok(())
    }

    pub(crate) fn bind(&self,site:&SiteIdentity<'_>,launch:[u8;32])->[u8;32]{
        let mut h=Sha256::new();
        field(&mut h,b"tensekai.managed-scope.v1");
        field(&mut h,&launch);
        field(&mut h,&site.uid.to_be_bytes());
        field(&mut h,&site.gid.to_be_bytes());
        field(&mut h,site.root.as_os_str().as_encoded_bytes());
        field(&mut h,site.revision.as_os_str().as_encoded_bytes());
        field(&mut h,site.config_sha256.as_bytes());
        field(&mut h,site.php_version.as_bytes());
        field(&mut h,site.ini_sha256.as_bytes());
        field(&mut h,site.extensions.as_bytes());
        field(&mut h,&(site.hosts.len() as u64).to_be_bytes());
        for name in site.hosts{field(&mut h,name.as_bytes());}
        if self.owner_profile==OwnerProfile::WordPressEarlyFrontend{
            field(&mut h,b"tensekai.owner-profile.wordpress-early-frontend-v1");
            field(&mut h,self.owner_recipe_sha256.as_deref().expect("validated owner recipe").as_bytes());
        }
        field(&mut h,self.release_sha256.as_bytes());
        field(&mut h,self.runtime_sha256.as_bytes());
        field(&mut h,self.entrypoint.as_os_str().as_encoded_bytes());
        field(&mut h,self.entrypoint_sha256.as_bytes());
        field(&mut h,&(self.dependencies.len() as u64).to_be_bytes());
        for (p,d) in &self.dependencies{field(&mut h,p.as_os_str().as_encoded_bytes());field(&mut h,d.as_bytes());}
        h.finalize().into()
    }
}
fn field(h:&mut Sha256,b:&[u8]){
    h.update((b.len() as u64).to_be_bytes());h.update(b);
}

pub(crate) struct SiteIdentity<'a>{
    pub(crate) uid:u32,
    pub(crate) gid:u32,
    pub(crate) root:&'a Path,
    pub(crate) revision:&'a Path,
    pub(crate) config_sha256:&'a str,
    pub(crate) php_version:&'a str,
    pub(crate) ini_sha256:&'a str,
    pub(crate) extensions:&'a str,
    pub(crate) hosts:&'a [String],
}

#[cfg(test)]
mod tests{
    use super::*;
    fn manifest()->String{
        let d="a".repeat(64);
        format!("schema=1\nrelease_sha256='{d}'\nruntime_sha256='{d}'\nentrypoint='public/index.php'\nentrypoint_sha256='{d}'\n[dependencies]\n'lib.php'='{d}'\n")
    }
    #[test]
    fn scope_binds_release_and_never_extends_the_configured_route(){
        let m=Manifest::parse(&manifest()).unwrap();
        assert!(m.verify_route(Path::new("public"),["/index.php"]).is_ok());
        assert!(m.verify_route(Path::new("elsewhere"),["/index.php"]).is_err());
        assert!(m.verify_route(Path::new("public"),["/a/../index.php"]).is_err());
        assert!(Manifest::parse(&manifest().replace("lib.php","../lib.php")).is_err());
        assert!(Manifest::parse(&manifest().replace("lib.php","public/index.php")).is_err());
        let hosts=vec!["a.test".into()];
        let mut s=SiteIdentity{uid:1001,gid:1001,root:Path::new("/sites/a"),revision:Path::new("/revisions/a.toml"),
          config_sha256:"cfg",php_version:"8.5.13",ini_sha256:"ini",extensions:"ext",hosts:&hosts};
        let before=m.bind(&s,[1;32]);
        assert_eq!(before,m.bind(&s,[1;32]));
        assert_ne!(before,m.bind(&s,[2;32]));
        let deps=Manifest::parse(&manifest().replace("lib.php","lib2.php")).unwrap();
        assert_ne!(before,deps.bind(&s,[1;32]));
        s.ini_sha256="ini2";assert_ne!(before,m.bind(&s,[1;32]));s.ini_sha256="ini";
        s.uid=1002;assert_ne!(before,m.bind(&s,[1;32]));s.uid=1001;
        s.revision=Path::new("/revisions/b.toml");assert_ne!(before,m.bind(&s,[1;32]));
    }

    #[test]
    fn explicit_wordpress_profile_is_bound_and_not_a_path(){
        let implicit=Manifest::parse(&manifest()).unwrap();
        let with=|profile:&str|manifest().replace("[dependencies]",&format!("owner_profile='{profile}'\n[dependencies]"));
        let unpinned=with("wordpress-early-frontend-v1");
        assert!(Manifest::parse(&unpinned).is_err());
        let recipe=wordpress_early_recipe_sha256();
        let pinned=unpinned.replace("[dependencies]",&format!("owner_recipe_sha256='{recipe}'\n[dependencies]"));
        assert!(Manifest::parse(&pinned.replace(&recipe,&"0".repeat(64))).is_err());
        assert!(Manifest::parse(&pinned.replace("wordpress-early-frontend-v1","literal-v1")).is_err());
        let typed=Manifest::parse(&pinned).unwrap();
        assert_eq!(implicit.owner_profile(),OwnerProfile::Literal);
        assert_eq!(typed.owner_profile(),OwnerProfile::WordPressEarlyFrontend);
        assert!(typed.verify_route(Path::new("public"),["/wp-login.php","/index.php"]).is_ok());
        let nested=Manifest::parse(&pinned.replace("public/index.php","public/blog/index.php")).unwrap();
        assert!(nested.verify_route(Path::new("public"),["/blog/index.php","/index.php"]).is_err());
        assert!(nested.verify_route(Path::new("public/blog"),["/index.php"]).is_ok());
        let literal_nested=Manifest::parse(&manifest().replace("public/index.php","public/blog/index.php")).unwrap();
        assert!(literal_nested.verify_route(Path::new("public"),["/blog/index.php"]).is_ok());
        assert!(Manifest::parse(&with("./wp-load.php")).is_err());
        assert!(Manifest::parse(&with("wordpress-early-frontend-v2")).is_err());
        assert!(Manifest::parse(&pinned.replace("public/index.php","public/wp-login.php")).is_err());
        let hosts=vec!["example.invalid".into()];
        let identity=SiteIdentity{uid:1001,gid:1001,root:Path::new("/site"),revision:Path::new("/rev"),
            config_sha256:"cfg",php_version:"8.5.13",ini_sha256:"ini",extensions:"ext",hosts:&hosts};
        assert_ne!(implicit.bind(&identity,[7;32]),typed.bind(&identity,[7;32]));
        assert_eq!(implicit.bind(&identity,[7;32]),Manifest::parse(&with("literal-v1")).unwrap().bind(&identity,[7;32]));
    }

    #[test]
    fn wordpress_offer_is_only_exact_recipe_token_not_php_plan(){
        let wp=OwnerProfile::WordPressEarlyFrontend;
        let literal=OwnerProfile::Literal;
        let offer=wp.wordpress_offer().unwrap();
        assert!(wp.accepts_offer(&offer));
        assert!(!literal.accepts_offer(&offer));
        assert!(!wp.accepts_offer(br#"{"schema":1,"shape":"combined-candidate","state":true}"#));
        let mut altered=offer;
        altered[WORDPRESS_PROFILE_OFFER_PREFIX.len()]^=1;
        assert!(!wp.accepts_offer(&altered));
    }
}
