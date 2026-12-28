# Third-party notices and v0.3.0 distribution erratum

The original Tensekai source is MIT licensed. PHP, Zend Engine and other incorporated components retain their own applicable licenses and copyright notices. No endorsement by their publishers is implied.

**Published artifact audit:** [CI 52311776552](https://github.com/Tensekai/Tensekai/actions/runs/52311776552) verified the original signed release checksums and inspected the archive, Debian/RPM/Arch, AppImage and six Docker images without installing them. All contain PHP and Tensekai notices; no separate Zend notice was present. For PHP 8.1–8.5 the upstream Zend Engine License was separate; PHP 8.6.1 uses a combined BSD-3-Clause notice. The original v0.3.0 tag and signed bytes are unchanged. This erratum supplies the exact PHP and Zend upstream texts while a separately versioned corrected distribution is prepared. It does not certify complete third-party compliance.

| Embedded PHP | Original PHP license | Original Zend license |
| --- | --- | --- |
| 8.1.34 | [Exact upstream text](../licenses/upstream/php-8.1.34/LICENSE) | [Exact upstream text](../licenses/upstream/php-8.1.34/ZEND-LICENSE) |
| 8.2.37 | [Exact upstream text](../licenses/upstream/php-8.2.37/LICENSE) | [Exact upstream text](../licenses/upstream/php-8.2.37/ZEND-LICENSE) |
| 8.3.38 | [Exact upstream text](../licenses/upstream/php-8.3.38/LICENSE) | [Exact upstream text](../licenses/upstream/php-8.3.38/ZEND-LICENSE) |
| 8.4.29 | [Exact upstream text](../licenses/upstream/php-8.4.29/LICENSE) | [Exact upstream text](../licenses/upstream/php-8.4.29/ZEND-LICENSE) |
| 8.5.14 | [Exact upstream text](../licenses/upstream/php-8.5.14/LICENSE) | [Exact upstream text](../licenses/upstream/php-8.5.14/ZEND-LICENSE) |
| 8.6.1 | [Exact upstream text](../licenses/upstream/php-8.6.1/LICENSE) | Included in combined license |

Source references: [PHP release source tags](https://github.com/php/php-src/tags), [PHP licensing policy and subsequent license options](https://www.php.net/license/). These are original upstream notices from the indicated tags; see the official policy for use under subsequent license versions. Other incorporated dependencies must retain their own notices; that inventory remains in progress.

This product includes PHP software, freely available from <http://www.php.net/software/>.

This product includes the Zend Engine, freely available at http://www.zend.com.

The Zend Engine is freely available at http://www.zend.com.

## Rust dependency review

[CI 52314845008](https://github.com/Tensekai/Tensekai/actions/runs/52314845008) inventories 286 resolved source packages from the frozen runtime and Kami locks. This is a conservative Cargo dependency resolution, not a binary linkage attestation. Five registry crates lacked notice files at the package root. Their downloaded crate checksums were checked against the frozen lock, and their exact VCS revision's upstream notice files are preserved in [the supplemental notices](../licenses/rust-upstream/sources.json). The collected full inventory must be incorporated into and verified in the corrected distributions; system libraries, embedded extensions and frontend dependencies also remain separate review scopes.

## Correction candidate — distribution revision 2 (not yet published)

The notice-only revision preserves the frozen runtime, CLI, service and original installed payload. It adds the recovered Zend and Rust source notices and the exact upstream PHP source-notice inventory for the six supported release versions (verified official source tags in [CI 52325642498](https://github.com/Tensekai/Tensekai/actions/runs/52325642498)). The PHP inventory collects upstream notice files outside test fixtures; inline copyrights and linkage require separate review. The source inventory is not a legal certification.

* [Archive and Debian correction candidate](https://github.com/Tensekai/Tensekai/actions/runs/52326187075).
* [RPM and Arch original payload equality and actual install/upgrade](https://github.com/Tensekai/Tensekai/actions/runs/52326187051).
* [APT correction install/upgrade](https://github.com/Tensekai/Tensekai/actions/runs/52327017143), [signed DNF/pacman repositories](https://github.com/Tensekai/Tensekai/actions/runs/52327017181), [AppImage correction](https://github.com/Tensekai/Tensekai/actions/runs/52327016714).

Original v0.3.0 release checksums and tags are not overwritten. The distribution revision is staged separately; the runtime source and embedded PHP versions are unchanged. Website browser dependency notices are generated from the modules actually rendered into client chunks, not from all build dependencies.
