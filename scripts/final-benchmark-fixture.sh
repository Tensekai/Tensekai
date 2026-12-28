#!/usr/bin/env bash
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && $# == 4 ]]
framework="$1"; driver="$2"; runtime="$3"; out="$4"
[[ "$driver" == none || "$driver" == mysql || "$driver" == postgres ]]
[[ -n "${SQL_ADAPTER_SOURCE:-}" ]]
php="$runtime/php-cli"
if [[ ! -e "$php" ]]; then php="$runtime/php"; fi
export TENSEKAI_FIXTURE_DB=1
if [[ "$driver" == none ]]; then export TENSEKAI_FIXTURE_DB=0; fi
export TENSEKAI_FIXTURE_DB_ENGINE="$driver"
mkdir -p "$RUNNER_TEMP/vendor" "$out"
case "$framework" in
 laravel) packages='"laravel/framework":"13.46.0","laravel/octane":"2.28.0"'
  case "${ADDITIONAL_RUNTIME:-}" in
   cairo) packages+=',"cairophp/laravel-octane":"0.6.2"';;
   roadrunner) packages+=',"spiral/roadrunner-http":"^3.3.0","spiral/roadrunner-cli":"^2.6.0"';;
   all) packages+=',"cairophp/laravel-octane":"0.6.2","spiral/roadrunner-http":"^3.3.0","spiral/roadrunner-cli":"^2.6.0"';;
   *) ;;
  esac;;
 symfony) packages='"symfony/framework-bundle":"8.2.1","symfony/runtime":"8.2.1","symfony/console":"8.2.1","doctrine/dbal":"^4.3"';;
 *) exit 2;;
esac
printf '{"name":"tensekai/final-comparison","require":{%s},"config":{"platform":{"php":"8.5.14"},"allow-plugins":{"symfony/runtime":true}}}\n' "$packages" > "$RUNNER_TEMP/vendor/composer.json"
# Official package comparison: Composer installs a copy from an exact
# checked-out adapter commit, also usable inside competitor containers.
if [[ -n "${SQL_ADAPTER_SOURCE:-}" ]]; then
 python3 - "$framework" "$RUNNER_TEMP/vendor/composer.json" "$SQL_ADAPTER_SOURCE" <<'PYADAPTER'
from pathlib import Path
import json,sys
framework,config,source=sys.argv[1:]
p=Path(config);d=json.loads(p.read_text());name='tensekai/adapter-'+framework
assert json.loads((Path(source)/'composer.json').read_text())['name']==name
d['repositories']=[{'type':'path','url':str(Path(source).resolve()),'options':{'symlink':False,'versions':{name:'dev-main'}}}]
d['require'][name]='dev-main'
p.write_text(json.dumps(d))
PYADAPTER
 git -C "$SQL_ADAPTER_SOURCE" rev-parse HEAD > "$out/adapter-sha.txt"
