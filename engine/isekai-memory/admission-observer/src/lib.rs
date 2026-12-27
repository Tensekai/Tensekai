#[allow(dead_code)]
#[path = "../../../../src/observer_scope.rs"]
mod observer_scope;
#[allow(dead_code)]
#[path = "../../../../src/deployment_scope.rs"]
mod deployment_scope;
#[path = "../../../../src/admission_watch.rs"]
pub mod admission_watch;

// Test the satellite's actual modules against their real cache without
// linking the PHP SDK. These are not a stub implementation of the fence.
#[cfg(test)]
#[allow(dead_code)]
#[path = "../../../../src/http_cache.rs"]
mod http_cache;
#[cfg(test)]
#[allow(dead_code)]
#[path = "../../../../src/routing.rs"]
mod routing;
#[cfg(test)]
#[path = "../../../../src/persistent_watch.rs"]
mod persistent_watch;
#[cfg(test)]
#[allow(dead_code)]
#[path = "../../../../src/deploy_control.rs"]
mod deploy_control;

#[cfg(test)]
#[allow(dead_code)]
#[path = "../../../../src/fixture_readiness.rs"]
mod fixture_readiness;
