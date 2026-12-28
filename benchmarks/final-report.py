#!/usr/bin/env python3
"""Summarize all matched final rows; never omit a slower arm."""
import json,pathlib,sys
root=pathlib.Path(sys.argv[1]);out=pathlib.Path(sys.argv[2]);out.mkdir(parents=True,exist_ok=True)
rows=[json.loads(p.read_text()) for p in sorted(root.rglob('summary.json'))]
keys={(x['framework'],x['mode'],x['driver'],x['added_db_delay_us']) for x in rows}
expected={(f,m,'none',0) for f in ('laravel','symfony') for m in ('classic','isekai')}
expected|={(f,m,d,l) for f in ('laravel','symfony') for m in ('classic','isekai') for d in ('mysql','postgres') for l in ((5000,) if m=='classic' else (500,1000,2000,5000))}
assert len(keys)==len(rows) and keys==expected,(len(keys),expected-keys)
assert len({x['core_sha'] for x in rows})==1
assert all(x.get('route_configuration')=='stock warm router; neutral package and service manifests' for x in rows if x['framework']=='laravel' and x['mode']=='isekai'), 'Laravel Isekai requires matched warm-router results; retain compiled-route rows separately'
assert all(len({x['adapter_sha'] for x in rows if x['framework']==f})==1 for f in ('laravel','symfony'))
lines=['# Final direct-loopback matched benchmark','', 'Exact release package and the same comparator images within every matched job. Laravel Isekai uses the same stock warm-router policy for all workers. Classic and Symfony use conventional compiled routes. Absolute figures are not compared across runner allocations. Successful-response RPS includes the time spent on failed attempts; errors are never hidden. A comparator with measured or warmup errors is explicitly unqualified for a zero-error comparison. This is not a public Kami IPC throughput claim.','',
'| Framework | Mode | DB / added delay | Route | Server | RPS | p95 ms | p99 ms | CPU µs/resp | PSS MiB | cgroup peak MiB | vs Tensekai | paired ratio | Checked | Errors | Warmup errors | Zero-error qualified |',
'|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|']
for case in sorted(rows,key=lambda x:(x['framework'],x['mode'],x['driver'],x['added_db_delay_us'])):
    for row in case['summary']:
        ref=next(x for x in case['summary'] if x['arm']=='tensekai' and x['path']==row['path'])
        ratio=(row['rps']/ref['rps']-1)*100
        assert row['requests']>row['errors']>=0 and row.get('warmup_errors',0)>=0,row
        if row['arm']=='tensekai':assert row['errors']==row.get('warmup_errors',0)==0,row
        label=case['driver'] if case['driver']=='none' else f"{case['driver']} {case['added_db_delay_us']/1000:g}ms"
        lines.append(f"| {case['framework']} | {case['mode']} | {label} | {row['path']} | {row['arm']} | {row['rps']:.2f} | {row['p95_us']/1000:.2f} | {row['p99_us']/1000:.2f} | {row['cpu_us_per_response']:.1f} | {row['pss_kib']/1024:.1f} | {row['cgroup_peak_bytes']/1048576:.1f} | {ratio:+.2f}% | {(row['paired_rps_ratio_to_tensekai']-1)*100:+.2f}% | {row['requests']} | {row['errors']} | {row.get('warmup_errors',0)} | {'yes' if row['errors']==row.get('warmup_errors',0)==0 else 'NO'} |")
(out/'report.md').write_text('\n'.join(lines)+'\n')
(out/'summary-all.json').write_text(json.dumps(rows,indent=2))
print('TENSEKAI_FINAL_BENCHMARK_COMPLETE',len(rows),'matched jobs')

# Separate README-friendly tables; every row remains a single matched job.
headings={'classic':['tensekai','nginx-fpm','apache-fpm','franken-classic'],'isekai':['tensekai','franken-worker']}
labels={'tensekai':'Tensekai','nginx-fpm':'Nginx + FPM','apache-fpm':'Apache + FPM','franken-classic':'FrankenPHP Classic','franken-worker':'FrankenPHP Worker (Laravel Octane / Symfony runtime)'}
board=['# Matched release benchmarks (RPS)','', '🟢 Tensekai faster; 🔴 comparator faster; ⚪ equal; ⚠ comparison observed errors and is not zero-error qualified. All values are valid-response medians from paired runs, two service CPUs; actual CPU mapping, CPU model and software versions are in the per-job artifacts. See report.md and summary-all.json for latency, PSS, checked responses and errors.','']
for mode in ('classic','isekai'):
    arms=headings[mode]
    board+=['## '+mode.capitalize()+' Mode','', '| Framework | Workload | '+' | '.join(labels[a] for a in arms)+' |', '|---|---|'+'---:|'*len(arms)]
    for case in sorted((q for q in rows if q['mode']==mode),key=lambda q:(q['framework'],q['driver'],q['added_db_delay_us'])):
        paths=list(dict.fromkeys(r['path'] for r in case['summary']))
        for path in paths:
            entries={r['arm']:r for r in case['summary'] if r['path']==path}
            assert set(entries)==set(arms),entries
            ref=entries['tensekai']['rps']
            workload='No SQL' if case['driver']=='none' else f"{case['driver']} +{case['added_db_delay_us']/1000:g} ms {path}"
            values=[]
            for arm in arms:
                r=entries[arm]
                n=r['rps']
                indicator='' if arm=='tensekai' else ('🟢 ' if ref>n else '🔴 ' if ref<n else '⚪ ')
                error_count=r['errors']+r.get('warmup_errors',0)
                if error_count:indicator='⚠ '
                values.append(indicator+f'{n:,.2f}'+(f' ({error_count} errors)' if error_count else ''))
            board.append('| '+case['framework']+' | '+workload+' | '+' | '.join(values)+' |')
    board.append('')
(out/'leaderboard.md').write_text('\n'.join(board)+'\n')
