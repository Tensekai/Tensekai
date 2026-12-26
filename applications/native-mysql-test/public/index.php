<?php
declare(strict_types=1);
header('Content-Type: application/json');
function db(?string $password=null, array $options=[]):PDO {
    return new PDO(getenv('PHRUNNER_BENCH_DSN'),getenv('PHRUNNER_BENCH_USER'),$password??getenv('PHRUNNER_BENCH_PASSWORD'),
        $options+[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_PERSISTENT=>false]);
}
function check(bool $ok,string $message):void {if(!$ok)throw new RuntimeException($message);}
try {
    $path=parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH);
    if($path==='/bad-password'){
        try{db('incorrect-password');throw new RuntimeException('incorrect password accepted');}
        catch(PDOException $e){check((int)($e->errorInfo[1]??0)===1045,'expected access denied');}
        echo '{"ok":true}';return;
    }
    if($path==='/bad-user'){
        try{new PDO(getenv('PHRUNNER_BENCH_DSN'),'incorrect-user',getenv('PHRUNNER_BENCH_PASSWORD'));throw new RuntimeException('wrong user accepted');}
        catch(PDOException $e){check((int)($e->errorInfo[1]??0)===1045,'expected access denied');}
        echo '{"ok":true}';return;
    }
    if($path==='/bad-schema'){
        $dsn=preg_replace('/dbname=[^;]*/','dbname=incorrect_schema',getenv('PHRUNNER_BENCH_DSN'));
        try{new PDO($dsn,getenv('PHRUNNER_BENCH_USER'),getenv('PHRUNNER_BENCH_PASSWORD'));throw new RuntimeException('wrong schema accepted');}
        catch(PDOException $e){check((int)($e->errorInfo[1]??0)===1045,'expected access denied');}
        echo '{"ok":true}';return;
    }
    if($path==='/persistent-refused'){
        try{db(null,[PDO::ATTR_PERSISTENT=>true]);throw new RuntimeException('persistent PDO accepted');}
        catch(PDOException $e){}
        echo '{"ok":true}';return;
    }
    $p=db();
    check($p->getAttribute(PDO::ATTR_PERSISTENT)===false,'PDO was made persistent');
    $id=(int)$p->query('SELECT CONNECTION_ID()')->fetchColumn();
    $q='SELECT DATABASE(),@@character_set_client,@@character_set_connection,@@character_set_results,@@collation_connection,@@autocommit,@@sql_mode,@@time_zone';

    // Destructive fault-injection fixture, used only by the disposable CI runner.
    if($path==='/fault-prepare'){
        $p->exec('DROP TABLE IF EXISTS tensekai_native_fault');
        $p->exec('CREATE TABLE tensekai_native_fault (id INT PRIMARY KEY, payload VARCHAR(32)) ENGINE=InnoDB');
        echo json_encode(['id'=>$id]);return;
    }
    if($path==='/fault-transaction'){
        $p->beginTransaction();
        $p->exec("INSERT INTO tensekai_native_fault VALUES (1,'must rollback')");
        $p->exec("SET @tensekai_native_fault='must disappear'");
        try{
            $p->query('SELECT SLEEP(15)')->fetchColumn();
        }catch(PDOException $e){
            echo json_encode(['id'=>$id,'failed'=>true]);return;
        }
        throw new RuntimeException('interrupted query unexpectedly succeeded');
    }
    if($path==='/fault-recover'){
        check($p->query('SELECT @tensekai_native_fault')->fetchColumn()===null,'failed session variable leaked');
        check((int)$p->query('SELECT COUNT(*) FROM tensekai_native_fault')->fetchColumn()===0,'failed transaction committed');
        $p->beginTransaction();
        // Same PK proves the old transaction no longer owns the row lock.
        $p->exec("INSERT INTO tensekai_native_fault VALUES (1,'recovered')");
        $p->commit();
        echo json_encode(['id'=>$id,'ok'=>true]);return;
    }

    if($path==='/fault-commit'){
        $p->beginTransaction();
        $p->exec("INSERT INTO tensekai_native_fault VALUES (1,'committed')");
        try{$p->commit();}
        catch(PDOException $e){echo json_encode(['id'=>$id,'failed'=>true]);return;}
        throw new RuntimeException('lost acknowledgement unexpectedly succeeded');
    }
    if($path==='/fault-commit-verify'){
        check((int)$p->query('SELECT COUNT(*) FROM tensekai_native_fault')->fetchColumn()===1,'unexpected replay or lost committed row');
        check($p->query('SELECT payload FROM tensekai_native_fault WHERE id=1')->fetchColumn()==='committed','commit not persisted');
        echo json_encode(['id'=>$id,'ok'=>true]);return;
    }
    if($path==='/fault-verify'){
        check($p->query('SELECT payload FROM tensekai_native_fault WHERE id=1')->fetchColumn()==='recovered','recovered commit missing');
        check((int)$p->query('SELECT COUNT(*) FROM tensekai_native_fault')->fetchColumn()===1,'unexpected replay or extra row');
        $p->exec('DROP TABLE tensekai_native_fault');
        echo json_encode(['id'=>$id,'ok'=>true]);return;
    }
    if($path==='/metadata'){
        check(str_starts_with($p->getAttribute(PDO::ATTR_SERVER_VERSION),'8.4.'),'unexpected MySQL server version');
        check($p->getAttribute(PDO::ATTR_SERVER_VERSION)===$p->query('SELECT VERSION()')->fetchColumn(),'server metadata mismatch');
        echo json_encode(['id'=>$id,'ok'=>true]);return;
    }
    if($path==='/mutate'){
        $baseline=$p->query($q)->fetch(PDO::FETCH_NUM);
        $p->exec('DROP TABLE IF EXISTS tensekai_native_test');
        $p->exec('CREATE TABLE tensekai_native_test (id INT PRIMARY KEY, payload VARBINARY(64)) ENGINE=InnoDB');
        $p->exec("SET @tensekai_native_secret='must disappear'");
        $p->exec('CREATE TEMPORARY TABLE tensekai_native_temp(id INT)');
        $p->exec("SET time_zone='+03:00'");
        check((int)$p->query("SELECT GET_LOCK('tensekai_native_reset_lock',0)")->fetchColumn()===1,'named lock not acquired');
        $p->exec("SET NAMES latin1");
        $p->exec("USE information_schema");
        $p->exec("USE tensekai_ci");
        $p->beginTransaction();
        $st=$p->prepare('INSERT INTO tensekai_native_test VALUES (?,?)');
        $st->execute([1,"binary\0value"]);$st=null;
        $p->exec("USE information_schema");
        echo json_encode(['id'=>$id,'baseline'=>$baseline]);return;
    }
    if($path==='/verify'){
        check($p->query('SELECT @tensekai_native_secret')->fetchColumn()===null,'variable leaked');
        check((int)$p->query("SELECT IS_FREE_LOCK('tensekai_native_reset_lock')")->fetchColumn()===1,'named lock leaked');
        check((int)$p->query('SELECT COUNT(*) FROM tensekai_native_test')->fetchColumn()===0,'transaction leaked');
        try{$p->query('SELECT * FROM tensekai_native_temp');throw new RuntimeException('temp table leaked');}
        catch(PDOException $e){check($e->getCode()==='42S02','wrong SQLSTATE');}
        $st=$p->prepare('WITH x AS (SELECT CAST(? AS BINARY) AS b) SELECT b FROM x');
        $st->execute(["binary\0value"]);check($st->fetchColumn()==="binary\0value",'native prepare mismatch');
        $st=null;$p->exec('DROP TABLE tensekai_native_test');
        echo json_encode(['id'=>$id,'baseline'=>$p->query($q)->fetch(PDO::FETCH_NUM)]);return;
    }
    if($path==='/large'){
        // Both directions exceed the 64 KiB duplex and 16 KiB backend buffer.
        $payload=str_repeat("a\0b\xff",65536);
        $p->setAttribute(PDO::MYSQL_ATTR_USE_BUFFERED_QUERY,false);
        $st=$p->prepare('SELECT CAST(? AS BINARY)');
        $st->execute([$payload]);
        check($st->fetchColumn()===$payload,'large binary payload mismatch');
        $st->closeCursor();$st=null;
        check((int)$p->query('SELECT 7')->fetchColumn()===7,'following query failed');
        echo json_encode(['ok'=>true,'id'=>$id,'bytes'=>strlen($payload)]);return;
    }
    if($path==='/stress'){
        check($p->query('SELECT @tensekai_native_token')->fetchColumn()===null,'prior request token leaked');
        $token=(string)($_GET['token']??'');
        $st=$p->prepare('SET @tensekai_native_token = ?');$st->execute([$token]);$st=null;
        check($p->query('SELECT @tensekai_native_token')->fetchColumn()===$token,'wrong request token');
        echo json_encode(['id'=>$id,'token'=>$token]);return;
    }
    http_response_code(404);echo '{}';
} catch(Throwable $e){
    http_response_code(500);error_log('MYSQL_NATIVE_TEST_FAIL '.get_class($e).' code='.$e->getCode());echo '{"ok":false}';
}
