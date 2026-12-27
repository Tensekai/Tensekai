#!/usr/bin/env python3
import importlib.util,pathlib,sys
p=pathlib.Path(__file__).resolve().parents[1]/'scripts/framework-upstream-plan.py'
spec=importlib.util.spec_from_file_location('plan',p);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
autoload=pathlib.Path(sys.argv[1]).resolve()
state={'framework':'laravel','runtime_versions':{'8.1':'8.1.34','8.2':'8.2.37','8.3':'8.3.38','8.4':'8.4.29','8.5':'8.5.14','8.6':'8.6.1'},'series_floor':{'12':'12.78.0','13':'13.49.0'},'verified_series':{'12':['8.2','8.3','8.4','8.5'],'13':['8.3','8.4','8.5','8.6']},'attempts':{}}
policy={'minors':{k:{'baseline_tag':None if k=='8.6' else 'runtime-php-'+v} for k,v in state['runtime_versions'].items()}}
candidate={'version':'13.50.0','series':'13','php_constraint':'^8.3','source_reference':'a'*40,'dist_reference':'b'*40,'new_series':False}
d={'framework':'laravel','pending':[candidate]}
result=m.make_plan(d,state,policy,autoload,'c'*64,'d'*40)
assert not result['found'] and result['blocked'][0]['missing']==[{'php':'8.6.1','reason':'no published qualified runtime baseline'}],result
policy['minors']['8.6']['baseline_tag']='runtime-php-8.6.1-core-0.3.0'
result=m.make_plan(d,state,policy,autoload,'c'*64,'d'*40)
assert result['found'] and [x['php_version'] for x in result['matrix']]==['8.3.38','8.4.29','8.5.14','8.6.1']
assert all(x['baseline']=='13.49.0' for x in result['matrix'])
state['attempts'][result['fingerprint']]={'result':'failed'}
again=m.make_plan(d,state,policy,autoload,'c'*64,'d'*40)
assert not again['found'] and again['considered']
changed=m.make_plan(d,state,policy,autoload,'e'*64,'d'*40)
assert changed['found']
d['pending']=[{**candidate,'version':'12.79.0','series':'12','php_constraint':'^8.2'}]
result=m.make_plan(d,state,policy,autoload,'e'*64,'d'*40)
assert result['found'] and result['matrix'][-1]['baseline']=='13.49.0'
d['pending']=[{**candidate,'version':'14.0.0','series':'14','php_constraint':'>=8.5.1','new_series':True}]
result=m.make_plan(d,state,policy,autoload,'e'*64,'d'*40)
assert [x['php_version'] for x in result['matrix']]==['8.5.14','8.6.1']
assert all(x['new_series'] for x in result['matrix'])
print('FRAMEWORK_UPSTREAM_PLAN_OK')
