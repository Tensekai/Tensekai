<?php
declare(strict_types=1);

use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Route;
require_once __DIR__.'/database-author.php';

Route::get('/db/user', static function () {
    $author=FixtureDatabaseAuthor::query()->findOrFail(42);
    $row=['id'=>(int)$author->getKey(),'name'=>$author->name];
    if ($row!==['id'=>42,'name'=>'Author 42']) throw new RuntimeException('Unexpected author');
    return response()->json($row);
});
Route::get('/db/search', static function () {
    $rows=DB::table('tensekai_bench_posts as p')
        ->join('tensekai_bench_authors as a','a.id','=','p.author_id')
        ->where('p.id','>=',100)->orderBy('p.id')->limit(25)
        ->get(['p.id','p.title','a.name as author'])
        ->map(static fn($r)=>['id'=>(int)$r->id,'title'=>$r->title,'author'=>$r->author])->all();
    if (count($rows)!==25 || $rows[0]['id']!==100 || $rows[24]['id']!==124) throw new RuntimeException('Unexpected search');
    return response()->json($rows);
});
Route::post('/db/crud', static function () {
    DB::transaction(static function () {
        $id=DB::table('tensekai_bench_writes')->insertGetId(['value'=>'created']);
        if (DB::table('tensekai_bench_writes')->where('id',$id)->update(['value'=>'updated'])!==1
            || DB::table('tensekai_bench_writes')->where('id',$id)->value('value')!=='updated'
            || DB::table('tensekai_bench_writes')->where('id',$id)->delete()!==1) {
            throw new RuntimeException('Unexpected CRUD result');
        }
    });
    return response()->json(['ok'=>true]);
});
Route::post('/__db_rollback', static function () {
    $id=null;
    try {
        DB::transaction(static function () use (&$id) {
            $id=DB::table('tensekai_bench_writes')->insertGetId(['value'=>'rollback']);
            throw new DomainException('fixture rollback');
        });
    } catch (DomainException $e) {
        if ($e->getMessage()!=='fixture rollback') throw $e;
    }
    if ($id===null || DB::transactionLevel()!==0
        || DB::table('tensekai_bench_writes')->where('id',$id)->exists()) {
        throw new RuntimeException('Rollback failed');
    }
    return response()->json(['rollback'=>true,'boot'=>app('fixture.boot'),'autoload'=>app('fixture.autoload')]);
});

// Pooled-only gate: intentionally leave SQL session state behind. The next
// logical PDO lease must have baseline state even when the same worker wins.
Route::post('/__db_pool_isolation', static function () {
    // Warm cleanup disconnects the Laravel Connection's PDO between requests.
    // Use the normal Connection execution path to reconnect, and force the
    // write connection for both statements so the canary tests one lease.
    $db=DB::connection();
    if ($db->getDriverName()==='pgsql') {
        $row=$db->selectOne("SELECT current_setting('application_name') AS marker, current_database() AS db, CASE WHEN to_regclass('pg_temp.tensekai_pool_canary') IS NULL AND NOT EXISTS(SELECT 1 FROM pg_prepared_statements WHERE name='tensekai_pool_probe') AND NOT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid()) AND NOT EXISTS(SELECT 1 FROM pg_listening_channels()) THEN 1 ELSE 0 END AS clean", [], false);
        if ($row===null || $row->marker!=='' || $row->db!=='tensekai_ci' || (int)$row->clean!==1 || $db->transactionLevel()!==0 || $db->getPdo()->inTransaction()) {
            throw new RuntimeException('Dirty PostgreSQL pooled session');
        }
        foreach (["SET application_name='synthetic'","CREATE TEMP TABLE tensekai_pool_canary(v int)","PREPARE tensekai_pool_probe AS SELECT 1","SELECT pg_advisory_lock(941338)","LISTEN tensekai_pool_channel"] as $sql) {
            if (!$db->statement($sql)) throw new RuntimeException('PostgreSQL session canary failed');
        }
        return response()->json(['clean'=>true,'boot'=>app('fixture.boot'),'autoload'=>app('fixture.autoload')]);
    }
    $row=$db->selectOne("SELECT @tensekai_pool_canary AS marker, @@autocommit AS ac, DATABASE() AS db", [], false);
    if ($row===null || $row->marker!==null || (int)$row->ac!==1 || $row->db!=='tensekai_ci') {
        throw new RuntimeException('Dirty pooled session');
    }
    if (!$db->statement("SET @tensekai_pool_canary = 'synthetic'")) {
        throw new RuntimeException('Failed to seed pooled session canary');
    }
    return response()->json(['clean'=>true,'boot'=>app('fixture.boot'),'autoload'=>app('fixture.autoload')]);
});

