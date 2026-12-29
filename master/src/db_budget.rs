//! Supervisor-side capacity accounting for the managed database experiment.
//! Protected operator policy and conservative per-generation capacity.
//! Every active or draining child has its full physical reservation.
use std::{io, net::SocketAddr, path::PathBuf};
use serde::Deserialize;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Capacity {
    pub mysql: u32,
    pub postgres: u32,
}
#[derive(Clone, Copy, Debug)]
pub(crate) struct Reservation {
    pub per_generation: Capacity,
    pub overlapping_generations: bool,
}
fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, "database capacity reservation exceeds operator policy")
}
impl Capacity {
    fn checked_add(self, rhs: Self) -> io::Result<Self> {
        Ok(Self {
            mysql: self.mysql.checked_add(rhs.mysql).ok_or_else(invalid)?,
            postgres: self.postgres.checked_add(rhs.postgres).ok_or_else(invalid)?,
        })
    }
    fn fits(self, budget: Self) -> bool {
        self.mysql <= budget.mysql && self.postgres <= budget.postgres
    }
}
/// Conservative admission calculation: the supervisor reserves the full
/// complement of both generations before spawning either one, not when a
/// request acquires a connection. No credential material is needed here.
/// Caller must account for all children which can coexist, old and new.
pub(crate) fn reserve(budget: Capacity, sites: &[Reservation]) -> io::Result<Capacity> {
    let mut used = Capacity::default();
    for site in sites {
        let cap = site.per_generation;
        // Match currently qualified dynamic registry maximum, without a 64-connection cap.
        if cap.mysql > 256 || cap.postgres > 256 {
            return Err(invalid());
        }
        let reservation = if site.overlapping_generations {
            cap.checked_add(cap)?
        } else {
            cap
        };
        used = used.checked_add(reservation)?;
        if !used.fits(budget) {
            return Err(invalid());
        }
    }
    Ok(used)
}

