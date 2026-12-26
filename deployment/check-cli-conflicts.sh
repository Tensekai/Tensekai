#!/bin/bash
# Read-only first-install preflight. A collision is never permission to replace
# a file. Upgrade ownership/identity verification belongs to the installer.
set -euo pipefail
if (($# != 0)); then
    printf '%s\n' 'Usage: check-cli-conflicts.sh (no arguments)' >&2
    exit 2
fi
declare -A seen=()
conflict=0
check_dir() {
    local dir="$1" name path
    [[ -n "$dir" ]] || dir=.
    for name in tensekai; do
        path="$dir/$name"
        if [[ -n "${seen[$path]+x}" ]]; then continue; fi
        seen["$path"]=1
        # Include non-executable files and broken symlinks: a destination
        # collision is still unsafe even when command -v would miss it.
        if [[ -e "$path" || -L "$path" ]]; then
            printf 'CLI name occupied: %q\n' "$path" >&2
            conflict=1
        fi
    done
}
# Check all components, including empty entries (current directory).
remaining="${PATH-}:"
while [[ "$remaining" == *:* ]]; do
    check_dir "${remaining%%:*}"
    remaining="${remaining#*:}"
done
for dir in /usr/local/bin /usr/local/sbin /usr/bin /usr/sbin /bin /sbin /opt/tensekai/bin; do
    check_dir "$dir"
done
if ((conflict)); then
    printf '%s\n' 'Refusing automatic global CLI installation. Inspect ownership and choose an isolated installation path or an explicitly approved alternate command.' >&2
    exit 1
fi
printf '%s\n' 'No existing tensekai file detected in PATH or standard installation locations.'