// A minimal prepared SELECT on a normal Laravel connection. Compared with
// real CRUD this isolates much of the per-logical-connection fixed cost.
Route::get('/db/connect', static function () {
    $row=DB::connection()->selectOne('SELECT 1 AS ok', [], false);
    if ((int)$row->ok!==1) throw new RuntimeException('Unexpected connection probe');
    return response()->json(['ok'=>true]);
});

// Diagnostic only: same Laravel connection, native prepared SQL, exact
// payload and cleanup. Match the binding types and result normalization of
// the ordinary Eloquent/query-builder routes, without hydrating models.
function fixtureRawRead(string $sql,int $key,bool $search): \Illuminate\Http\JsonResponse {
    $stage='connect';$stmt=null;$pdo=null;
    try {
        // Connection::run() does this automatically; raw PDO callers
        // must do it explicitly after the warm adapter disconnects.
        $connection=DB::connection();
        $connection->reconnectIfMissingConnection();
        $pdo=$connection->getPdo();
        if (!$pdo instanceof \PDO) throw new \RuntimeException('Missing raw PDO after reconnect');
        $stage='prepare';$stmt=$pdo->prepare($sql);
        $stage='bind';$stmt->bindValue(1,$key,\PDO::PARAM_INT);
        $stage='execute';$stmt->execute();
        $stage='fetch';
        if ($search) {
            $rows=$stmt->fetchAll(\PDO::FETCH_ASSOC);
            $stage='validate';
            if (count($rows)!==25) throw new \RuntimeException('Unexpected raw search count');
            $result=[];
            foreach ($rows as $i=>$row) {
                $id=100+$i;$author='Author '.(($id-1)%100+1);
                if ((int)($row['id']??0)!==$id || ($row['title']??null)!=='Post '.$id || ($row['author']??null)!==$author)
                    throw new \RuntimeException('Unexpected raw search row');
                $result[]=['id'=>$id,'title'=>$row['title'],'author'=>$row['author']];
            }
        } else {
            $row=$stmt->fetch(\PDO::FETCH_ASSOC);
            $stage='validate';
            if (!is_array($row)||(int)($row['id']??0)!==42||($row['name']??null)!=='Author 42')
                throw new \RuntimeException('Unexpected raw author');
            $result=['id'=>(int)$row['id'],'name'=>$row['name']];
        }
        $stage='close';$stmt->closeCursor();
        $stmt=null;$pdo=null;
        return response()->json($result);
    } catch (\Throwable $e) {
        // Disposable fixture only. No SQL, credentials, exception message,
        // stack trace, or data values in the failure response.
        $state='unknown';$vendor=0;
        if ($e instanceof \PDOException) {
            $raw=(string)($e->errorInfo[0]??$e->getCode());
            if (preg_match('/^[A-Z0-9]{5}$/D',$raw)) $state=$raw;
            $code=$e->errorInfo[1]??0;
            if (is_int($code)&&$code>=0&&$code<=99999) $vendor=$code;
        }
        $stmt=null;$pdo=null;
        return response()->json(['ok'=>false,'stage'=>$stage,'state'=>$state,'vendor'=>$vendor,'kind'=>$e instanceof \PDOException?'pdo':'other'],500);
    }
}
Route::get('/db/user-raw', static fn()=>fixtureRawRead('SELECT id,name FROM tensekai_bench_authors WHERE id=?',42,false));
Route::get('/db/search-raw', static fn()=>fixtureRawRead('SELECT p.id,p.title,a.name AS author FROM tensekai_bench_posts p JOIN tensekai_bench_authors a ON a.id=p.author_id WHERE p.id>=? ORDER BY p.id LIMIT 25',100,true));
Route::get('/__db_connector_baseline', static function () {
    $row=DB::connection()->selectOne("SELECT DATABASE() AS db, @@autocommit AS ac, @@character_set_connection AS cs, @@collation_connection AS col, @@sql_mode AS mode",[],false);
    $expected=['ONLY_FULL_GROUP_BY','STRICT_TRANS_TABLES','NO_ZERO_IN_DATE','NO_ZERO_DATE','ERROR_FOR_DIVISION_BY_ZERO','NO_ENGINE_SUBSTITUTION'];
    $actual=explode(',',$row->mode);sort($actual);sort($expected);
    if ($row->db!=='tensekai_ci'||(int)$row->ac!==1||$row->cs!=='utf8mb4'||$row->col!=='utf8mb4_unicode_ci'||$actual!==$expected) throw new RuntimeException('Connector baseline mismatch');
    return response()->json(['clean'=>true,'boot'=>app('fixture.boot'),'autoload'=>app('fixture.autoload')]);
});

