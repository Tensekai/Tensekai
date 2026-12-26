<?php
function dual_check(bool $ok,string $msg):void{if(!$ok)throw new LogicException($msg);}
function dual_pg(string $password='isekai-ci-password'):PDO{
    return new PDO('pgsql:host=127.0.0.1;port=5432;dbname=isekai;sslmode=disable','isekai',$password,
        [PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5]);
}
function dual_mysql(string $password='isekai-ci-password'):PDO{
    return new PDO('mysql:host=127.0.0.1;port=3306;dbname=isekai;charset=utf8mb4','isekai',$password,
        [PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_PERSISTENT=>false]);
}
$boot=saker_run_once(static function():string{
    if(ini_get('opcache.enable')){
        require_once dirname(__DIR__).'/work.php';
        require_once dirname(__DIR__).'/db-accel.php';
        dual_check(opcache_is_script_cached(dirname(__DIR__).'/work.php'),'cached work at bootstrap');
    }
    return bin2hex(random_bytes(12));
});
saker_on_request(static function()use($boot):void{
    $action=$_GET['action']??'clean';$token=(int)($_GET['token']??0);
    header('Content-Type: application/json');
    if($action==='ping'){echo '{"ping":true}';return;}
    if(in_array($action,['queue-pg','queue-mysql'],true))file_put_contents(dirname(__DIR__,2).'/signals/'.$token.'.checkout','1');
    if(in_array($action,['bad','saturated','bad-pg','saturated-pg'],true)){
        $pg=str_ends_with($action,'-pg');$bad=str_starts_with($action,'bad');
        try{$p=$pg?dual_pg($bad?'invalid':'isekai-ci-password'):dual_mysql($bad?'invalid':'isekai-ci-password');}
        catch(PDOException $e){
            if(!$pg)dual_check((int)($e->errorInfo[1]??0)===($bad?1045:2002),'unexpected MySQL lease error');
            echo '{"rejected":true}';return;
        }
        throw new LogicException('unexpected lease');
    }
    $p=null;$m=null;$accel=null;$pid=0;$mid=0;
    try{
        // Deliberately reverse checkout order between concurrent worlds.
        if($token%2===0){if(!in_array($action,['mysql-only','queue-mysql'],true))$p=dual_pg();if(!in_array($action,['pg-only','queue-pg'],true))$m=dual_mysql();}
        else{if(!in_array($action,['pg-only','queue-pg'],true))$m=dual_mysql();if(!in_array($action,['mysql-only','queue-mysql'],true))$p=dual_pg();}
        if($p)$pid=(int)$p->query('SELECT pg_backend_pid()')->fetchColumn();
        if($m)$mid=(int)$m->query('SELECT CONNECTION_ID()')->fetchColumn();
        if(function_exists('isekai_db_accel_sample'))$accel=isekai_db_accel_sample($token);
        if($action==='setup'){
            $p->exec('CREATE TABLE IF NOT EXISTS isekai_dual_rollback (id bigint PRIMARY KEY)');
            $m->exec('CREATE TABLE IF NOT EXISTS isekai_dual_rollback (id bigint PRIMARY KEY) ENGINE=InnoDB');
        }else{
            if($p){
                $r=$p->query("SELECT current_setting('application_name')='' AS clean,to_regclass('pg_temp.isekai_private') IS NULL AS temp_clean,NOT EXISTS(SELECT 1 FROM pg_prepared_statements WHERE name='isekai_private') AS prepared_clean,NOT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid()) AS locks_clean,(SELECT count(*) FROM isekai_dual_rollback) AS rows")->fetch(PDO::FETCH_ASSOC);
                dual_check($r['clean']===true&&$r['temp_clean']===true&&$r['prepared_clean']===true&&$r['locks_clean']===true&&(int)$r['rows']===0,'dirty PG lease');
            }
            if($m){
                $r=$m->query("SELECT DATABASE(),@isekai_private,@@autocommit,@@character_set_connection,(SELECT count(*) FROM isekai_dual_rollback)")->fetch(PDO::FETCH_NUM);
                dual_check($r[0]==='isekai'&&$r[1]===null&&(int)$r[2]===1&&$r[3]==='utf8mb4'&&(int)$r[4]===0,'dirty MySQL lease');
                try{$m->query('SELECT v FROM isekai_private');throw new LogicException('temporary table leaked');}
                catch(PDOException $e){dual_check($e->getCode()==='42S02','wrong temp-table error');}
                foreach([101,102,201,301,302,401,402] as $t){
                    $owner=$m->query("SELECT IS_USED_LOCK('isekai_dual_".$t."')")->fetchColumn();
                    dual_check($owner===null||(int)$owner!==$mid,'named lock leaked');
                }
                $st=$m->prepare('SELECT CAST(? AS SIGNED)+1');$st->execute([41]);dual_check((int)$st->fetchColumn()===42,'native prepare');unset($st);
            }
        }
        if(in_array($action,['hold','pg-only','mysql-only'],true)){
            if($p){
                $p->exec("SET application_name='private_".$token."'; CREATE TEMP TABLE isekai_private (v int); PREPARE isekai_private AS SELECT 1");
                $p->query('SELECT pg_advisory_lock('.$token.')')->closeCursor();
                $p->beginTransaction();$p->exec('INSERT INTO isekai_dual_rollback VALUES ('.$token.')');
                $p->exec('INSERT INTO isekai_private VALUES ('.$token.')');
            }
            if($m){
                $m->exec('SET @isekai_private='.$token);
                $m->exec('CREATE TEMPORARY TABLE isekai_private (v int)');
                dual_check((int)$m->query("SELECT GET_LOCK('isekai_dual_".$token."',0)")->fetchColumn()===1,'named lock');
                $m->beginTransaction();$m->exec('INSERT INTO isekai_dual_rollback VALUES ('.$token.')');
                $m->exec('INSERT INTO isekai_private VALUES ('.$token.')');
            }
            $signals=dirname(__DIR__,2).'/signals';
            file_put_contents($signals.'/'.$token.'.tmp',json_encode([$pid,$mid],JSON_THROW_ON_ERROR));
            rename($signals.'/'.$token.'.tmp',$signals.'/'.$token.'.ready');
            try{
                dual_check(Fiber::suspend(1800)===true,'resume');
                if($p)dual_check((int)$p->query('SELECT pg_backend_pid()')->fetchColumn()===$pid&&$p->query("SELECT current_setting('application_name')")->fetchColumn()==='private_'.$token&&(int)$p->query('SELECT v FROM isekai_private')->fetchColumn()===$token&&$p->inTransaction(),'PG state crossed');
                if($m)dual_check((int)$m->query('SELECT CONNECTION_ID()')->fetchColumn()===$mid&&(int)$m->query('SELECT @isekai_private')->fetchColumn()===$token&&(int)$m->query('SELECT v FROM isekai_private')->fetchColumn()===$token&&$m->inTransaction(),'MySQL state crossed');
                if($accel!==null){$after=isekai_db_accel_sample($token);dual_check($after['sum']===$accel['sum'],'accelerated computation crossed');$accel=$after;}
            }finally{
                unset($p,$m);file_put_contents($signals.'/'.$token.'.done','1');
            }
        }
    }finally{unset($p,$m);}
    $result=['pid'=>$pid,'mid'=>$mid,'boot'=>$boot,'token'=>$token];
    if($accel!==null)$result['accel']=$accel;
    echo json_encode($result,JSON_THROW_ON_ERROR);
},true);
