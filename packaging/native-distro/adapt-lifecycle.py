#!/usr/bin/env python3
"""Derive native-manager lifecycle scripts from the verified APT layout policy."""
import pathlib,re,sys
backend,out=sys.argv[1:3];assert backend in ('rpm','pacman')
out=pathlib.Path(out);out.mkdir(parents=True,exist_ok=True)
for name in ('preinst','postinst','prerm','postrm'):
    src=(pathlib.Path('deployment/debian')/name).read_text()
    s=src.replace('.apt-',f'.{backend}-').replace('tensekai:apt:v1',f'tensekai:{backend}:v1')
    s=s.replace('dpkg may call install','The package manager may call install')
    def owner(m):
        var=m.group(1)
        command=f'rpm -qf --qf "%{{NAME}}\\n" "{var}" 2>/dev/null' if backend=='rpm' else f'pacman -Qqo -- "{var}" 2>/dev/null'
        return f'owner="$({command} || true)"\n        [ "$owner" = tensekai ]'
    s,count=re.subn(r'owner="\$\(dpkg-query -S "(\$path|\$p)" 2>/dev/null \|\| true\)"\n        \[ "\$owner" = "tensekai: \1" \] \|\| \[ "\$owner" = "tensekai:amd64: \1" \]',owner,s)
    assert count==(2 if name=='preinst' else 0),(name,count)
    assert 'dpkg-query' not in s
    if name=='preinst':
        old='    if exists "$p"; then fail "conflicting standalone or external path: $p"; fi'
        query='rpm -qf --qf "%{NAME}\\n" /usr/bin/tensekai 2>/dev/null' if backend=='rpm' else 'pacman -Qqo -- /usr/bin/tensekai 2>/dev/null'
        new=f'''    if exists "$p"; then
        # Merged-/usr systems can alias sbin to the exact packaged bin.
        # An unrelated sbin executable or unowned path remains a conflict.
        if [ "$p" = /usr/sbin/tensekai ] &&
           [ "$(readlink -f /usr/sbin)" = /usr/bin ] &&
           [ "$(readlink -f "$p")" = "$(readlink -f /usr/bin/tensekai)" ] &&
           [ "$( {query} || true)" = tensekai ]; then
            owned_layout
            continue
        fi
        fail "conflicting standalone or external path: $p"
    fi'''
        assert s.count(old)==1
        s=s.replace(old,new)
        if backend=='pacman':
            needle='case "$1" in install|upgrade) ;; *) exit 0 ;; esac'
            guard='''# libalpm scriptlet errors alone do not abort a transaction.
# Require a fresh root-owned preflight receipt before provisioning.
preflight=/run/tensekai-pacman-preflight-ok
[ -d /run ] && [ ! -L /run ] && [ "$(stat -c %u /run)" = 0 ] || fail "unsafe /run"
mode="$(stat -c %a /run)"
[ "$((0$mode & 022))" = 0 ] || fail "writable /run"
if exists "$preflight"; then
    [ ! -L "$preflight" ] && [ -f "$preflight" ] && [ "$(stat -c '%u:%a:%h' "$preflight")" = 0:600:1 ] || fail "unsafe preflight receipt"
    rm "$preflight"
fi'''
            assert s.count(needle)==1
            s=s.replace(needle,needle+'\n'+guard)
            s+="\n(set -C; printf '%s\\n' \"$1\" > \"$preflight\")\n"
    if name=='postinst' and backend=='pacman':
        needle='[ "$1" = configure ] || exit 0'
        guard='''preflight=/run/tensekai-pacman-preflight-ok
if [ -L "$preflight" ] || [ ! -f "$preflight" ] || [ "$(stat -c '%u:%a:%h' "$preflight")" != 0:600:1 ]; then
    echo "tensekai: no successful pacman preflight; configuration not provisioned" >&2
    exit 1
fi
case "$(cat "$preflight")" in install|upgrade) ;; *) exit 1 ;; esac
rm "$preflight"'''
        assert s.count(needle)==1
        s=s.replace(needle,needle+'\n'+guard)
    (out/name).write_text(s)

