//! Offline policy gate for Tensei admission. Not wired to an HTTP dispatcher.
//!
//! The future owner-side caller resolves the canonical script and supplies
//! generation, runtime and dependency fingerprints from trusted deployment
//! state. This module does not construct a neutral plan or authorize code
//! evaluation. Its decision is valid only before the handler is dispatched.

use std::{num::NonZeroU64, path::Path};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct Scope<'a> {
    application: NonZeroU64,
    canonical_entrypoint: &'a Path,
    generation: NonZeroU64,
    runtime: [u8; 32],
    dependencies: [u8; 32],
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Evidence<'a> {
    Unobserved,
    LegacyResident,
    LifecycleObserved(&'a Scope<'a>),
}

#[derive(Debug, Eq, PartialEq)]
enum Decision {
    Classic,
    // Eligibility is not dispatch. The owner must still hold the current
    // generation and qualified snapshot when it actually executes.
    EligibleTensei,
}

fn select_before_dispatch(
    current: Option<&Scope<'_>>,
    evidence: Evidence<'_>,
    qualified_tensei_scope: Option<&Scope<'_>>,
    force_classic: bool,
) -> Decision {
    if force_classic {
        return Decision::Classic;
    }
    match (current, evidence, qualified_tensei_scope) {
        (Some(current), Evidence::LifecycleObserved(observed), Some(qualified))
            if current.canonical_entrypoint.is_absolute()
                && current == observed
                && current == qualified =>
        {
            Decision::EligibleTensei
        }
        _ => Decision::Classic,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn id(n: u64) -> NonZeroU64 {
        NonZeroU64::new(n).unwrap()
    }

    fn scope() -> Scope<'static> {
        Scope {
            application: id(1),
            canonical_entrypoint: Path::new("/srv/app/public/index.php"),
            generation: id(1),
            runtime: [7; 32],
            dependencies: [8; 32],
        }
    }

    #[test]
    fn admission_needs_both_matching_proofs() {
        let exact = scope();
        let current = Some(&exact);
        let proof = Evidence::LifecycleObserved(&exact);
        for evidence in [Evidence::Unobserved, Evidence::LegacyResident] {
            assert_eq!(select_before_dispatch(current, evidence, current, false), Decision::Classic);
        }
        assert_eq!(select_before_dispatch(current, proof, None, false), Decision::Classic);
        assert_eq!(select_before_dispatch(None, proof, current, false), Decision::Classic);
        assert_eq!(select_before_dispatch(current, proof, current, true), Decision::Classic);
        assert_eq!(select_before_dispatch(current, proof, current, false), Decision::EligibleTensei);
    }

    #[test]
    fn any_scope_change_invalidates_either_proof() {
        let exact = scope();
        let changes = [
            Scope { application: id(2), ..exact },
            Scope { canonical_entrypoint: Path::new("/srv/app/public/other.php"), ..exact },
            Scope { generation: id(2), ..exact },
            Scope { runtime: [9; 32], ..exact },
            Scope { dependencies: [10; 32], ..exact },
        ];
        for changed in changes {
            let current = Some(&exact);
            assert_eq!(select_before_dispatch(current, Evidence::LifecycleObserved(&changed), current, false), Decision::Classic);
            assert_eq!(select_before_dispatch(current, Evidence::LifecycleObserved(&exact), Some(&changed), false), Decision::Classic);
        }
    }

    #[test]
    fn relative_script_is_never_an_owner_identity() {
        let relative = Scope { canonical_entrypoint: Path::new("public/index.php"), ..scope() };
        assert_eq!(select_before_dispatch(Some(&relative), Evidence::LifecycleObserved(&relative), Some(&relative), false), Decision::Classic);
    }
}
