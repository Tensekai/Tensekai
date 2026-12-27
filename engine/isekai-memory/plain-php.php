<?php
declare(strict_types=1);
use Tensekai\Runtime;
if(getenv('GITHUB_ACTIONS')!=='true')throw new RuntimeException('CI only');
require __DIR__.'/../../adapters/runtime/src/Runtime.php';
final class PlainFixture {
    public string $boot;
    public ?string $previous=null;
    public static ?string $marker=null;
    public function __construct(){ $this->boot=bin2hex(random_bytes(12)); }
    private static function db(): PDO {
        $dsn=match(getenv('PLAIN_DB')){
            'mysql'=>'mysql:host=127.0.0.1;port=13306;dbname=tensekai;charset=utf8mb4',
            'pgsql'=>'pgsql:host=127.0.0.1;port=15432;dbname=tensekai;sslmode=disable;client_encoding=UTF8',
            default=>throw new RuntimeException('DB driver')
        };
        return new PDO($dsn,'tensekai','tensekai-ci-only',[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_STRINGIFY_FETCHES=>false,PDO::ATTR_TIMEOUT=>3]);
    }
    private static function json(int $status,array $data):array{
        return [$status,[['Content-Type','application/json']],json_encode($data,JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES)];
    }
    public static function handle(self $app,string $method,string $uri,string $body,array $headers):array{
        $path=parse_url($uri,PHP_URL_PATH);parse_str(parse_url($uri,PHP_URL_QUERY)??'',$q);
        $h=[];foreach($headers as [$name,$value])$h[strtolower($name)]=$value;
        if($path==='/__jit'){
            $op=opcache_get_status(false);return self::json(200,['opcache'=>$op['opcache_enabled']??false,'jit'=>$op['jit']??[]]);
        }
        if($path==='/probe'&&$method==='GET')return self::json(200,['identity'=>null,'scope'=>null,'cookie'=>null,'header'=>null,'boot'=>null,'autoload'=>null]);
        if($path==='/__sandbox/symfony'&&$method==='GET')return self::json(200,['identity'=>null,'header'=>null,'cookie'=>null,'boot'=>null,'autoload'=>null]);
        if($path==='/__sandbox/canary'&&$method==='GET'){
            static $local=null;
            $r=['boot'=>$app->boot,'previous'=>$app->previous,'static'=>self::$marker,'local'=>$local,'global'=>$GLOBALS['plain_marker']??null,'precision'=>ini_get('precision'),'identity'=>$h['x-fixture-identity']??null,'cookie'=>$h['cookie']??null];
            if(isset($q['dirty'])&&is_string($q['dirty'])){
                $app->previous=self::$marker=$local=$GLOBALS['plain_marker']=$q['dirty'];ini_set('precision','9');
            }
            return self::json(200,$r);
        }
        if($path==='/__sandbox/db-isolation'&&$method==='GET'&&getenv('PLAIN_DB')==='pgsql'){
            $db=self::db();
            $previous=$db->query("SELECT NULLIF(current_setting('tensekai.marker',true),'')")->fetchColumn();
            $temp=$db->query("SELECT to_regclass('pg_temp.tensekai_plain_temp') IS NOT NULL")->fetchColumn();
            if(isset($q['dirty'])){
                $db->exec("SET tensekai.marker='dirty'");
                $db->exec('CREATE TEMPORARY TABLE tensekai_plain_temp(value INTEGER)');
                $db->exec('INSERT INTO tensekai_plain_temp VALUES (123)');
            }
            return self::json(200,['previous'=>$previous,'temporary_table'=>(bool)$temp]);
        }
        if($path==='/__sandbox/db-isolation'&&$method==='GET'&&getenv('PLAIN_DB')==='mysql'){
            $db=self::db();
            $previous=$db->query('SELECT @tensekai_plain_marker')->fetchColumn();
            $temp=false;
            try{$db->query('SELECT value FROM tensekai_plain_temp')->fetchColumn();$temp=true;}
            catch(PDOException $e){if($e->getCode()!=='42S02')throw $e;}
            if(isset($q['dirty'])){
                $db->exec("SET @tensekai_plain_marker='dirty'");
                $db->exec('CREATE TEMPORARY TABLE tensekai_plain_temp(value INTEGER)');
                $db->exec('INSERT INTO tensekai_plain_temp VALUES (123)');
            }
            return self::json(200,['previous'=>$previous,'temporary_table'=>$temp]);
        }
        if($method==='GET'&&$path==='/__sandbox/pdo'){
            $db=self::db();
            return self::json(200,['connected'=>true]);
        }
        if($method==='GET'&&$path==='/__sandbox/select-one'){
            $db=self::db();
            return self::json(200,['value'=>(int)$db->query('SELECT 1')->fetchColumn()]);
        }
        if(!in_array($path,['/__sandbox/user','/__sandbox/search','/__sandbox/crud','/__sandbox/count'],true))return self::json(404,['error'=>'not found']);
        if($method!==($path==='/__sandbox/crud'?'POST':'GET'))return self::json(405,['error'=>'method']);
        $db=self::db();
        try {
            if($path==='/__sandbox/user'){
                $s=$db->prepare('SELECT id,name,email FROM users WHERE id=?');$s->execute([(int)($q['id']??123)]);
                $r=$s->fetch(PDO::FETCH_ASSOC);
                if(!$r)return self::json(404,['error'=>'not found']);
                $r['id']=(int)$r['id'];return self::json(200,$r);
            }
            if($path==='/__sandbox/search'){
                $term=$q['search']??'user01';if(!is_string($term)||strlen($term)>32)return self::json(400,['error'=>'invalid search']);
                $s=$db->prepare('SELECT id,name,email FROM users WHERE name LIKE ? ORDER BY id LIMIT 10');$s->execute([$term.'%']);
                $rows=$s->fetchAll(PDO::FETCH_ASSOC);foreach($rows as &$r)$r['id']=(int)$r['id'];unset($r);
                return self::json(200,['users'=>$rows]);
            }
            if($path==='/__sandbox/count')return self::json(200,['writes'=>(int)$db->query('SELECT COUNT(*) FROM bench_writes')->fetchColumn(),'audit'=>(int)$db->query('SELECT COUNT(*) FROM bench_audit')->fetchColumn()]);
            $input=json_decode($body,true);
            if(!is_array($input)||!is_string($input['token']??null)||!preg_match('/^[a-f0-9]{32}$/D',$input['token']))return self::json(400,['error'=>'invalid token']);
            $token=$input['token'];$db->beginTransaction();
            $s=$db->prepare('INSERT INTO bench_writes(token,value) VALUES (?,?)');$s->execute([$token,1]);
            $s=$db->prepare('UPDATE bench_writes SET value=? WHERE token=?');$s->execute([2,$token]);
            $s=$db->prepare('SELECT value FROM bench_writes WHERE token=?');$s->execute([$token]);if((int)$s->fetchColumn()!==2)throw new RuntimeException('CRUD value');
            $s->closeCursor();
            $s=$db->prepare('DELETE FROM bench_writes WHERE token=?');$s->execute([$token]);if($s->rowCount()!==1)throw new RuntimeException('CRUD delete');
            if(($input['rollback']??false)===true){$db->rollBack();return self::json(200,['ok'=>true,'rolled_back'=>true]);}
            $s=$db->prepare('INSERT INTO bench_audit(token) VALUES (?)');$s->execute([$token]);$db->commit();
            return self::json(200,['ok'=>true,'rolled_back'=>false]);
        }finally{if($db->inTransaction())$db->rollBack();}
    }
}
function plain_boot():PlainFixture{return new PlainFixture();}
function tensei_http_dispatch(string $method,string $uri,string $body,array $headers):array{
    return $GLOBALS['plain_runtime']->dispatch($method,$uri,$body,$headers);
}
if(getenv('PLAIN_STOCK')==='1'){
    Runtime::run('plain_boot',[PlainFixture::class,'handle'],'classic');
    return;
}
$GLOBALS['plain_runtime']=Runtime::boot('plain_boot',[PlainFixture::class,'handle']);
if(getenv('TENSEI_RESET_MODE')!=='disposable'){
    for($i=0;$i<64;$i++)tensei_http_dispatch('GET','/probe','',[]);
    tensei_http_dispatch('GET','/__sandbox/canary','',[]);
    tensei_http_dispatch('GET','/__jit','',[]);
    unset($i);
}