fi
"$php" -n "$(command -v composer)" --working-dir="$RUNNER_TEMP/vendor" install --no-dev --no-interaction --prefer-dist
cp "$RUNNER_TEMP/vendor/composer.lock" "$out/composer.lock"
"$php" -n "$(command -v composer)" --working-dir="$RUNNER_TEMP/vendor" check-platform-reqs --no-dev
"$php" -n "$(command -v composer)" --working-dir="$RUNNER_TEMP/vendor" audit --no-dev --format=json > "$out/composer-audit.json"
fixture_args=()
if [[ -n "${SQL_ADAPTER_SOURCE:-}" ]]; then fixture_args+=(--official-only); fi
python3 "tests/${framework}_native_lifecycle.py" --vendor "$RUNNER_TEMP/vendor/vendor" --export-app "$RUNNER_TEMP/framework-app" --output "$out/fixture" "${fixture_args[@]}"
# Replace the historical test trampoline with a conventional front controller
# and the actual installed Maseki. Comparator workers enter their own stock
# framework integration before touching the Tensekai adapter.
python3 - "$framework" "$RUNNER_TEMP/framework-app" <<'PY'
from pathlib import Path
import sys
framework,root=sys.argv[1:]
app=Path(root)
if framework=='laravel':
    php=r"""<?php
use Illuminate\Http\Request;
if (getenv('TENSEKAI_COMPARE_OCTANE')==='1') {
    define('TENSEKAI_FIXTURE_OCTANE_AUTOLOAD',bin2hex(random_bytes(8)));
    require dirname(__DIR__).'/vendor/laravel/octane/bin/frankenphp-worker.php';
    return;
}
require_once dirname(__DIR__).'/vendor/autoload.php';
function fixture_application(string $autoload) {
    $app=require dirname(__DIR__).'/bootstrap/app.php';
    $app->instance('fixture.boot',bin2hex(random_bytes(8)));
    $app->instance('fixture.autoload',$autoload);
    $app->scoped('fixture.scope',static fn()=>request()->header('X-Fixture-Identity'));
    return $app;
}
if (\Tensekai\Adapters\Laravel\Laravel::serve(static fn()=>fixture_application('official'))) return;
fixture_application(bin2hex(random_bytes(8)))->handleRequest(Request::capture());
"""
    # Allow the normal route:cache command to construct a second app without
    # redeclaring fixture helper functions. All comparison arms use this tree.
    routes=app/'routes/database.php';source=routes.read_text()
    start=source.index('function fixtureRawRead(')
    end=source.index("Route::get('/db/user-raw'",start)
    helper=source[start:end];assert helper.rstrip().endswith('}')
    (routes.parent/'database-raw-read.php').write_text('<?php\nuse Illuminate\\Support\\Facades\\DB;\n'+helper)
    routes.write_text(source[:start]+source[end:])
    boot=app/'bootstrap/app.php';source=boot.read_text()
    needle='$builder=Application::configure(basePath: dirname(__DIR__));'
    assert source.count(needle)==1
    boot.write_text(source.replace(needle,"""if (getenv('TENSEKAI_FIXTURE_DB')==='1') {
    require_once dirname(__DIR__).'/routes/database-author.php';
    require_once dirname(__DIR__).'/routes/database-raw-read.php';
}
"""+needle))
else:
    php=r"""<?php
use Symfony\Component\HttpFoundation\Request;
if (getenv('TENSEKAI_COMPARE_SYMFONY_RUNTIME')==='1') {
    require_once dirname(__DIR__).'/vendor/autoload_runtime.php';
    require_once dirname(__DIR__).'/Kernel.php';
    return static fn()=>new FixtureKernel(bin2hex(random_bytes(8)));
}
require_once dirname(__DIR__).'/vendor/autoload.php';
require_once dirname(__DIR__).'/Kernel.php';
if (\Tensekai\Adapters\Symfony\Symfony::serve(static fn()=>new FixtureKernel('official'))) return;
$kernel=new FixtureKernel(bin2hex(random_bytes(8)));
$request=Request::createFromGlobals();
$response=$kernel->handle($request);
$response->send(false);
$kernel->terminate($request,$response);
"""
(app/'public/index.php').write_text(php)
(app/'compat.php').unlink(missing_ok=True)
(app/'.tensekai-generation').unlink(missing_ok=True)
PY
"$php" -n -l "$RUNNER_TEMP/framework-app/public/index.php"
case "$driver" in
 none) exit 0;;
 mysql)
  docker run -d --name tensekai-fixture-db --network host -e MYSQL_ROOT_PASSWORD=tensekai-runtime-ci-root-only -e MYSQL_DATABASE=tensekai_ci -e MYSQL_USER=tensekai_ci -e MYSQL_PASSWORD=tensekai-runtime-ci-test-only mysql:8.4 --bind-address=127.0.0.1 --port=13306 --mysqlx=OFF
  for i in {1..90}; do docker exec tensekai-fixture-db mysql -N -B -h127.0.0.1 -P13306 -utensekai_ci -ptensekai-runtime-ci-test-only tensekai_ci -e 'SELECT 1' && break; sleep 1; done
  docker exec tensekai-fixture-db mysql -N -B -uroot -ptensekai-runtime-ci-root-only -e 'SELECT VERSION(),@@GLOBAL.innodb_flush_log_at_trx_commit,@@GLOBAL.sync_binlog,@@GLOBAL.log_bin;' | tee "$out/db-durability.tsv"
  test "$(docker exec tensekai-fixture-db mysql -N -B -uroot -ptensekai-runtime-ci-root-only -e "SELECT CONCAT(@@GLOBAL.innodb_flush_log_at_trx_commit,'/',@@GLOBAL.sync_binlog);")" = 1/1
  export TENSEKAI_BENCH_DSN='mysql:host=127.0.0.1;port=13306;dbname=tensekai_ci;charset=utf8mb4'
 ;;
 postgres)
  docker run -d --name tensekai-fixture-db --network host -e POSTGRES_USER=tensekai_ci -e POSTGRES_PASSWORD=tensekai-runtime-ci-test-only -e POSTGRES_DB=tensekai_ci -e 'POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 --auth-local=trust' postgres:17 -c listen_addresses=127.0.0.1 -c port=15432 -c max_connections="${SQL_PG_MAX_CONNECTIONS:-100}" -c fsync=on -c synchronous_commit=on -c full_page_writes=on -c shared_preload_libraries=pg_stat_statements
  for i in {1..90}; do docker exec tensekai-fixture-db pg_isready -h 127.0.0.1 -p 15432 -U tensekai_ci -d tensekai_ci && break; sleep 1; done
  docker exec -e PGPASSWORD=tensekai-runtime-ci-test-only tensekai-fixture-db psql -w -h 127.0.0.1 -p 15432 -U tensekai_ci -d tensekai_ci -Atc "SELECT version(); SELECT current_setting('fsync')||'/'||current_setting('synchronous_commit')||'/'||current_setting('full_page_writes')" | tee "$out/db-durability.tsv"
  grep -Fx on/on/on "$out/db-durability.tsv"
  export TENSEKAI_BENCH_DSN='pgsql:host=127.0.0.1;port=15432;dbname=tensekai_ci;sslmode=disable'
 ;;
 *) exit 2;;
esac
docker image inspect "$(docker inspect --format '{{.Image}}' tensekai-fixture-db)" \
  --format '{{.Id}} {{json .RepoDigests}}' > "$out/db-image.txt"
export TENSEKAI_BENCH_USER=tensekai_ci TENSEKAI_BENCH_PASSWORD=tensekai-runtime-ci-test-only TENSEKAI_BENCH_SEED=disposable-only TENSEKAI_BENCH_PERSISTENT=0
"$php" -n applications/mysql-benchmark/seed.php

