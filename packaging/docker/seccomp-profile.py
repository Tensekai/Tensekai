#!/usr/bin/env python3
"""Derive local Isekai's opt-in Docker seccomp profile from the exact engine's
default deny profile; all original rules are preserved. No global config."""
import json,pathlib,sys
src,dst=map(pathlib.Path,sys.argv[1:3])
flags=int(sys.argv[3])
assert flags==526337,'unexpected x86_64 userfaultfd flags; review instead of widening'
profile=json.loads(src.read_text())
assert profile['defaultAction']=='SCMP_ACT_ERRNO'
assert isinstance(profile.get('syscalls'),list) and len(profile['syscalls'])>20
# Do not remove or override any deny rule or replace the default action.
rule={'names':['userfaultfd'],'action':'SCMP_ACT_ALLOW','args':[{'index':0,'value':flags,'valueTwo':0,'op':'SCMP_CMP_EQ'}]}
# Reject an explicit deny collision; the default denial is the only expected
# reason for failure on engines which do not already allow this flag set.
assert not any('userfaultfd' in r.get('names',[]) and r['action']!='SCMP_ACT_ALLOW' for r in profile['syscalls'])
original=json.dumps(profile,sort_keys=True)
if rule not in profile['syscalls']:profile['syscalls'].append(rule)
copy=json.loads(json.dumps(profile))
if json.dumps(copy,sort_keys=True)!=original:assert copy['syscalls'].pop()==rule and json.dumps(copy,sort_keys=True)==original
dst.write_text(json.dumps(profile,indent=2)+'\n')
print('TENSEKAI_DOCKER_SECCOMP_EXACT_USER_MODE_ONLY')
