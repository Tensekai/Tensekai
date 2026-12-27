#!/usr/bin/env python3
"""Build one stock framework lock and fixture for both exact same-minor PHP arms."""
import hashlib,json,os,pathlib,re,shutil,subprocess as sp,sys,tempfile
baseline,candidate,adapter,template,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:6])
framework,series=sys.argv[6:8]
assert os.environ.get('GITHUB_ACTIONS')=='true'
assert framework in ('laravel','symfony') and re.fullmatch(r'\d+(?:\.\d+)?',series)
out.mkdir(parents=True,exist_ok=True)
php=lambda root:[str(root/'php-cli'),'-n']
old,new=[sp.check_output([*php(root),'-r','echo PHP_VERSION;'],text=True).strip() for root in (baseline,candidate)]
assert old.split('.')[:2]==new.split('.')[:2]
name='tensekai/adapter-'+framework
require={name:'dev-candidate'}
if framework=='laravel':require['laravel/framework']=series+'.*'
else:
    for component in ('framework-bundle','http-foundation','http-kernel','routing','dependency-injection','console'):require['symfony/'+component]=series+'.*'
    require['doctrine/dbal']='^3.10 || ^4.3'
with tempfile.TemporaryDirectory(prefix='php-patch-fixture-',dir=os.environ['RUNNER_TEMP']) as tmp:
    deps=pathlib.Path(tmp)
    (deps/'composer.json').write_text(json.dumps({'name':'tensekai/patch-fixture','require':require,'repositories':[{'type':'path','url':str(adapter),'options':{'symlink':False,'versions':{name:'dev-candidate'}}}]}))
    composer=shutil.which('composer');assert composer
    common=[composer,'--working-dir='+str(deps)]
    sp.run([*php(baseline),*common,'install','--no-dev','--no-interaction','--no-plugins','--no-scripts','--prefer-dist'],check=True,timeout=180)
    for root in (baseline,candidate):
        sp.run([*php(root),*common,'check-platform-reqs','--no-dev'],check=True,timeout=90)
    shutil.copy2(deps/'composer.lock',out/'composer.lock')
    assert (deps/'vendor'/name/'src/SnapshotDispatcher.php').read_bytes()==(adapter/'src/SnapshotDispatcher.php').read_bytes()
    env=dict(os.environ,TENSEKAI_FIXTURE_DB='1',TENSEKAI_FIXTURE_DB_ENGINE='postgres')
    sp.run([sys.executable,f'tests/{framework}_native_lifecycle.py','--vendor',str(deps/'vendor'),'--export-app',str(template),'--output',str(out/'fixture'),'--official-only','--framework-series',series],check=True,env=env)
    lock=json.loads((deps/'composer.lock').read_text())
    primary='laravel/framework' if framework=='laravel' else 'symfony/framework-bundle'
    chosen=next(x['version'] for x in lock['packages'] if x['name']==primary)
    assert chosen.lstrip('v').startswith(series+'.')
    evidence={'framework':framework,'series':series,'exact_framework':chosen,'baseline_php':old,'candidate_php':new,'lock_sha256':hashlib.sha256((out/'composer.lock').read_bytes()).hexdigest(),'adapter_sha':sp.check_output(['git','-C',str(adapter),'rev-parse','HEAD'],text=True).strip()}
    (out/'fixture-proof.json').write_text(json.dumps(evidence,indent=2)+'\n')
    print('TENSEKAI_PATCH_FIXTURE_OK',json.dumps(evidence),flush=True)
