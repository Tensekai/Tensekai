#!/usr/bin/env python3
import importlib.util,json,pathlib,tempfile
spec=importlib.util.spec_from_file_location('record',pathlib.Path(__file__).resolve().parents[1]/'scripts/framework-upstream-record.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
adapter='a'*40;harness='b'*40
state={'framework':'laravel','series_floor':{'13':'13.49.0'},'verified_series':{'13':['8.5']},'verified':['13.49.0']}
plan={'found':True,'framework':'laravel','candidate':'13.50.0','series':'13','fingerprint':'c'*64,'harness_sha':harness,'matrix':[{'framework':'laravel','candidate':'13.50.0','series':'13','php_version':'8.5.14','runtime_tag':'runtime-php-8.5.14','baseline':'13.49.0','source_reference':'d'*40,'dist_reference':'d'*40,'new_series':False}]}
manifest={'require':{'php':'>=8.2','laravel/framework':'^13.0'}}
url='https://github.com/Tensekai/adapter-laravel/actions/runs/42'
with tempfile.TemporaryDirectory() as td:
    root=pathlib.Path(td);folder=root/'framework-upstream-laravel-8.5.14-13.50.0';folder.mkdir();(folder/'native').mkdir()
    p={**plan['matrix'][0],'php':'8.5.14','adapter':adapter,'harness':harness,'core':'e'*40,'passed':True,'published_runtime':False}
    def write(path,value):path.write_text(json.dumps(value))
    write(folder/'qualified.json',p)
    write(folder/'framework-version-gate.json',{'passed':True,'candidate':'13.50.0','baseline':'13.49.0','php':'8.5.14','core':'e'*40,'cases':[{'passed':True}]*4})
    write(folder/'native'/'summary.json',{'errors':0,'modes':['classic','isekai'],'php':'8.5.14','framework_version':'13.50.0'})
    write(folder/'proposed-composer.json',manifest)
    try:m.record(plan,state,manifest,'README',root,adapter,url,'success')
    except AssertionError:pass
    else:raise AssertionError('engineering artifact must not update public ledger')
    p['published_runtime']=True;write(folder/'qualified.json',p)
    s,new,r=m.record(plan,state,manifest,'README',root,adapter,url,'success')
    assert s['series_floor']['13']=='13.50.0' and new==manifest and '13.50.0' in r and url in r
    s,new,r=m.record(plan,state,manifest,'README',root,adapter,url,'failure')
    assert s['attempts']['c'*64]['result']=='failed' and new==manifest and r=='README' and s['series_floor']['13']=='13.49.0'
    try:m.record(plan,state,manifest,'README',root/'missing',adapter,url,'success')
    except FileNotFoundError:pass
    else:raise AssertionError('missing evidence must block update')
print('FRAMEWORK_UPSTREAM_RECORD_OK')
