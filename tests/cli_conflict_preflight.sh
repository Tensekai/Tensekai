#!/bin/bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
check="$root/deployment/check-cli-conflicts.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/clean" "$tmp/occupied"
PATH="$tmp/clean" /bin/bash "$check"
assert_conflict() {
    local output
    if output="$(PATH="$1" /bin/bash "$check" 2>&1)"; then
        printf '%s\n' 'Expected collision rejection' >&2
        exit 1
    fi
    [[ "$output" == *"CLI name occupied:"* ]]
}
printf 'other tool\n' > "$tmp/occupied/tensekai"
assert_conflict "$tmp/clean:$tmp/occupied"
[[ "$(cat "$tmp/occupied/tensekai")" == 'other tool' ]]
rm "$tmp/occupied/tensekai"
ln -s "$tmp/missing" "$tmp/occupied/tensekai"
assert_conflict "$tmp/occupied:$tmp/clean"
[[ -L "$tmp/occupied/tensekai" ]]
rm "$tmp/occupied/tensekai"
ln -s "$tmp/missing" "$tmp/occupied/tensekai-master"
# Old unused command is no longer a public installation destination.
PATH="$tmp/occupied:$tmp/clean" /bin/bash "$check"
[[ -L "$tmp/occupied/tensekai-master" ]]
rm "$tmp/occupied/tensekai-master"
mkdir "$tmp/occupied/tensekai"
assert_conflict "$tmp/occupied"
rmdir "$tmp/occupied/tensekai"
(
    cd "$tmp/occupied"
    printf 'local tool\n' > tensekai
    assert_conflict "$tmp/clean:"
    rm tensekai
)
if /bin/bash "$check" unexpected; then exit 1; fi
for name in legacy-preview-tool unrelated-runtime tensekai-server; do
    printf 'unrelated tool\n' > "$tmp/occupied/$name"
    PATH="$tmp/occupied:$tmp/clean" /bin/bash "$check"
    rm "$tmp/occupied/$name"
done
printf '%s\n' 'TENSEKAI_CLI_CONFLICT_PREFLIGHT_OK'
