<?php
declare(strict_types=1);
if(getenv('GITHUB_ACTIONS')!=='true')throw new RuntimeException('CI only');
$GLOBALS['scheduler_boot']=bin2hex(random_bytes(8));
function tensei_http_dispatch(string $method,string $uri,string $body,array $headers):array {
    $path=parse_url($uri,PHP_URL_PATH);
    static $local=null;
    $previous=$local;
    $local=$path;
    $result=['boot'=>$GLOBALS['scheduler_boot'],'previous'=>$previous];
    if(in_array($path,['/slow','/cancel','/db','/short'],true)){
        try{
            $db=new PDO('pgsql:host=127.0.0.1;port=15432;dbname=tensekai;sslmode=disable;client_encoding=UTF8',
                'tensekai','tensekai-ci-only',[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_STRINGIFY_FETCHES=>false,PDO::ATTR_TIMEOUT=>3]);
            $result['marker']=$db->query("SELECT NULLIF(current_setting('tensekai.marker',true),'')")->fetchColumn();
            if($path==='/cancel'||$path==='/slow'||$path==='/short'){
                $db->exec("SET tensekai.marker='dirty'");
                $sleep=match($path){'/cancel'=>5,'/short'=>0.04,default=>1.5};
                $db->query("SELECT pg_sleep($sleep)")->fetchColumn();
                $result['done']=true;
            }
            $result['value']=(int)$db->query('SELECT 1')->fetchColumn();
        }catch(PDOException $e){
            return [503,[['Content-Type','application/json']],json_encode(['db_error'=>true],JSON_THROW_ON_ERROR)];
        }
    }
    return [200,[['Content-Type','application/json']],json_encode($result,JSON_THROW_ON_ERROR)];
}
