<?php
declare(strict_types=1);
use Illuminate\Http\Request;
use Illuminate\Contracts\Http\Kernel;
if (getenv('GITHUB_ACTIONS') !== 'true' || getenv('SAKER_FIXTURE_DB') === '1') throw new RuntimeException('CI fixture only');
$root=getenv('TENSEI_APP');
require $root.'/vendor/autoload.php';
$octane=getenv('TENSEI_LARAVEL_OCTANE_PROBE')==='1';
if($octane){
    if(getenv('TENSEI_RESET_MODE')!=='tracked-verified'||getenv('SAKER_COMPARE_OCTANE')!=='1')
        throw new RuntimeException('Octane probe requires verified tracking');
    require __DIR__.'/laravel-octane-probe-client.php';
    $version=ltrim(\Composer\InstalledVersions::getPrettyVersion('laravel/octane')??'','v');
    if($version!=='2.28.0')throw new RuntimeException('Expected pinned Octane');
    $worker=new \Laravel\Octane\Worker(new \Laravel\Octane\ApplicationFactory($root),new TenseiOctaneProbeClient());
    $worker->boot();
    $app=$worker->application();
    if(!$app->getProvider(\Laravel\Octane\OctaneServiceProvider::class))
        throw new RuntimeException('Octane provider not active');
    $GLOBALS['tensei_laravel_octane']=$worker;
    error_log('TENSEI_PROBE_OCTANE_WORKER '.$version);
}else{
    $app=require $root.'/bootstrap/app.php';
    $app->instance('request',Request::create('/'));
    $kernel=$app->make(Kernel::class);
    $kernel->bootstrap();
    $GLOBALS['tensei_laravel_kernel']=$kernel;
}
$app->instance('fixture.boot',bin2hex(random_bytes(8)));
$app->instance('fixture.autoload',bin2hex(random_bytes(8)));
$app->scoped('fixture.scope',static fn()=>request()->header('X-Fixture-Identity'));
$GLOBALS['tensei_laravel_app']=$app;
unset($app,$kernel,$root,$worker,$octane,$version);
function tensei_http_dispatch(string $method,string $uri,string $body,array $headers):array{
    $server=['SERVER_PROTOCOL'=>'HTTP/1.1','SERVER_NAME'=>'localhost','SERVER_PORT'=>80,'HTTP_HOST'=>'localhost','REMOTE_ADDR'=>'127.0.0.1','HTTP_ACCEPT'=>'application/json'];
    $cookies=[];$form=[];
    foreach($headers as [$name,$value]){
        $key=strtoupper(str_replace('-','_',$name));
        if($key==='CONTENT_TYPE'||$key==='CONTENT_LENGTH')$server[$key]=$value;
        else $server['HTTP_'.$key]=$value;
        if($key==='COOKIE')foreach(explode(';',$value) as $part){
            $kv=explode('=',trim($part),2);
            if(count($kv)===2)$cookies[urldecode($kv[0])]=urldecode($kv[1]);
        }
    }
    if($method==='POST'&&str_starts_with($server['CONTENT_TYPE']??'','application/x-www-form-urlencoded'))parse_str($body,$form);
    $request=Request::create($uri,$method,$form,$cookies,[],$server,$body);
    if(isset($GLOBALS['tensei_laravel_octane'])){
        $worker=$GLOBALS['tensei_laravel_octane'];
        $context=new \Laravel\Octane\RequestContext([]);
        try {
            $worker->handle($request,$context);
            if(isset($context->data['error']))throw $context->data['error'];
            return $context->data['result']??throw new RuntimeException('Octane returned no response');
        } finally {
            unset($context,$request);
            $worker->operationReleased();
        }
    }
    $kernel=$GLOBALS['tensei_laravel_kernel'];
    static $detail=null;
    $detail??=getenv('TENSEI_DETAIL')==='1';
    if($detail)$t=hrtime(true);
    $response=$kernel->handle($request);
    if($detail){$handle=hrtime(true)-$t;$t=hrtime(true);}
    $kernel->terminate($request,$response);
    if($detail)$terminate=hrtime(true)-$t;
    $content=$response->getContent();
    if(!is_string($content))throw new RuntimeException('Streaming unsupported');
    $out=[];
    foreach($response->headers->all() as $name=>$values)foreach($values as $value)$out[]=[$name,$value];
    // Fourth field is the existing C profiling contract. Laravel does not
    // call the Symfony fixture reset hook; report zero, not a fabricated count.
    return $detail?[$response->getStatusCode(),$out,$content,[$handle,$terminate,0]]:[$response->getStatusCode(),$out,$content];
}
if(getenv('TENSEI_RESET_MODE')==='disposable')return;
for($i=0;$i<64;$i++){
    [$status,$headers,$body]=tensei_http_dispatch('GET','/probe?bench=1','',[]);
    if($status!==200||$body!=='{"identity":null,"scope":null,"cookie":null,"header":null,"boot":null,"autoload":null}')throw new RuntimeException('neutral prewarm mismatch '.$status.' '.substr($body,0,300));
}
[$status,$headers,$body]=tensei_http_dispatch('GET','/__sandbox/prewarm','',[]);
$row=json_decode($body,true,512,JSON_THROW_ON_ERROR);
if($status!==200||$row['previous_config']!==null||$row['previous_binding']!==null||$row['identity']!==null||!$row['request_binding']||!$row['application_binding'])throw new RuntimeException('neutral sandbox prewarm mismatch');
tensei_http_dispatch('GET','/__jit','',[]);
// The prewarm must not snapshot a resolved request-scoped identity.
// Explicit experimental neutral metadata/service materialization only.
// No user, guard, rendered view, DB connection or application controller is cached.
if(getenv('TENSEI_LARAVEL_NEUTRAL_SERVICES')==='1'){
    foreach(['auth','view','events','router'] as $id){
        if($GLOBALS['tensei_laravel_app']->bound($id))$GLOBALS['tensei_laravel_app']->make($id);
    }
    foreach([\Carbon\Carbon::class,\Carbon\CarbonImmutable::class,\Illuminate\Support\Carbon::class,\Illuminate\Http\JsonResponse::class,\Symfony\Component\HttpFoundation\JsonResponse::class] as $class){
        (new \ReflectionClass($class))->getStaticProperties();
    }
    unset($id,$class);
}
$GLOBALS['tensei_laravel_app']->forgetScopedInstances();
unset($i,$status,$headers,$body,$row);
gc_collect_cycles();
