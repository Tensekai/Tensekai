#!/usr/bin/env bash
set -euo pipefail
framework="$1"; driver="$2"; runtime="$3"; out="$4"
php="$runtime/php"
export SAKER_FIXTURE_DB=1
export SAKER_FIXTURE_DB_ENGINE="$driver"
mkdir -p "$RUNNER_TEMP/vendor" "$out"
case "$framework" in
 laravel) packages='"laravel/framework":"13.46.0","laravel/octane":"2.28.0","cairophp/laravel":"0.4.0"';;
 symfony) packages='"symfony/framework-bundle":"8.2.1","symfony/runtime":"8.2.1","doctrine/dbal":"^4.3"';;
 *) exit 2;;
esac
printf '{"name":"tensekai/sql-comparison","require":{%s},"config":{"platform":{"php":"8.5.13"},"allow-plugins":{"symfony/runtime":true}}}\n' "$packages" > "$RUNNER_TEMP/vendor/composer.json"
"$php" -n "$(command -v composer)" --working-dir="$RUNNER_TEMP/vendor" install --no-dev --no-interaction --prefer-dist
cp "$RUNNER_TEMP/vendor/composer.lock" "$out/composer.lock"
python3 "tests/${framework}_native_lifecycle.py" --vendor "$RUNNER_TEMP/vendor/vendor" --export-app "$RUNNER_TEMP/framework-app" --output "$out/fixture"
# Check effective path caching on the same PHP requests that prove tracing JIT.
python3 - "$framework" "$RUNNER_TEMP/framework-app" <<'PYSQL'
from pathlib import Path
import sys
name,root=sys.argv[1:]
p=Path(root)/('bootstrap/app.php' if name=='laravel' else 'Kernel.php')
s=p.read_text()
needle="'jit'=>is_array($status)?($status['jit']??null):null"
assert s.count(needle)==1
fields=",'realpath_limit'=>ini_get('realpath_cache_size'),'realpath_before'=>$realpathBefore,'realpath_after'=>$realpathAfter,'realpath_resolved'=>$realpathResolved,'open_basedir'=>ini_get('open_basedir')"
status='$status=opcache_get_status(false);'
assert s.count(status)==1
s=s.replace(status,status+"""
            $realpathBefore=realpath_cache_size();
            $realpathResolved=realpath(__DIR__.'/./'.basename(__FILE__))!==false;
            $realpathAfter=realpath_cache_size();""")
p.write_text(s.replace(needle,needle+fields))
PYSQL
if [[ "$framework" == laravel ]]; then
 cp "$RUNNER_TEMP/framework-app/vendor/cairophp/laravel/stubs/server.php" "$RUNNER_TEMP/framework-app/server.php"
 cp "$RUNNER_TEMP/framework-app/vendor/cairophp/laravel/config/cairo.php" "$RUNNER_TEMP/framework-app/config/cairo.php"
 sed -i "s/'max_requests' => 500/'max_requests' => 0/" "$RUNNER_TEMP/framework-app/config/cairo.php"
 grep -q "'max_requests' => 0" "$RUNNER_TEMP/framework-app/config/cairo.php"
fi
# Same source fixture and dispatch as pinned no-SQL run. Explicitly opt into
# disposable DB routes; no framework source changes, no prewarming SQL handles.
sed "s/getenv('SAKER_FIXTURE_DB') === '1'/getenv('SAKER_FIXTURE_DB') !== '1'/;s/getenv('SAKER_FIXTURE_DB')==='1'/getenv('SAKER_FIXTURE_DB')!=='1'/" "experiments/isekai-memory/$framework.php" > "$RUNNER_TEMP/framework-sql-bootstrap.php"
grep -q "GITHUB_ACTIONS.*SAKER_FIXTURE_DB.*!==.*1" "$RUNNER_TEMP/framework-sql-bootstrap.php"
if [[ "$framework" == laravel ]]; then
 # Keep the application's established, explicit SQL lifecycle (including
 # nested rollback, PDO release, purge), not just the engine lease assertion.
 cp benchmarks/fixtures/laravel-sql-lifecycle.php "$RUNNER_TEMP/laravel-sql-lifecycle.php"
 python3 - "$RUNNER_TEMP/framework-sql-bootstrap.php" <<'INNER'
