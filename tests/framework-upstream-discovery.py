#!/usr/bin/env python3
import importlib.util,pathlib
spec=importlib.util.spec_from_file_location('discover',pathlib.Path(__file__).resolve().parents[1]/'scripts/framework-upstream-discover.py')
mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
def row(v,when='2026-12-28T00:00:00Z'):
    return {'version':v,'require':{'php':'^8.2'},'source':{'reference':'a'*40},'dist':{'reference':'a'*40},'time':when}
state={'framework':'laravel','watch_since':'2026-12-27T15:00:00Z','minimum':[9,0,0],'series_floor':{'12':'12.78.0','13':'13.49.0'},'verified':['12.79.0']}
vs=['v12.77.0','v12.78.0','v12.79.0','v12.80.0','v13.49.0','v13.50.0','v14.0.0','v14.0.0-RC1','dev-main']
rows={v:row(v) for v in vs};rows['v11.1.0']=row('v11.1.0','2026-12-26T00:00:00Z')
meta={'package':{'name':'laravel/framework','versions':rows}}
releases=mod.extract('laravel',meta)
assert set(mod.discover('laravel',state,releases,'12.78.0')[0])=={'version','series','php_constraint','source_reference','dist_reference','released_at','baseline','new_series','prior_release'}
out=mod.discover('laravel',state,releases)
assert [r['version'] for r in out]==['12.80.0','13.50.0','14.0.0'],out
assert out[0]['baseline']=='12.78.0' and out[1]['baseline']=='13.49.0'
assert out[2]['new_series'] and out[2]['baseline'] is None
meta['package']['name']='symfony/framework-bundle'
rows={'v8.2.2':row('v8.2.2'),'v8.2.3':row('v8.2.3'),'v8.3.0':row('v8.3.0'),'v8.3.0-BETA1':row('v8.3.0-BETA1')}
meta['package']['versions']=rows
st={'framework':'symfony','watch_since':'2026-12-27T15:00:00Z','minimum':[5,4,0],'series_floor':{'8.2':'8.2.2'}}
out=mod.discover('symfony',st,mod.extract('symfony',meta))
assert [r['version'] for r in out]==['8.2.3','8.3.0'] and out[1]['new_series']
print('FRAMEWORK_RELEASE_DISCOVERY_OK')
