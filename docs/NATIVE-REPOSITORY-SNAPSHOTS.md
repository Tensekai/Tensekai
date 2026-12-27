# Local immutable package repository snapshots

For qualified distribution artifacts, build repository snapshots on a trusted non-root release host. APT already has `scripts/package-apt-repository.sh`; RPM and pacman use `scripts/package-rpm-repository.sh` and `scripts/package-arch-repository.sh`, respectively.

Each builder takes an absolute new output directory, a full externally provisioned signing-key fingerprint and the corresponding Tensekai package files. APT additionally takes the suite. Pass ascending versions to the pacman builder. Each snapshot is assembled locally, signed, checked against the exported public key, and published to its new local destination atomically without overwrite. No builder accesses a remote registry, exports a private key or changes the user's package-manager configuration.

Use separate stable and preview indexes. A deployment system may publish an already verified snapshot and atomically change its channel pointer only after all artifacts are uploaded and verified. Clients must verify the repository key fingerprint through a trusted separate channel. Configure APT signed-by, DNF package and repository signature checks, and pacman package and database signature checks. Keep the previous snapshot available for rollback; production signing-key custody and hosting are separate release actions.

CI creates one disposable signing key in an unprivileged container, creates two immutable snapshots, then uses a separate disposable client to check that unsigned metadata is rejected and that ordinary package updates discover the newer snapshot while preserving user configuration/content. No production key or public repository is created by this test.
