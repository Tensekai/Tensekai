//! PHP-independent experimental dispatcher. No PHP headers, Zend or build.rs.
#[allow(dead_code)]
#[path = "../../src/handoff.rs"]
mod handoff;
mod supervisor;
#[path="../../src/deployment_scope.rs"]
mod admission_scope;
#[path="../../src/managed_scope_wire.rs"]
mod managed_scope_wire;
#[path="../../src/managed_plan_wire.rs"]
mod managed_plan_wire;
// Shared readiness validator, built and tested with the actual supervisor;
// not wired to a production owner or exposed to a request path.
#[allow(dead_code)]
#[path="../../src/fixture_readiness.rs"]
mod fixture_readiness;
// Process-manager foundation; executor/control plane wired in subsequent batches.
#[allow(dead_code)]
mod process_manager;
#[allow(dead_code)]
mod process_events;
#[allow(dead_code)]
mod process_logs;
#[allow(dead_code)]
mod process_executor;
#[allow(dead_code)]
mod managed_process;
#[allow(dead_code)]
mod process_intent;
mod process_fleet;
mod process_control;
mod process_owner;
mod process_health;
mod process_alerts;
mod installer;
mod audit;
mod acme_http01;
mod acme_client;
mod acme_policy;
mod tls_failover;
mod tls_notifications;
mod http_ingress;
mod php_ini_migration;
#[path="../../src/ini_portable.rs"]
mod ini_portable;
mod cgroup;
mod observer;
#[path="../../src/observer_scope.rs"]
mod observer_scope;
mod immutable_release;
mod source_deploy;
#[allow(dead_code)]
#[path="../../src/routing.rs"]
mod routing;
#[allow(dead_code)]
#[path="../../src/madosho_rules.rs"]
mod madosho_rules;
#[allow(dead_code)]
#[path="../../src/http_cache.rs"]
mod http_cache;
mod madosho_rules_state;
#[allow(dead_code)]
#[path="../../src/download_registry.rs"]
mod download_registry;
#[allow(dead_code)]
#[path="../../src/download_wire.rs"]
mod download_wire;
#[allow(dead_code)]
mod download_broker;
#[allow(dead_code)]
mod quic_routes;
#[allow(dead_code)]
#[path="../../src/quic_datagram.rs"]
mod quic_datagram;
#[allow(dead_code)]
#[path="../../src/quic_identity.rs"]
mod quic_identity;
#[allow(dead_code)]
mod quic_relay;
mod kamisho;
use std::net::SocketAddr;
fn audited(command:&'static str,args:&[String],run:fn(&[String])->Result<(),Box<dyn std::error::Error>>)->Result<(),Box<dyn std::error::Error>>{
    let mut resolved=args.to_vec();
    if let Some(first)=resolved.first_mut(){
        *first=kamisho::resolve(std::path::Path::new(first)).to_string_lossy().into_owned();
    }
    let args=&resolved;
    let enabled=args.first().is_some_and(|path|supervisor::audit_enabled(std::path::Path::new(path)));
    let result=run(args);
    if enabled{audit::management(command,result.is_ok());}
    result
}
fn main()->Result<(),Box<dyn std::error::Error>>{
    let args:Vec<String>=std::env::args().collect();
    if args.len()==4&&args[1]=="systemd-host"&&args[2]=="--config"{
        return supervisor::serve_systemd(&kamisho::resolve(std::path::Path::new(&args[3])))
    }
    if args.get(1).map(String::as_str)==Some("installer"){
        return installer::cli(&args[2..])
    }
    if args.get(1).map(String::as_str)==Some("process"){
        return process_control::cli(&args[2..])
    }
    if args.get(1).map(String::as_str)==Some("tls-challenge-serve"){
        return acme_http01::run(&args[2..])
    }
    if args.get(1).map(String::as_str)==Some("tls-notify"){
        return audited("tls-notify",&args[2..],supervisor::notify_tls)
    }
    if args.get(1).map(String::as_str)==Some("tls-failover-all"){
        return audited("tls-failover-all",&args[2..],supervisor::failover_all_tls)
    }
    if args.get(1).map(String::as_str)==Some("tls-failover"){
        return audited("tls-failover",&args[2..],supervisor::failover_tls)
    }
    if args.get(1).map(String::as_str)==Some("tls-renew-all"){
        return audited("tls-renew-all",&args[2..],supervisor::renew_all_tls)
    }
    if args.get(1).map(String::as_str)==Some("tls-issue"){
        return audited("tls-issue",&args[2..],supervisor::issue_tls)
    }
    if args.get(1).map(String::as_str)==Some("tls-reconcile"){
        return audited("tls-reconcile",&args[2..],supervisor::reconcile_tls)
    }
    if args.get(1).map(String::as_str)==Some("tls-rotate"){
        return audited("tls-rotate",&args[2..],supervisor::rotate_tls)
    }
    if args.get(1).map(String::as_str)==Some("runtime-list"){
        return audited("runtime-list",&args[2..],supervisor::list_runtimes)
    }
    if args.get(1).map(String::as_str)==Some("runtime-install"){
        return audited("runtime-install",&args[2..],supervisor::install_runtime_package)
    }
    if args.get(1).map(String::as_str)==Some("runtime-package-check"){
        return supervisor::check_runtime_package(&args[2..])
    }
    if args.get(1).map(String::as_str)==Some("php-config-approve"){
        return audited("php-config-approve",&args[2..],supervisor::approve_php_revision)
    }
    if args.get(1).map(String::as_str)==Some("php-config-stage"){
        return audited("php-config-stage",&args[2..],supervisor::stage_php_revision)
    }
    if args.get(1).map(String::as_str)==Some("php-config-capture"){
        return php_ini_migration::capture_run(&args[2..])
    }
    if args.get(1).map(String::as_str)==Some("php-config-plan"){
        return php_ini_migration::run(&args[2..])
    }
    if args.get(1).map(String::as_str)==Some("extension-install"){
        return audited("extension-install",&args[2..],supervisor::install_extension_package)
    }
    if args.get(1).map(String::as_str)==Some("extension-import"){
        return audited("extension-import",&args[2..],supervisor::import_extension)
    }
    if args.len()==3&&args[1]=="--config"{
        return supervisor::serve(&kamisho::resolve(std::path::Path::new(&args[2])))
    }
    if args.len()<4||args[1]!="handoff-dispatch"{
        return Err("usage: tensekai-kami --config PATH | handoff-dispatch LOOPBACK:PORT HOST=FD ...".into())
    }
    let listen=args[2].parse::<SocketAddr>()?;
    let routes=handoff::routes(&args[3..])?;
    tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build()?.block_on(handoff::dispatch(listen,routes))?;
    Ok(())
}