// Warm adapter cleanup acceptance only. The ordinary competitor is not
// asked to execute this deliberately unfinished transaction workload.
Route::post('/__db_cleanup_dirty', static function () {
    $db=DB::connection();
    $db->reconnectIfMissingConnection();
    $db->enableQueryLog();
    $db->beginTransaction();
    $db->beginTransaction();
    $db->table('tensekai_bench_writes')->insert(['value'=>'cleanup-nested']);
    $db->setReadPdo($db->getPdo()); // same object in two slots
    $config=$db->getConfig();
    $direct=new \PDO('mysql:host='.$config['host'].';port='.$config['port'].';dbname='.$config['database'].';charset=utf8mb4',
        $config['username'],$config['password'],[\PDO::ATTR_ERRMODE=>\PDO::ERRMODE_EXCEPTION,\PDO::ATTR_PERSISTENT=>false,\PDO::ATTR_EMULATE_PREPARES=>false]);
    $db->setDirectPdo($direct);
    $direct->beginTransaction();
    $stmt=$direct->prepare('INSERT INTO tensekai_bench_writes (value) VALUES (?)');
    $stmt->execute(['cleanup-direct']);$stmt->closeCursor();$stmt=null;
    if ($db->transactionLevel()!==2 || !$direct->inTransaction() || !$db->getQueryLog()) throw new RuntimeException('Cleanup canary not established');
    return response()->json(['dirty'=>true,'boot'=>app('fixture.boot'),'autoload'=>app('fixture.autoload')]);
});
Route::get('/__db_cleanup_clean', static function () {
    $db=DB::connection();
    $state=[
        'transaction'=>$db->transactionLevel()===0,
        'write'=>$db->getRawPdo()===null,
        'read'=>$db->getRawReadPdo()===null,
        'direct'=>$db->getRawDirectPdo()===null,
        'log'=>$db->getQueryLog()===[],
    ];
    // Fixture-only boolean diagnostic, no SQL, credentials or record values.
    if (in_array(false,$state,true)) return response()->json(['clean'=>false,'checks'=>$state],500);
    $db->disableQueryLog();
    if ($db->table('tensekai_bench_writes')->count()!==0) return response()->json(['clean'=>false,'checks'=>['rollback'=>false]],500);
    return response()->json(['clean'=>true,'boot'=>app('fixture.boot'),'autoload'=>app('fixture.autoload')]);
});
