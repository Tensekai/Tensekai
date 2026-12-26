#!/usr/bin/env python3
import json, pathlib, sys
framework=sys.argv[1]
assert framework in ('laravel','symfony')
probes=[]
for identity in ('alpha',None,'beta',None,'gamma',None,'delta',None):
    fields=dict(identity=identity,header=identity,cookie=identity)
    headers={}
    if identity:headers={'X-Fixture-Identity':identity,'Cookie':'fixture='+identity}
    if framework=='laravel':fields['scope']=identity
    fields.update(query=identity,body=identity,auth=('Bearer synthetic-'+identity) if identity else None)
    case=dict(path='/probe',headers=headers,expected_json=fields,absent_auth_equivalence=True)
    if identity:
        case.update(path='/probe?canary='+identity,method='POST',body=json.dumps({'payload':identity}))
        headers.update({'Authorization':'Bearer synthetic-'+identity,'Content-Type':'application/json'})
    probes.append(case)
if framework=='laravel':
    workload='{"identity":null,"scope":null,"cookie":null,"header":null,"boot":null,"autoload":null}'
    key='TENSEKAI_FIXTURE_LOCAL_APP'
    env=dict(APP_ENV='testing',APP_DEBUG='false',APP_KEY='base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=',SESSION_DRIVER='array',CACHE_STORE='array',LOG_CHANNEL='stderr')
else:
    workload='{"identity":null,"header":null,"cookie":null,"boot":null,"autoload":null}'
    key='TENSEKAI_SYMFONY_LOCAL'
    env=dict(APP_ENV='prod',APP_DEBUG='0')
suite=dict(callback=True,probes=probes,workloads=[dict(name='routing-state',path='/probe?bench=1',expected=workload)],json_markers=dict(boot='boot',autoload='autoload'),environment=env,local_env={key:'1'},warm_env={key:'0'})
if '--sandbox' in sys.argv[3:]:
    assert framework=='laravel' and '--official-octane' in sys.argv[3:]
    suite['sandbox']=True
    suite['callback_modes']=['local','warm','sandbox']
if '--official-octane' in sys.argv[3:]:
    assert framework=='laravel'
    suite['official_octane']=True
if '--symfony-sandbox' in sys.argv[3:]:
    assert framework=='symfony' and '--official-symfony' in sys.argv[3:]
    suite['symfony_sandbox']=True
    suite['callback_modes']=['local','warm','sandbox']
    extra=[]
    for i in range(32):
        token='sandbox-'+str(i) if i%2==0 else None
        value='route-'+str(i)
        extra.append(dict(path='/__sandbox/'+value,headers={'X-Fixture-Identity':token} if token else {},
            expected_json=dict(previous=None,identity=token,route=value,kernel_binding=True)))
    suite['sandbox_probes']=extra
if '--official-symfony' in sys.argv[3:]:
    assert framework=='symfony'
    suite['official_symfony']=True