// Typed administrator policy for one approved local instance per engine.
// Neither per-user credentials nor application-provided destinations belong
// here. The public-key path is administrator configuration, not tenant input.
#[derive(Deserialize, Debug)]
#[serde(deny_unknown_fields)]
pub(crate) struct LocalMysql {
    pub upstream: SocketAddr,
    pub physical_limit: u32,
    pub rsa_public_key: PathBuf,
}
#[derive(Deserialize, Debug)]
#[serde(deny_unknown_fields)]
pub(crate) struct LocalPostgres {
    pub upstream: SocketAddr,
    pub physical_limit: u32,
}
#[derive(Deserialize, Debug)]
#[serde(deny_unknown_fields)]
pub(crate) struct OperatorPolicy {
    pub mysql: Option<LocalMysql>,
    pub postgres: Option<LocalPostgres>,
}
fn approved_local(address: SocketAddr) -> bool {
    address.port() != 0 && matches!(address.ip().to_string().as_str(), "127.0.0.1" | "::1")
}
impl OperatorPolicy {
    /// Validate the typed endpoints and the complete active+draining budget
    /// before any worker receives an allocation. The launcher must validate
    /// public-key file ownership/content separately before enabling a child.
    pub(crate) fn plan(&self, sites: &[Reservation]) -> io::Result<Capacity> {
        if let Some(m) = &self.mysql {
            if !approved_local(m.upstream) || m.physical_limit == 0 || m.physical_limit > 256 || m.rsa_public_key.as_os_str().is_empty() {
                return Err(invalid());
            }
        }
        if let Some(p) = &self.postgres {
            if !approved_local(p.upstream) || p.physical_limit == 0 || p.physical_limit > 256 {
                return Err(invalid());
            }
        }
        reserve(Capacity {
            mysql: self.mysql.as_ref().map_or(0, |x| x.physical_limit),
            postgres: self.postgres.as_ref().map_or(0, |x| x.physical_limit),
        }, sites)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn c(mysql: u32, postgres: u32) -> Capacity { Capacity { mysql, postgres } }
    fn r(mysql: u32, postgres: u32, overlapping_generations: bool) -> Reservation {
        Reservation { per_generation: c(mysql, postgres), overlapping_generations }
    }
    #[test]
    fn reserves_active_and_draining_generations() {
        assert_eq!(reserve(c(12,12), &[r(4,2,true), r(4,8,false)]).unwrap(), c(12,12));
        assert!(reserve(c(11,12), &[r(4,2,true), r(4,8,false)]).is_err());
        assert!(reserve(c(12,11), &[r(4,2,true), r(4,8,false)]).is_err());
    }
    #[test]
    fn permits_actual_mysql_default_on_one_nonoverlapping_child(){
        assert_eq!(reserve(c(151,100), &[r(151,100,false)]).unwrap(),c(151,100));
        assert!(reserve(c(151,100), &[r(151,100,true)]).is_err());
        assert_eq!(reserve(c(151,100), &[r(50,30,true),r(51,40,false)]).unwrap(),c(151,100));
    }
    #[test]
    fn engine_limits_are_independent() {
        assert!(reserve(c(0,100), &[r(1,0,false)]).is_err());
        assert!(reserve(c(100,0), &[r(0,1,false)]).is_err());
        assert_eq!(reserve(c(0,16), &[r(0,8,true)]).unwrap(),c(0,16));
    }
    #[test]
    fn disabled_and_empty_are_zero() {
        assert_eq!(reserve(c(0,0), &[]).unwrap(), c(0,0));
        assert_eq!(reserve(c(0,0), &[r(0,0,true)]).unwrap(), c(0,0));
    }
    #[test]
    fn runtime_limits_cannot_be_bypassed_by_large_operator_budget() {
        assert!(reserve(c(u32::MAX,u32::MAX), &[r(257,0,false)]).is_err());
        assert!(reserve(c(u32::MAX,u32::MAX), &[r(0,257,true)]).is_err());
        assert_eq!(reserve(c(128,128), &[r(64,64,true)]).unwrap(),c(128,128));
    }
    #[test]
    fn many_sites_share_the_same_budget() {
        let sites = vec![r(1,2,true);64];
        assert_eq!(reserve(c(128,256),&sites).unwrap(),c(128,256));
        assert!(reserve(c(127,256),&sites).is_err());
        assert!(reserve(c(128,255),&sites).is_err());
    }

    #[test]
    fn typed_policy_rejects_unconfigured_engine_and_oversubscription() {
        let policy: OperatorPolicy = toml::from_str(
            "[postgres]\nupstream='127.0.0.1:15432'\nphysical_limit=8"
        ).unwrap();
        assert_eq!(policy.plan(&[r(0,4,true)]).unwrap(),c(0,8));
        assert!(policy.plan(&[r(1,0,false)]).is_err());
        assert!(policy.plan(&[r(0,5,true)]).is_err());
    }
    #[test]
    fn typed_policy_refuses_nonlocal_or_invalid_endpoints() {
        for address in ["192.0.2.1:3306", "127.0.0.1:0", "0.0.0.0:3306"] {
            let policy: OperatorPolicy = toml::from_str(&format!(
                "[mysql]\nupstream='{address}'\nphysical_limit=8\nrsa_public_key='/fixture/public.pem'"
            )).unwrap();
            assert!(policy.plan(&[r(1,0,false)]).is_err());
        }
        let policy: OperatorPolicy = toml::from_str(
            "[mysql]\nupstream='127.0.0.1:13306'\nphysical_limit=8\nrsa_public_key='/fixture/public.pem'"
        ).unwrap();
        assert_eq!(policy.plan(&[r(4,0,true)]).unwrap(),c(8,0));
    }
    #[test]
    fn typed_policy_has_no_per_application_credentials() {
        assert!(toml::from_str::<OperatorPolicy>(
            "[postgres]\nupstream='127.0.0.1:15432'\nphysical_limit=8\npassword='fixture'"
        ).is_err());
        assert!(toml::from_str::<Capacity>("mysql=4\npostgres=4\nuser='fixture'").is_err());
    }
}
