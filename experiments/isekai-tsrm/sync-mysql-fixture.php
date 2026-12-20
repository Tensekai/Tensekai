<?php
function isekai_mysql_check(bool $ok,string $msg):void{if(!$ok)throw new LogicException($msg);}
function isekai_mysql_db(string $password='isekai-ci-password'):PDO{
    return new PDO('mysql:host=127.0.0.1;port=3306;dbname=isekai;charset=utf8mb4','isekai',$password,
        [PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_PERSISTENT=>false]);
}
$boot=saker_run_once(static function():string{
    if(ini_get('opcache.enable')){
        require_once dirname(__DIR__).'/work.php';
        require_once dirname(__DIR__).'/db-accel.php';
        isekai_mysql_check(opcache_is_script_cached(dirname(__DIR__).'/work.php'),'cached work at bootstrap');
    }
    return bin2hex(random_bytes(12));
});
saker_on_request(static function()use($boot):void{
    $action=$_GET['action']??'clean';$token=(int)($_GET['token']??0);
    header('Content-Type: application/json');
    if($action==='bad'||$action==='saturated'){
        try{$p=isekai_mysql_db($action==='bad'?'invalid':'isekai-ci-password');}
        catch(PDOException $e){
            isekai_mysql_check((int)($e->errorInfo[1]??0)===($action==='bad'?1045:2002),'unexpected lease error');
            echo '{"rejected":true}';return;
        }
        throw new LogicException('unexpected lease');
    }
    if(in_array($action,['bench-zero','bench-pdo','bench-select'],true)){
        if($action!=='bench-zero'){
            $pdo=isekai_mysql_db();
            try{
                if($action==='bench-select')isekai_mysql_check((int)$pdo->query('SELECT 1')->fetchColumn()===1,'select one');
            }finally{unset($pdo);}
        }
        echo json_encode(['token'=>$token,'ok'=>true],JSON_THROW_ON_ERROR);return;
    }
    $p=isekai_mysql_db();
    $accel=null;
    try{
        if(function_exists('isekai_db_accel_sample'))$accel=isekai_db_accel_sample($token);
        $id=(int)$p->query('SELECT CONNECTION_ID()')->fetchColumn();
        isekai_mysql_check($p->getAttribute(PDO::ATTR_PERSISTENT)===false,'PDO must be request local');
        if($action==='setup'){
            $p->exec('CREATE TABLE IF NOT EXISTS isekai_fixed32_mysql_rollback (id bigint PRIMARY KEY) ENGINE=InnoDB');
        }else{
            $row=$p->query("SELECT DATABASE(), @isekai_private, @@autocommit, @@character_set_connection, (SELECT count(*) FROM isekai_fixed32_mysql_rollback)")->fetch(PDO::FETCH_NUM);
            isekai_mysql_check($row[0]==='isekai'&&$row[1]===null&&(int)$row[2]===1&&$row[3]==='utf8mb4'&&(int)$row[4]===0,'dirty reused MySQL session');
            try{$p->query('SELECT v FROM isekai_private');throw new LogicException('temporary table leaked');}
            catch(PDOException $e){isekai_mysql_check($e->getCode()==='42S02','unexpected temporary table error');}
            // The other held lease may own its own lock. Only a lock owned
            // by the session now being reused is forbidden.
            foreach([101,102,201,301,302] as $t){
                $owner=$p->query("SELECT IS_USED_LOCK('isekai_fixed32_".$t."')")->fetchColumn();
                isekai_mysql_check($owner===null||(int)$owner!==$id,'named lock leaked');
            }
            $st=$p->prepare('SELECT CAST(? AS SIGNED)+1');$st->execute([41]);
            isekai_mysql_check((int)$st->fetchColumn()===42,'native prepare failed');unset($st);
        }
        if($action==='sql-wait'||$action==='sql-cancel'){
            $signals=dirname(__DIR__,2).'/signals';
            file_put_contents($signals.'/'.$token.'.query',(string)$id);
            try{
                $sql=$action==='sql-cancel'?'SELECT SLEEP(3), CONNECTION_ID()':'SELECT SLEEP(0.800), CONNECTION_ID()';
                $row=$p->query($sql)->fetch(PDO::FETCH_NUM);
                isekai_mysql_check((int)$row[0]===0&&(int)$row[1]===$id,'query failed or lease changed during wait');
                file_put_contents($signals.'/'.$token.'.query-done',(string)$id);
            }finally{
                if($action==='sql-cancel'){unset($p);file_put_contents($signals.'/'.$token.'.cancelled','1');}
            }
        }
        if($action==='hold'){
            $p->exec("SET @isekai_private=".$token);
            $p->exec('CREATE TEMPORARY TABLE isekai_private (v int)');
            isekai_mysql_check((int)$p->query("SELECT GET_LOCK('isekai_fixed32_".$token."',0)")->fetchColumn()===1,'named lock');
            $p->beginTransaction();
            $p->exec('INSERT INTO isekai_fixed32_mysql_rollback VALUES ('.$token.')');
            $p->exec('INSERT INTO isekai_private VALUES ('.$token.')');
            $signals=dirname(__DIR__,2).'/signals';
            file_put_contents($signals.'/'.$token.'.ready',(string)$id);
            try{
                isekai_mysql_check(Fiber::suspend(1800)===true,'resume');
                isekai_mysql_check((int)$p->query('SELECT CONNECTION_ID()')->fetchColumn()===$id,'lease changed');
                isekai_mysql_check((int)$p->query('SELECT @isekai_private')->fetchColumn()===$token,'session variable crossed');
                isekai_mysql_check((int)$p->query('SELECT v FROM isekai_private')->fetchColumn()===$token,'temp state crossed');
                isekai_mysql_check($p->inTransaction(),'transaction crossed');
                if($accel!==null){
                    $after=isekai_db_accel_sample($token);
                    isekai_mysql_check($after['sum']===$accel['sum'],'accelerated computation crossed');
                    $accel=$after;
                }
            }finally{
                unset($p);
                file_put_contents($signals.'/'.$token.'.done','1');
            }
        }
    }finally{unset($p);}
    $result=['pid'=>$id,'boot'=>$boot,'token'=>$token];
    if($accel!==null)$result['accel']=$accel;
    echo json_encode($result,JSON_THROW_ON_ERROR);
},true);