if '--mysql-db' in sys.argv[3:]:
    assert framework=='laravel' and suite.get('sandbox')
    suite['environment']['TENSEKAI_FIXTURE_DB']='1'
    suite['pool']=dict(TENSEKAI_NATIVE_MYSQL='1',TENSEKAI_NATIVE_BATCH_RESET='1',
        TENSEKAI_PROXY_UPSTREAM='127.0.0.1:13306',TENSEKAI_PROXY_USER='tensekai_ci',
        TENSEKAI_PROXY_DB='tensekai_ci',TENSEKAI_PROXY_PASSWORD='tensekai-runtime-ci-test-only',
        TENSEKAI_PROXY_UPSTREAM_PASSWORD='tensekai-runtime-ci-test-only',TENSEKAI_PROXY_MAX='4')
    if '--mysql-worker-sweep' in sys.argv[3:]:
        # Same cap across worker-count arms, no artificial four-lease ceiling.
        suite['pool'].update(TENSEKAI_PROXY_MAX='16',TENSEKAI_PROXY_PROFILE='1')
    if '--mysql-bottleneck' in sys.argv[3:]:
        suite['pool'].update(TENSEKAI_PROXY_MAX='16',TENSEKAI_PROXY_PROFILE='1')
        suite['pool_probes']=[dict(path='/__db_pool_isolation',method='POST',expected_json=dict(clean=True)) for _ in range(4)]
        suite['db_diagnostics']=dict(container='tensekai-fixture-mysql',command=['docker','exec','tensekai-fixture-mysql','mysql','-N','-B','-uroot','-ptensekai-runtime-ci-root-only'])
    if '--mysql-poll-read' in sys.argv[3:]:
        assert '--mysql-bottleneck' in sys.argv[3:]
        suite['pool_variants']={'tensekai-callback-warm-poll-pool':dict(TENSEKAI_NATIVE_MYSQL_POLL_READ='1')}
    suite['db_check']=dict(command=['docker','exec','tensekai-fixture-mysql','mysql','-N','-B',
        '-utensekai_ci','-ptensekai-runtime-ci-test-only','tensekai_ci','-e','SELECT COUNT(*) FROM tensekai_bench_writes'],expected='0')
    suite['probes'].append(dict(path='/__db_rollback',method='POST',expected_json=dict(rollback=True)))
    compact=lambda value:json.dumps(value,separators=(',',':'))
    suite['workloads']=[
        dict(name='db-user',path='/db/user',expected=compact(dict(id=42,name='Author 42')),uses_database=True),
        dict(name='db-search',path='/db/search',expected=compact([dict(id=i,title='Post '+str(i),author='Author '+str((i-1)%100+1)) for i in range(100,125)]),uses_database=True),
        dict(name='db-crud',path='/db/crud',method='POST',expected='{"ok":true}',uses_database=True)]
    if '--mysql-bottleneck' in sys.argv[3:]:
        suite['workloads'].insert(0,dict(name='db-connect',path='/db/connect',expected='{"ok":true}',uses_database=True))
    if '--laravel-cleanup-screen' in sys.argv[3:]:
        assert '--mysql-poll-read' in sys.argv[3:]
        suite['pool_variants']['tensekai-callback-warm-poll-baseline-pool']=dict(TENSEKAI_NATIVE_MYSQL_POLL_READ='1',TENSEKAI_FIXTURE_LEGACY_CLEANUP='1')
        # Four ordered dirty/clean pairs on one worker, with the ordinary
        # per-generation markers proving reuse. Concurrent timed samples
        # retain the normal rollback, dirty-session and identity probes.
        suite['mode_extra_probes']={'tensekai-callback-warm-poll-pool':[
            dict(path='/__db_cleanup_dirty',method='POST',expected_json=dict(dirty=True)),
            dict(path='/__db_cleanup_clean',expected_json=dict(clean=True))]*4}
    if '--laravel-connector-diagnostic' in sys.argv[3:]:
        assert '--mysql-poll-read' in sys.argv[3:]
        suite['probes'].append(dict(path='/__db_connector_baseline',expected_json=dict(clean=True)))
        suite['pool_variants']['tensekai-callback-warm-poll-no-use-pool']=dict(TENSEKAI_NATIVE_MYSQL_POLL_READ='1',TENSEKAI_FIXTURE_SKIP_REDUNDANT_USE='1')
        for name in ('user','search'):
            original=next(c for c in suite['workloads'] if c['name']=='db-'+name)
            suite['workloads'].append(dict(original,name='db-'+name+'-raw',path='/db/'+name+'-raw'))
