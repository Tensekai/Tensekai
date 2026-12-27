#!/usr/bin/env bash
# Build one portable, local-only AppImage from an independently verified native release.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $# == 4 && "$(id -u)" != 0 && "$(uname -m)" == x86_64 ]]
release="$(realpath "$1")"; manifest="$2"; tool="$(realpath "$3")"; runtime="$(realpath "$4")"
[[ "$manifest" =~ ^[0-9a-f]{64}$ ]]
php_version="${TENSEKAI_APPIMAGE_PHP_VERSION:-8.5.14}"
[[ "$php_version" =~ ^8\.5\.[0-9]+$ ]]
test "$("$release/tensekai-runtime" --php-version)" = "$php_version"
"$release/tensekai-kami" installer check "$release" "$manifest" >/dev/null
mkdir -p dist
tmp="$(mktemp -d "$PWD/dist/.appimage.XXXXXXXX")"
trap 'rm -rf -- "$tmp"' EXIT
app="$tmp/Tensekai.AppDir"
mkdir -p "$app/usr/lib/tensekai" "$app/usr/lib/tensekai-libs" "$app/usr/share/licenses"
for f in tensekai-runtime php-cli php.ini release-manifest.json release-manifest.sha256; do cp -a "$release/$f" "$app/usr/lib/tensekai/"; done
cp -a "$release/licenses" "$app/usr/share/licenses/Tensekai"
cp -a packaging/appimage/AppRun "$app/AppRun"
chmod 0755 "$app/AppRun"
cp packaging/appimage/tensekai.desktop "$app/tensekai.desktop"
cp branding/tensekai-mark.png "$app/tensekai.png"
ln -s tensekai.png "$app/.DirIcon"
desktop-file-validate "$app/tensekai.desktop"
python3 - "$app" <<'PY'
import hashlib,json,pathlib,re,shutil,subprocess as sp,sys
app=pathlib.Path(sys.argv[1]);payload=app/'usr/lib/tensekai';dest=app/'usr/lib/tensekai-libs'
# glibc, loader and glibc-owned platform components remain on host.
platform=re.compile(r'^(?:ld-linux[^ ]+|lib(?:c|m|pthread|dl|rt|resolv|util|anl|nss_[a-z0-9_]+)\.so(?:\..*)?)$')
records={}
for binary in ('tensekai-runtime','php-cli'):
    raw=sp.check_output(['ldd',str(payload/binary)],text=True)
    assert 'not found' not in raw,raw
    for line in raw.splitlines():
        m=re.match(r'\s*(\S+)\s+=>\s+(/\S+)\s+\(',line)
        if not m:continue
        name,path=m.groups()
        if platform.fullmatch(name):continue
        src=pathlib.Path(path).resolve()
        assert re.fullmatch(r'[A-Za-z0-9_.+-]+',name) and src.is_file()
        digest=hashlib.sha256(src.read_bytes()).hexdigest()
        if name in records:
            assert records[name]['sha256']==digest;continue
        owner=sp.run(['dpkg-query','-S',str(src)],text=True,capture_output=True)
        if owner.returncode:
            owner=sp.run(['dpkg-query','-S',path],text=True,capture_output=True,check=True)
        package=owner.stdout.splitlines()[0].split(': ',1)[0]
        assert re.fullmatch(r'[a-z0-9.+-]+(?::[a-z0-9]+)?',package)
        copyright=pathlib.Path('/usr/share/doc')/package.split(':')[0]/'copyright'
        assert copyright.is_file(),(package,copyright)
        shutil.copyfile(src,dest/name)
        (dest/name).chmod(0o555)
        licenses=app/'usr/share/licenses'/package.replace(':','-')
        licenses.mkdir(exist_ok=True)
        shutil.copyfile(copyright,licenses/'copyright')
        records[name]={'sha256':digest,'package':package}
assert records
(app/'usr/share/licenses/bundled-libraries.json').write_text(json.dumps(records,indent=2,sort_keys=True)+'\n')
PY
for bin in tensekai-runtime php-cli; do
    ! LD_LIBRARY_PATH="$app/usr/lib/tensekai-libs" ldd "$app/usr/lib/tensekai/$bin" | grep 'not found'
done
dest="$PWD/dist/Tensekai-$php_version-x86_64.AppImage"
if [[ -n "${TENSEKAI_CORE_RELEASE_TAG:-}" ]]; then
    mapping="$(python3 scripts/core-release-version.py "$TENSEKAI_CORE_RELEASE_TAG" --php-version "$php_version")"
    filename="$(python3 -c 'import json,sys;print(json.load(sys.stdin)["appimage_filename"])' <<< "$mapping")"
    dest="$PWD/dist/$filename"
fi
[[ ! -e "$dest" && ! -L "$dest" ]]
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 "$tool" --runtime-file "$runtime" --no-appstream "$app" "$tmp/output.AppImage"
chmod 0755 "$tmp/output.AppImage"
ln "$tmp/output.AppImage" "$dest"
(cd dist; sha256sum "$(basename "$dest")" > "$(basename "$dest").sha256")
printf '%s\n' "$dest"
