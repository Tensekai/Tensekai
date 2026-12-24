<?php
declare(strict_types=1);
if(getenv('GITHUB_ACTIONS')!=='true')throw new RuntimeException('CI only');
$GLOBALS['scheduler_boot']=bin2hex(random_bytes(8));
function tensei_http_dispatch(string $method,string $uri,string $body,array $headers):?array {
    $path=parse_url($uri,PHP_URL_PATH);
    static $local=null;
    $previous=$local;
    $local=$path;
    $result=['boot'=>$GLOBALS['scheduler_boot'],'previous'=>$previous];
    if(in_array($path,['/slow','/cancel','/db','/short','/nested','/native-timeout'],true)){
        try{
            $mysql=getenv('PROBE_SCHEDULER_DB')==='mysql';
            $dsn=$mysql?'mysql:host=127.0.0.1;port=13306;dbname=tensekai;charset=utf8mb4':'pgsql:host=127.0.0.1;port=15432;dbname=tensekai;sslmode=disable;client_encoding=UTF8';
            $db=new PDO($dsn,'tensekai','tensekai-ci-only',[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_STRINGIFY_FETCHES=>false,PDO::ATTR_TIMEOUT=>3]);
            $result['marker']=$db->query($mysql?'SELECT @tensekai_marker':"SELECT NULLIF(current_setting('tensekai.marker',true),'')")->fetchColumn();
            if($path==='/nested'){
                error_log('PROBE_SCHEDULER_FIXTURE_NESTED');
                $nested=new Fiber(static function () use ($db,$mysql):int {
                    $db->query($mysql?'SELECT SLEEP(0.04)':'SELECT pg_sleep(0.04)')->fetchColumn();
                    return (int)$db->query('SELECT 1')->fetchColumn();
                });
                $nested->start();
                error_log('PROBE_SCHEDULER_FIXTURE_NESTED_FINISHED');
                if(!$nested->isTerminated())throw new RuntimeException('Nested PDO call reached the scheduler');
                $result['nested']=$nested->getReturn();
            }
            if(in_array($path,['/cancel','/slow','/short','/native-timeout'],true)){
                $db->exec($mysql?"SET @tensekai_marker='dirty'":"SET tensekai.marker='dirty'");
                if($path!=='/short')error_log("PROBE_SCHEDULER_FIXTURE_DIRTY $path");
                $sleep=match($path){'/cancel'=>5,'/short'=>0.04,'/native-timeout'=>35,default=>1.5};
                $db->query($mysql?"SELECT SLEEP($sleep)":"SELECT pg_sleep($sleep)")->fetchColumn();
                $result['done']=true;
            }
            $result['value']=(int)$db->query('SELECT 1')->fetchColumn();
        }catch(PDOException $e){
            // Model a framework that has no buffered reply after a cancelled DB wait.
            if($path==='/cancel')return null;
            if($path==='/native-timeout'){
                $result['timed_out']=true;
                return [200,[['Content-Type','application/json']],json_encode($result,JSON_THROW_ON_ERROR)];
            }
            return [503,[['Content-Type','application/json']],json_encode(['db_error'=>true],JSON_THROW_ON_ERROR)];
        }
    }
    return [200,[['Content-Type','application/json']],json_encode($result,JSON_THROW_ON_ERROR)];
}
