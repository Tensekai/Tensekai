<?php
declare(strict_types=1);
function connect(?string $password=null): PDO {
    return new PDO(getenv('TENSEKAI_BENCH_DSN'),getenv('TENSEKAI_BENCH_USER'),$password ?? getenv('TENSEKAI_BENCH_PASSWORD'),[
        PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_PERSISTENT=>false,
    ]);
}
function check(bool $condition,string $message): void {if (!$condition) throw new RuntimeException($message);}
try {connect('wrong-password');throw new RuntimeException('wrong credentials accepted');} catch(PDOException $e) {check((int)($e->errorInfo[1] ?? 0)===1045,'wrong password must produce access denied');}
$a=connect();
$id=(int)$a->query('SELECT CONNECTION_ID()')->fetchColumn();
$a->exec('DROP TABLE IF EXISTS tensekai_wire_test');
$a->exec('CREATE TABLE tensekai_wire_test (id INT PRIMARY KEY, payload VARBINARY(128)) ENGINE=InnoDB');
$a->exec("SET @tensekai_wire_secret='private-token'");
$a->exec('CREATE TEMPORARY TABLE tensekai_wire_temp (id INT)');
$a->beginTransaction();
$st=$a->prepare('INSERT INTO tensekai_wire_test VALUES (?,?)');
$st->execute([1,"binary\0data"]);$st=null;$a=null;
$b=connect();
// The compatibility test starts a one-slot proxy, forcing physical reuse.
check((int)$b->query('SELECT CONNECTION_ID()')->fetchColumn()===$id,'backend socket was not reused');
check($b->query('SELECT @tensekai_wire_secret')->fetchColumn()===null,'session variable leaked');
check((int)$b->query('SELECT COUNT(*) FROM tensekai_wire_test')->fetchColumn()===0,'abandoned transaction leaked');
try {$b->query('SELECT * FROM tensekai_wire_temp');throw new RuntimeException('temporary table leaked');}catch(PDOException $e){check($e->getCode()==='42S02','unexpected missing table SQLSTATE');}
$b->beginTransaction();
$st=$b->prepare('INSERT INTO tensekai_wire_test VALUES (?,?)');$st->execute([2,"binary\0data"]);$st=null;
$b->exec('SAVEPOINT sp');$b->exec("UPDATE tensekai_wire_test SET payload='wrong' WHERE id=2");$b->exec('ROLLBACK TO SAVEPOINT sp');$b->commit();
$st=$b->prepare('WITH items AS (SELECT id,payload FROM tensekai_wire_test) SELECT payload FROM items WHERE id=?');$st->execute([2]);check($st->fetchColumn()==="binary\0data",'binary native prepare/CTE mismatch');$st=null;
try {$b->exec("INSERT INTO tensekai_wire_test VALUES (2,'duplicate')");throw new RuntimeException('duplicate key accepted');}catch(PDOException $e){check($e->getCode()==='23000','SQLSTATE lost');}
$b->exec('DROP TABLE tensekai_wire_test');$b=null;
// State can leak even if no explicit transaction was ever begun.
$c=connect();
$baseline=$c->query('SELECT DATABASE(), @@character_set_client, @@character_set_connection, @@character_set_results, @@collation_connection, @@autocommit, @@sql_mode, @@time_zone')->fetch(PDO::FETCH_NUM);
$c->exec("SET @tensekai_no_tx_secret='not-in-a-transaction'");
$c->exec('CREATE TEMPORARY TABLE tensekai_no_tx_temp (id INT)');
$c->exec("SET time_zone='+03:00'");
$c->exec("SET sql_mode=''");
$c->exec("SET NAMES latin1");
$c->exec('SET autocommit=0');
$c=null;
$d=connect();
check((int)$d->query('SELECT CONNECTION_ID()')->fetchColumn()===$id,'physical connection not reused after state mutation');
check($d->query('SELECT @tensekai_no_tx_secret')->fetchColumn()===null,'nontransactional session variable leaked');
check($d->query('SELECT DATABASE(), @@character_set_client, @@character_set_connection, @@character_set_results, @@collation_connection, @@autocommit, @@sql_mode, @@time_zone')->fetch(PDO::FETCH_NUM)===$baseline,'session defaults leaked');
try {$d->query('SELECT * FROM tensekai_no_tx_temp');throw new RuntimeException('nontransactional temporary table leaked');}catch(PDOException $e){check($e->getCode()==='42S02','unexpected missing table SQLSTATE');}
$d=null;
echo "MYSQL_WIRE_NONTRANSACTIONAL_RESET_OK\n";
echo "MYSQL_WIRE_PDO_OK reuse rollback reset native-prepare binary CTE SQLSTATE savepoint auth\n";
