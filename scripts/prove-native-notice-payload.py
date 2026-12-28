#!/usr/bin/env python3
"""Compare actual original and corrected package installed payloads, not package metadata."""
import hashlib,pathlib,sys,os
a,b=map(pathlib.Path,sys.argv[1:])
def inv(root):
    res={}
    for f in (root/"usr").rglob("*"):
        k=str(f.relative_to(root))
        if f.is_symlink():res[k]=("link",os.readlink(f))
        elif f.is_file():res[k]=("file",hashlib.sha256(f.read_bytes()).hexdigest())
    return res
before,after=inv(a),inv(b)
assert before
assert all(after.get(k)==v for k,v in before.items()),[k for k,v in before.items() if after.get(k)!=v]
extra=set(after)-set(before)
assert extra and all(k.startswith("usr/share/licenses/tensekai/") for k in extra),extra
assert any(k.endswith("source-dependencies.cdx.json") for k in extra)
print("NATIVE_NOTICE_ORIGINAL_PAYLOAD_UNCHANGED",len(before),len(extra))
