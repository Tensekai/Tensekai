<?php
function isekai_pg_check(bool $ok,string $msg):void{if(!$ok)throw new LogicException($msg);}
function isekai_pg_db(string $password='isekai-ci-password'):PDO{
    return new PDO('pgsql:host=127.0.0.1;port=5432;dbname=isekai;sslmode=disable','isekai',$password,
        [PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5]);
}
$boot=saker_run_once(static function():string{
    if(ini_get('opcache.enable')){
        require_once dirname(__DIR__).'/work.php';
        require_once dirname(__DIR__).'/db-accel.php';
        isekai_pg_check(opcache_is_script_cached(dirname(__DIR__).'/work.php'),'cached work at bootstrap');
    }
    return bin2hex(random_bytes(12));
});
saker_on_request(static function()use($boot):void{
    $action=$_GET['action']??'clean';$token=(int)($_GET['token']??0);
    header('Content-Type: application/json');
    if($action==='ping'){echo '{"ping":true}';return;}
    if($action==='queue')file_put_contents(dirname(__DIR__,2).'/signals/'.$token.'.checkout','1');
    if($action==='bad'||$action==='saturated'){
        try{$p=isekai_pg_db($action==='bad'?'invalid':'isekai-ci-password');}
        catch(PDOException){echo '{"rejected":true}';return;}
        throw new LogicException('unexpected lease');
    }
    $p=isekai_pg_db();
    $accel=null;
    try{
        if(function_exists('isekai_db_accel_sample'))$accel=isekai_db_accel_sample($token);
        $id=(int)$p->query('SELECT pg_backend_pid()')->fetchColumn();
        if($action==='setup'){
            $p->exec('CREATE TABLE IF NOT EXISTS isekai_fixed32_rollback (id bigint PRIMARY KEY)');
        }else{
            $row=$p->query("SELECT current_setting('application_name') = '' AS clean, to_regclass('pg_temp.isekai_private') IS NULL AS temp_clean, NOT EXISTS(SELECT 1 FROM pg_prepared_statements WHERE name='isekai_private') AS prepared_clean, NOT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid()) AS locks_clean, (SELECT count(*) FROM isekai_fixed32_rollback) AS rows")->fetch(PDO::FETCH_ASSOC);
            isekai_pg_check($row['clean']===true&&$row['temp_clean']===true&&$row['prepared_clean']===true&&$row['locks_clean']===true&&(int)$row['rows']===0,'dirty reused PostgreSQL session');
        }
        if($action==='wire_wait'){
            $query=$p->prepare('SELECT CAST(? AS integer) AS token FROM pg_sleep(CAST(? AS double precision))');
            $query->execute([$token, '0']);
            isekai_pg_check((int)$query->fetchColumn()===$token,'initial prepared result');
            $query->closeCursor();
            $signals=dirname(__DIR__,2).'/signals';
            file_put_contents($signals.'/'.$token.'.wire',(string)$id);
            $query->execute([$token, '1.2']);
            isekai_pg_check((int)$query->fetchColumn()===$token,'prepared result after I/O wait');
            $query->closeCursor();
            unset($query);
            try {
                $p->query('SELECT isekai_missing_test_column');
                throw new LogicException('expected SQL error');
            } catch (PDOException $e) {
                isekai_pg_check($e->getCode()==='42703' && str_contains($e->getMessage(), 'isekai_missing_test_column'), 'SQLSTATE or diagnostic changed');
            }
        }
        if($action==='hold'){
            $p->exec("SET application_name='private_".$token."'; CREATE TEMP TABLE isekai_private (v int); PREPARE isekai_private AS SELECT 1");
            $p->query('SELECT pg_advisory_lock('.$token.')')->closeCursor();
            $p->beginTransaction();
            $p->exec('INSERT INTO isekai_fixed32_rollback VALUES ('.$token.')');
            $p->exec('INSERT INTO isekai_private VALUES ('.$token.')');
            $signals=dirname(__DIR__,2).'/signals';
            file_put_contents($signals.'/'.$token.'.ready',(string)$id);
            try{
                isekai_pg_check(Fiber::suspend(1800)===true,'resume');
                isekai_pg_check((int)$p->query('SELECT pg_backend_pid()')->fetchColumn()===$id,'lease changed');
                isekai_pg_check($p->query("SELECT current_setting('application_name')")->fetchColumn()==='private_'.$token,'application name crossed');
                isekai_pg_check((int)$p->query('SELECT v FROM isekai_private')->fetchColumn()===$token,'temp state crossed');
                isekai_pg_check($p->inTransaction(),'transaction crossed');
                if($accel!==null){
                    $after=isekai_db_accel_sample($token);
                    isekai_pg_check($after['sum']===$accel['sum'],'accelerated computation crossed');
                    $accel=$after;
                }
            }finally{
                // Leave dirty session for the real PDO destructor/pool reset.
                unset($p);
                file_put_contents($signals.'/'.$token.'.done','1');
            }
        }
    }finally{unset($p);}
    $result=['pid'=>$id,'boot'=>$boot,'token'=>$token];
    if($accel!==null)$result['accel']=$accel;
    echo json_encode($result,JSON_THROW_ON_ERROR);
},true);
