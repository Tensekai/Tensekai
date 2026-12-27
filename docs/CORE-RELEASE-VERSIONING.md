# Core version and package distribution

One explicit core Git tag is the version authority. Use `vMAJOR.MINOR.PATCH` for stable and `vMAJOR.MINOR.PATCH-rc.N` for preview. Do not reuse an existing release tag for changed core bytes. Stable and preview repositories are separate. `scripts/core-release-version.py` maps the tag to the native version ordering, including the packaging revision; the test runs actual APT/pacman/RPM comparisons, not an approximation.

| Tag | Debian | RPM version-release | pacman | OCI core tag |
|---|---|---|---|---|
| v0.3.0-rc.3 | 0.3.0~rc3-1 | 0.3.0~rc3-1 | 0.3.0rc3-1 | 0.3.0-rc.3 |
| v0.3.0 | 0.3.0-1 | 0.3.0-1 | 0.3.0-1 | 0.3.0 |

The example versions do not create or designate an official release. A package-only correction increments the packaging revision while the exact core source remains pinned. The stable package always sorts after a preview of that version; only stable releases may move a stable OCI alias. Bind immutable OCI image tags to both core version and PHP runtime version. PHP minor/patch satellite packages have independent versioning and their own signed verification and compatibility pipeline.

Build only from the exact qualified source and native distribution ABI. Release packages must carry the verified manifest and preserve its binary hashes, and their repository indexes must be signed with the controlled release key. The ephemeral CI repository key is only for disposable test qualification. Do not publish engineering-only binaries, use arbitrary package versions, or publish a Git tag as proof that a security/performance gate passed. Public distribution and signing key custody are separate final-release steps.

For later core updates an operator who configured a verified package source can use normal APT, DNF, or pacman updates. The package lifecycle preserves application files and administrator configuration, creates defaults when absent, and does not enable the service automatically. See the [installer manual](manual/installer.md) and final qualified platform list.
