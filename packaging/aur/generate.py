#!/usr/bin/env python3
"""Generate a binary AUR recipe from an exact already-qualified Arch payload.
The release URL is deliberately for the eventual immutable distribution revision.
Do not submit the recipe until that asset is published and verified."""
import hashlib,pathlib,re,shutil,subprocess,sys
asset=pathlib.Path(sys.argv[1]).resolve();out=pathlib.Path(sys.argv[2]).resolve()
revision=sys.argv[3];assert revision in ("1","2")
assert asset.name==f"tensekai-0.3.0-{revision}-x86_64.pkg.tar.zst"
out.mkdir(parents=True,exist_ok=True)
sha=hashlib.sha256(asset.read_bytes()).hexdigest()
tag="v0.3.0" if revision=="1" else "dist-v0.3.0-r2"
install=subprocess.check_output(["tar","--zstd","-xOf",str(asset),".INSTALL"],text=True)
# Match the package's actual name in the protected lifecycle owner tests.
def owner_cleanup(text):
    text=text.replace('[ "$owner" = tensekai ]','[ "$owner" = tensekai-bin ]')
    text=text.replace(' = tensekai ]; then',' = tensekai-bin ]; then')
    return text
install=owner_cleanup(install)
assert 'tensekai-bin' in install
(out/"tensekai-bin.install").write_text(install)
(out/"PKGBUILD").write_text(f"""# Maintainer: Tensekai maintainers <info@tensekai.dev>
pkgname=tensekai-bin
pkgver=0.3.0
pkgrel={revision}
pkgdesc='Tensekai Rust-native web server with embedded PHP (prebuilt Linux x86_64)'
arch=('x86_64')
url='https://tensekai.dev'
license=('MIT' 'PHP-3.01' 'LicenseRef-Zend-2.00')
depends=('systemd' 'coreutils' 'shadow' 'inetutils' 'gcc-libs' 'openssl' 'curl' 'libxml2' 'oniguruma' 'icu' 'postgresql-libs' 'libzip' 'libjpeg-turbo' 'libpng' 'freetype2' 'libsodium' 'sqlite')
provides=("tensekai=$pkgver")
conflicts=('tensekai')
options=('!strip' '!debug')
install=tensekai-bin.install
_asset='{asset.name}'
source=("https://github.com/Tensekai/Tensekai/releases/download/{tag}/$_asset")
noextract=("$_asset")
sha256sums=('{sha}')
package() {{
    bsdtar -xf "$srcdir/$_asset" -C "$pkgdir" usr
    for hook in "$pkgdir"/usr/share/libalpm/hooks/tensekai-*.hook; do
        sed -i 's/^Target = tensekai$/Target = tensekai-bin/' "$hook"
    done
    # Preserve the original preflight and update only the package owner name.
    sed -i -e 's/\[ "$owner" = tensekai \]/[ "$owner" = tensekai-bin ]/g' \\
        -e 's/ = tensekai \]; then/ = tensekai-bin ]; then/g' \\
        "$pkgdir/usr/lib/tensekai/package-preflight"
}}
""")
# Keep input available for the disposable CI build, never for AUR git push.
shutil.copy2(asset,out/asset.name)
print("AUR_RECIPE_GENERATED",revision,sha)
