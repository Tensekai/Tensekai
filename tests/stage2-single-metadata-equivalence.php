<?php
declare(strict_types=1);
require $argv[1];
$baseline=file_get_contents($argv[2]);
$baseline=str_replace('final class SnapshotDispatcher','final class SnapshotDispatcherBaseline',$baseline,$n);
if($n!==1)throw new RuntimeException('Baseline class anchor');
$tmp=tempnam(sys_get_temp_dir(),'stage2-baseline-');
file_put_contents($tmp,$baseline);require $tmp;unlink($tmp);
require $argv[3];
$app=new \Illuminate\Foundation\Application();
$kernel=new class($app) implements \Illuminate\Contracts\Http\Kernel{
    public function __construct(private $app){}
    public function bootstrap(){}
    public function getApplication(){return $this->app;}
    public function terminate($request,$response){}
    public function handle($request){
        $headers=$request->headers->all();ksort($headers);
        return new \Illuminate\Http\JsonResponse([
            'method'=>$request->getMethod(),'uri'=>$request->getRequestUri(),'host'=>$request->getHost(),
            'scheme'=>$request->getScheme(),'headers'=>$headers,'query'=>$request->query->all(),
            'form'=>$request->request->all(),'cookies'=>$request->cookies->all(),'body'=>$request->getContent(),
            'server'=>$_SERVER,'get'=>$_GET,'post'=>$_POST,'cookie'=>$_COOKIE,'files'=>$_FILES,'request'=>$_REQUEST
        ]);
    }
};
$common=['REQUEST_METHOD'=>'GET','REQUEST_URI'=>'/probe','QUERY_STRING'=>'',
    'SERVER_PROTOCOL'=>'HTTP/1.1','SERVER_NAME'=>'localhost','SERVER_PORT'=>'80','REQUEST_SCHEME'=>'http',
    'REMOTE_ADDR'=>'127.0.0.1','HTTP_HOST'=>'localhost','HTTP_ACCEPT'=>'application/json','HTTP_COOKIE'=>'',
    'CONTENT_TYPE'=>'','CONTENT_LENGTH'=>'0'];
$cases=[
    ['GET','/probe?x=1&nest%5Bx%5D=y','',['QUERY_STRING'=>'x=1&nest%5Bx%5D=y']],
    ['GET','/probe','',['HTTP_COOKIE'=>'foo=one%20two; foo=duplicate; bar=2','HTTP_X_CUSTOM'=>'a, b']],
    ['POST','/probe?x=query','x=post&nested%5Bz%5D=1',['QUERY_STRING'=>'x=query','CONTENT_TYPE'=>'application/x-www-form-urlencoded; charset=UTF-8','CONTENT_LENGTH'=>'23','HTTP_CONTENT_LENGTH'=>'23','HTTP_COOKIE'=>'x=cookie']],
    ['PATCH','/probe','x=post',['CONTENT_TYPE'=>'application/x-www-form-urlencoded','CONTENT_LENGTH'=>'6']],
    ['POST','/probe','{"x":1}',['CONTENT_TYPE'=>'application/json','CONTENT_LENGTH'=>'7','HTTP_AUTHORIZATION'=>'Bearer sample-token']],
    ['GET','/probe','',['HTTP_AUTHORIZATION'=>'Basic '.base64_encode('dummy:sample'),'HTTP_PHP_AUTH_USER'=>'client-header']],
    ['GET','/probe','',['HTTP_AUTHORIZATION'=>'Digest username="sample"']],
    ['GET','/probe','',['HTTP_HOST'=>'example.test:443','HTTPS'=>'on','SERVER_PORT'=>'443','REQUEST_SCHEME'=>'https']],
    ['GET','/probe','',['HTTP_COOKIE'=>'array%5B0%5D=value']],
    ['POST','/probe','',['CONTENT_TYPE'=>'multipart/mixed']],
];
$initial=[$_SERVER,$_GET,$_POST,$_COOKIE,$_FILES,$_REQUEST];
foreach($cases as $i=>[$method,$uri,$body,$extra]){
    $server=array_replace($common,['REQUEST_METHOD'=>$method,'REQUEST_URI'=>$uri],$extra);
    $headers=[];
    foreach($server as $name=>$value){
        if($value==='')continue;
        if($name==='CONTENT_LENGTH'||$name==='CONTENT_TYPE')$headers[]=[strtolower(str_replace('_','-',$name)),$value];
        elseif(str_starts_with($name,'HTTP_'))$headers[]=[strtolower(str_replace('_','-',substr($name,5))),$value];
    }
    $old=\Tensekai\Adapters\Laravel\SnapshotDispatcherBaseline::dispatch($app,$kernel,$method,$uri,$body,$headers,$server);
    if($initial!==[$_SERVER,$_GET,$_POST,$_COOKIE,$_FILES,$_REQUEST])throw new RuntimeException("Baseline globals case $i");
    $new=\Tensekai\Adapters\Laravel\SnapshotDispatcher::dispatch($app,$kernel,$method,$uri,$body,$headers,$server,false,true);
    if($initial!==[$_SERVER,$_GET,$_POST,$_COOKIE,$_FILES,$_REQUEST])throw new RuntimeException("Optimized globals case $i");
    $aliases=['HTTP_CONTENT_LENGTH','HTTP_CONTENT_TYPE','HTTP_PHP_AUTH_USER','HTTP_PHP_AUTH_PW','HTTP_PHP_AUTH_DIGEST','PHP_AUTH_USER','PHP_AUTH_PW','PHP_AUTH_DIGEST','REDIRECT_HTTP_AUTHORIZATION'];
    $singleHeaders=array_intersect_key($server,array_fill_keys($aliases,true))===[]?[]:$headers;
    $single=\Tensekai\Adapters\Laravel\SnapshotDispatcher::dispatch($app,$kernel,$method,$uri,$body,$singleHeaders,$server,false,true);
    if($single!==$new||$initial!==[$_SERVER,$_GET,$_POST,$_COOKIE,$_FILES,$_REQUEST])throw new RuntimeException("Single canonical metadata case $i");
    if($old!==$new)throw new RuntimeException("Metadata equivalence case $i: ".json_encode([$old,$new],JSON_THROW_ON_ERROR));
}
echo "CANONICAL_METADATA_EQUIVALENCE_OK cases=".count($cases)."\n";

try {
    \Tensekai\Adapters\Laravel\SnapshotDispatcher::dispatch($app,$kernel,'GET','/probe','',[],$common,false,true,true);
    throw new \LogicException('Native restore accepted outside the engine');
} catch (\RuntimeException $e) {
    if($e->getMessage()!=='Native world restoration required')throw $e;
}
echo "NATIVE_RESTORE_REQUIRES_QUALIFIED_WORLD_OK\n";