if '--symfony-mysql-db' in sys.argv[3:]:
    assert framework=='symfony' and suite.get('official_symfony')
    suite['environment']['TENSEKAI_FIXTURE_DB']='1'
    suite['pool']=dict(TENSEKAI_NATIVE_MYSQL='1',TENSEKAI_NATIVE_BATCH_RESET='1',
        TENSEKAI_PROXY_UPSTREAM='127.0.0.1:13306',TENSEKAI_PROXY_USER='tensekai_ci',
        TENSEKAI_PROXY_DB='tensekai_ci',TENSEKAI_PROXY_PASSWORD='tensekai-runtime-ci-test-only',
        TENSEKAI_PROXY_UPSTREAM_PASSWORD='tensekai-runtime-ci-test-only',TENSEKAI_PROXY_MAX='16',TENSEKAI_PROXY_PROFILE='1')
    suite['pool_variants']={'tensekai-callback-warm-poll-pool':dict(TENSEKAI_NATIVE_MYSQL_POLL_READ='1')}
    suite['pool_probes']=[dict(path='/__db_pool_isolation',method='POST',expected_json=dict(clean=True)) for _ in range(4)]
    suite['probes'].append(dict(path='/__db_rollback',method='POST',expected_json=dict(rollback=True)))
    suite['db_diagnostics']=dict(container='tensekai-fixture-mysql',command=['docker','exec','tensekai-fixture-mysql','mysql','-N','-B','-uroot','-ptensekai-runtime-ci-root-only'])
    suite['db_check']=dict(command=['docker','exec','tensekai-fixture-mysql','mysql','-N','-B',
        '-utensekai_ci','-ptensekai-runtime-ci-test-only','tensekai_ci','-e','SELECT COUNT(*) FROM tensekai_bench_writes'],expected='0')
    compact=lambda value:json.dumps(value,separators=(',',':'))
    suite['workloads']=[
        dict(name='db-connect',path='/db/connect',expected='{"ok":true}'),
        dict(name='db-user',path='/db/user',expected=compact(dict(id=42,name='Author 42'))),
        dict(name='db-search',path='/db/search',expected=compact([dict(id=i,title='Post '+str(i),author='Author '+str((i-1)%100+1)) for i in range(100,125)])),
        dict(name='db-crud',path='/db/crud',method='POST',expected='{"ok":true}')]
if '--postgres-db' in sys.argv[3:]:
    assert (framework=='laravel' and suite.get('official_octane') and suite.get('sandbox')) or (framework=='symfony' and suite.get('official_symfony'))
    assert 'pool' not in suite
    suite['database_engine']='postgres'
    suite['environment'].update(TENSEKAI_FIXTURE_DB='1',TENSEKAI_FIXTURE_DB_ENGINE='postgres')
    pwd='tensekai-runtime-ci-test-only'
    suite['pool']=dict(TENSEKAI_PG_POOL_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci user=tensekai_ci password='+pwd+' sslmode=disable connect_timeout=5',
        TENSEKAI_PG_POOL_SIZE='16',TENSEKAI_NATIVE_PG_KEEPALIVE_SECONDS='30')
    suite['pool_probes']=[dict(path='/__db_pool_isolation',method='POST',expected_json=dict(clean=True)) for _ in range(4)]
    suite['probes'].append(dict(path='/__db_rollback',method='POST',expected_json=dict(rollback=True)))
    if framework=='laravel':
        suite['pool']['TENSEKAI_PG_POOL_DSN']+=' client_encoding=UTF8'
    suite['db_check']=dict(command=['docker','exec','-e','PGPASSWORD='+pwd,'tensekai-fixture-postgres','psql','-w','-h','127.0.0.1','-p','15432','-U','tensekai_ci','-d','tensekai_ci','-Atc','SELECT COUNT(*) FROM tensekai_bench_writes'],expected='0')
    compact=lambda value:json.dumps(value,separators=(',',':'))
    suite['workloads']=[
        dict(name='db-connect',path='/db/connect',expected='{"ok":true}'),
        dict(name='db-user',path='/db/user',expected=compact(dict(id=42,name='Author 42'))),
        dict(name='db-search',path='/db/search',expected=compact([dict(id=i,title='Post '+str(i),author='Author '+str((i-1)%100+1)) for i in range(100,125)])),
        dict(name='db-crud',path='/db/crud',method='POST',expected='{"ok":true}')]
pathlib.Path(sys.argv[2]).write_text(json.dumps(suite,indent=2))
