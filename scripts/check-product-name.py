#!/usr/bin/env python3
"""Hard gate for live source and packaged binary product identity.

Historical material belongs in the archive tag, not the active tree.
"""
import pathlib,re,subprocess,sys
root=pathlib.Path(__file__).resolve().parents[1]
# Detect obsolete product names in every tracked path and text file.
terms=(b"ph"+b"runner",b"php"+b"runner",b"ph_"+b"runner",b"fra"+b"nner",b"fr"+b"unner",b"sa"+b"ker",b"sa"+b"cker",b"su"+b"cker")
pattern=re.compile(b"|".join(terms),re.I)
errors=[]
tracked=subprocess.check_output(["git","ls-files","-z"],cwd=root).decode().split("\0")
for name in tracked:
    if not name:continue
    if pattern.search(name.encode()):errors.append(f"{name}:filename")
    p=root/name
    if p.suffix in {".png",".jpg",".ico",".gif",".webp",".woff",".woff2"}:continue
    if not p.is_file():continue
    for line_no,line in enumerate(p.read_bytes().splitlines(),1):
        if pattern.search(line):errors.append(f"{name}:{line_no}")
for arg in sys.argv[1:]:
    p=pathlib.Path(arg)
    if not p.is_file():errors.append(f"{p}:missing binary");continue
    # Scan all printable strings and defined/exported symbol names, never
    # hide a hit from logs or skip an ELF section merely because it is debug.
    for command in (["strings","-a",str(p)],["nm","-a",str(p)]):
        result=subprocess.run(command,capture_output=True)
        # Stripped binaries may have no symbol table; strings still required.
        if command[0]=="strings" and result.returncode:errors.append(f"{p}:strings failed")
        for line in result.stdout.splitlines():
            for match in pattern.finditer(line):
                start=max(0,match.start()-80); end=min(len(line),match.end()+80)
                errors.append(f"{p.name}:{command[0]}:{line[start:end].decode(errors='replace')}")
if errors:
    print("\n".join(errors));sys.exit(1)
print("TENSEKAI_LIVE_PRODUCT_IDENTITY_OK source and",len(sys.argv)-1,"binaries")