from pathlib import Path
import sys
p=Path(sys.argv[1]);s=p.read_text()
assert '$kernel=$app->make(Kernel::class);' in s
s=s.replace("require $root.'/vendor/autoload.php';","require $root.'/vendor/autoload.php';\nrequire __DIR__.'/laravel-sql-lifecycle.php';")
a="""    $response=$kernel->handle($request);
    if($detail){$handle=hrtime(true)-$t;$t=hrtime(true);}
    $kernel->terminate($request,$response);"""
b="""    try {
        $response=$kernel->handle($request);
        if($detail){$handle=hrtime(true)-$t;$t=hrtime(true);}
        $kernel->terminate($request,$response);
    } finally {
        \Tensekai\Adapters\Laravel\Lifecycle::releaseDatabase($GLOBALS['tensei_laravel_app']);
    }"""
assert a in s
p.write_text(s.replace(a,b))
INNER
fi
"$php" -n -l "$RUNNER_TEMP/framework-sql-bootstrap.php"
case "$driver" in
 mysql)
  docker run -d --name saker-fixture-db --network host -e MYSQL_ROOT_PASSWORD=phrunner-ci-root-only -e MYSQL_DATABASE=phrunner_ci -e MYSQL_USER=phrunner_ci -e MYSQL_PASSWORD=phrunner-ci-test-only mysql:8.4 --bind-address=127.0.0.1 --port=13306 --mysqlx=OFF
  for i in {1..90}; do docker exec saker-fixture-db mysql -N -B -h127.0.0.1 -P13306 -uphrunner_ci -pphrunner-ci-test-only phrunner_ci -e 'SELECT 1' && break; sleep 1; done
  docker exec saker-fixture-db mysql -N -B -uroot -pphrunner-ci-root-only -e 'SELECT VERSION(),@@GLOBAL.innodb_flush_log_at_trx_commit,@@GLOBAL.sync_binlog,@@GLOBAL.log_bin;' | tee "$out/db-durability.tsv"
  test "$(docker exec saker-fixture-db mysql -N -B -uroot -pphrunner-ci-root-only -e "SELECT CONCAT(@@GLOBAL.innodb_flush_log_at_trx_commit,'/',@@GLOBAL.sync_binlog);")" = 1/1
  export PHRUNNER_BENCH_DSN='mysql:host=127.0.0.1;port=13306;dbname=phrunner_ci;charset=utf8mb4'
 ;;
 postgres)
  docker run -d --name saker-fixture-db --network host -e POSTGRES_USER=phrunner_ci -e POSTGRES_PASSWORD=phrunner-ci-test-only -e POSTGRES_DB=phrunner_ci -e 'POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 --auth-local=trust' postgres:17 -c listen_addresses=127.0.0.1 -c port=15432 -c fsync=on -c synchronous_commit=on -c full_page_writes=on
  for i in {1..90}; do docker exec saker-fixture-db pg_isready -h 127.0.0.1 -p 15432 -U phrunner_ci -d phrunner_ci && break; sleep 1; done
  docker exec -e PGPASSWORD=phrunner-ci-test-only saker-fixture-db psql -w -h 127.0.0.1 -p 15432 -U phrunner_ci -d phrunner_ci -Atc "SELECT version(); SELECT current_setting('fsync')||'/'||current_setting('synchronous_commit')||'/'||current_setting('full_page_writes')" | tee "$out/db-durability.tsv"
  grep -Fx on/on/on "$out/db-durability.tsv"
  export PHRUNNER_BENCH_DSN='pgsql:host=127.0.0.1;port=15432;dbname=phrunner_ci;sslmode=disable'
 ;;
 *) exit 2;;
esac
export PHRUNNER_BENCH_USER=phrunner_ci PHRUNNER_BENCH_PASSWORD=phrunner-ci-test-only PHRUNNER_BENCH_SEED=disposable-only PHRUNNER_BENCH_PERSISTENT=0
"$php" -n applications/mysql-benchmark/seed.php
