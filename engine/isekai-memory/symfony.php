<?php
declare(strict_types=1);
use Symfony\Component\HttpFoundation\Request;
if (getenv('GITHUB_ACTIONS') !== 'true' || getenv('TENSEKAI_FIXTURE_DB')==='1') throw new RuntimeException('CI fixture only');
$root=getenv('TENSEI_APP');
require $root.'/vendor/autoload.php';
require $root.'/Kernel.php';
$GLOBALS['tensei_kernel']=new FixtureKernel(bin2hex(random_bytes(8)));
$GLOBALS['tensei_kernel']->boot();
$container=$GLOBALS['tensei_kernel']->getContainer();
$container->get('router')->getMatcher();
$container->get('fixture.unreset');
$container->get('fixture.state');
unset($container,$root);
// Only patched vendor code invokes these hooks, in dedicated F0 runs.
function tensei_f0_add(int $slot,int $ns):void{
    if(isset($GLOBALS['tensei_f0'])){$GLOBALS['tensei_f0'][$slot]+=$ns;$GLOBALS['tensei_f0'][$slot+16]++;}
}
function tensei_http_dispatch(string $method,string $uri,string $body,array $headers):array{
    static $f0=null;$f0??=getenv('TENSEI_F0')==='1';
    if($f0){$GLOBALS['tensei_f0']=array_fill(0,32,0);$f0start=hrtime(true);}
    $server=['SERVER_PROTOCOL'=>'HTTP/1.1','SERVER_NAME'=>'localhost','SERVER_PORT'=>80,'HTTP_HOST'=>'localhost','REMOTE_ADDR'=>'127.0.0.1'];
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
    if($f0){tensei_f0_add(0,hrtime(true)-$f0start);$f0start=hrtime(true);}
    $request=Request::create($uri,$method,$form,$cookies,[],$server,$body);
    if($f0)tensei_f0_add(1,hrtime(true)-$f0start);
    $kernel=$GLOBALS['tensei_kernel'];
    static $detail=null;$detail??=getenv('TENSEI_DETAIL')==='1';
    if($detail){
        $state=$kernel->getContainer()->get('fixture.state');
        $before=$state->tenseiResetCount;$t=hrtime(true);
    }
    $response=$kernel->handle($request);
    if($detail){$handle=hrtime(true)-$t;$t=hrtime(true);}
    if($f0)$f0start=hrtime(true);
    $kernel->terminate($request,$response);
    if($f0){tensei_f0_add(12,hrtime(true)-$f0start);$f0start=hrtime(true);}
    if($detail){$terminate=hrtime(true)-$t;$resets=$state->tenseiResetCount-$before;}
    $content=$response->getContent();
    if(!is_string($content))throw new RuntimeException('Streaming unsupported');
    $out=[];
    foreach($response->headers->all() as $name=>$values)foreach($values as $value)$out[]=[$name,$value];
    if($f0){
        tensei_f0_add(13,hrtime(true)-$f0start);
        $metrics=$GLOBALS['tensei_f0'];unset($GLOBALS['tensei_f0']);
        // Router time is a subset of REQUEST listeners, not additive.
        $metrics[3]-=$metrics[4];
        if($metrics[3]<0)throw new RuntimeException('F0 nested timing mismatch');
        return [$response->getStatusCode(),$out,$content,[$handle,$terminate,$resets],$metrics];
    }
    return $detail?[$response->getStatusCode(),$out,$content,[$handle,$terminate,$resets]]:[$response->getStatusCode(),$out,$content];
}

if (getenv('TENSEI_RESET_MODE') === 'disposable') return;
/* Bootstrap before any snapshot: exercise both actual controller paths and
 * framework terminate/listener resolution, using ONLY neutral data. */
for($i=0;$i<64;$i++){
    [$status,$headers,$body]=tensei_http_dispatch('GET','/probe?bench=1','',[]);
    if($status!==200||$body!=='{"identity":null,"header":null,"cookie":null,"boot":null,"autoload":null}')
        throw new RuntimeException('neutral prewarm mismatch');
}
foreach(['GET','POST'] as $method){
    [$status,$headers,$body]=tensei_http_dispatch($method,'/probe',$method==='POST'?'{}':'', $method==='POST'?[['content-type','application/json']]:[]);
    $row=json_decode($body,true,512,JSON_THROW_ON_ERROR);
    if($status!==200||$row['identity']!==null||$row['header']!==null||$row['cookie']!==null)
        throw new RuntimeException('neutral input prewarm mismatch');
}
[$status,$headers,$body]=tensei_http_dispatch('GET','/__sandbox/prewarm','',[]);
$row=json_decode($body,true,512,JSON_THROW_ON_ERROR);
if($status!==200||$row['previous']!==null||$row['identity']!==null||!$row['kernel_binding'])
    throw new RuntimeException('neutral sandbox prewarm mismatch');
tensei_http_dispatch('GET','/__jit','',[]);
$k=$GLOBALS['tensei_kernel'];
$container=$k->getContainer();
if(getenv('TENSEI_NEUTRAL_BOOT')==='1'){
    if($container->get('request_stack')->getCurrentRequest()!==null)throw new RuntimeException('pending stack before neutral boot');
    $k->boot();
}
if($container->get('fixture.state')->identity!==null||$container->get('fixture.unreset')->identity!==null||
   $container->get('request_stack')->getCurrentRequest()!==null)
    throw new RuntimeException('non-neutral baseline');
unset($i,$status,$headers,$body,$row,$method,$k,$container);
gc_collect_cycles();
