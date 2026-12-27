#!/usr/bin/env python3
import pathlib,subprocess as sp,sys,time
driver=sys.argv[1];out=pathlib.Path(sys.argv[2]);assert driver in ('mysql','pgsql')
name='tensekai-plain-db'
if driver=='mysql':
    image='mysql:8.4'
    args=['-e','MYSQL_ROOT_PASSWORD=tensekai-root-ci-only','-e','MYSQL_DATABASE=tensekai','-e','MYSQL_USER=tensekai','-e','MYSQL_PASSWORD=tensekai-ci-only','--network','host']
    sql=['docker','exec','-i',name,'mysql','--protocol=TCP','-h','127.0.0.1','-P','13306','-utensekai','-ptensekai-ci-only','tensekai','-N']
else:
    image='postgres:17'
    args=['-e','POSTGRES_DB=tensekai','-e','POSTGRES_USER=tensekai','-e','POSTGRES_PASSWORD=tensekai-ci-only','-e','POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 --auth-local=trust','--network','host']
    sql=['docker','exec','-i','-e','PGPASSWORD=tensekai-ci-only',name,'psql','-h','127.0.0.1','-p','15432','-v','ON_ERROR_STOP=1','-U','tensekai','-d','tensekai','-At']
server_args=['--port=13306','--bind-address=127.0.0.1','--mysqlx=OFF'] if driver=='mysql' else ['-p','15432','-c','listen_addresses=127.0.0.1']
sp.run(['docker','run','-d','--name',name]+args+[image]+server_args,check=True)
until=time.monotonic()+180
while True:
    p=sp.run(sql,input='SELECT 1;\n',text=True,capture_output=True)
    if p.returncode==0 and p.stdout.strip()=='1':break
    assert time.monotonic()<until,p.stderr
    time.sleep(1)
if driver=='pgsql':
    # A TCP login with the wrong password must fail. The Docker image's
    # default loopback HBA rules can otherwise authenticate using trust.
    wrong=[x if x!='PGPASSWORD=tensekai-ci-only' else 'PGPASSWORD=tensekai-ci-invalid' for x in sql]
    rejected=sp.run(wrong,input='SELECT 1;\n',text=True,capture_output=True,timeout=15)
    assert rejected.returncode!=0 and 'password authentication failed' in rejected.stderr.lower(), 'PostgreSQL TCP fixture must verify the password'
    print('TENSEKAI_PLAIN_PG_PASSWORD_AUTH_OK',flush=True)
seed="""CREATE TABLE users(id INTEGER PRIMARY KEY,name VARCHAR(64) NOT NULL,email VARCHAR(128) NOT NULL);
CREATE INDEX users_name ON users(name);
CREATE TABLE bench_writes(token VARCHAR(32) PRIMARY KEY,value INTEGER NOT NULL);
CREATE TABLE bench_audit(token VARCHAR(32) PRIMARY KEY);
"""
for start in range(1,2001,200):
    seed+='INSERT INTO users(id,name,email) VALUES '+','.join(f"({i},'user{i:05d}','user{i:05d}@example.test')" for i in range(start,min(start+200,2001)))+';\n'
sp.run(sql,input=seed,text=True,check=True)
assert sp.check_output(sql,input='SELECT COUNT(*) FROM users;\n',text=True).strip()=='2000'
(out/'plain-schema.sql').write_text(seed)
(out/'db-image.json').write_text(sp.check_output(['docker','image','inspect',image],text=True))
print('TENSEKAI_PLAIN_DB_READY',driver,flush=True)
