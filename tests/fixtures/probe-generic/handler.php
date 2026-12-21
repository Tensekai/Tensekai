<?php
declare(strict_types=1);
use Tensekai\Runtime;

function generic_boot(): object {
    return (object)['boot'=>bin2hex(random_bytes(12)),'count'=>0,'previous'=>null];
}
function generic_handler(object $app,string $method,string $uri,string $body,array $headers): array {
    $app->count++;
    $previous=$app->previous;
    $app->previous=$_SERVER['HTTP_X_IDENTITY']??null;
    static $remembered=null;
    $prior=$remembered;
    $remembered=$app->previous;
    $global=$GLOBALS['generic_previous']??null;
    $GLOBALS['generic_previous']=$app->previous;
    $path=parse_url($uri,PHP_URL_PATH);
    if($path==='/error')throw new RuntimeException('private test exception');
    if($path==='/oversize')return [200,[],str_repeat('z',65537)];
    if($path==='/badheader')return [200,[['X-Bad',"unsafe\x01value"]],'bad'];
    if($path==='/echo'){echo 'not buffered';return [200,[],'bad'];}
    if($path==='/duplicate'){
        tensekai_probe_buffered_register(static fn()=>[200,[],'bad']);
        throw new LogicException('duplicate accepted');
    }
    if($path==='/probe')return [200,[['Content-Type','text/plain']],'generic-ok'];
    if($path==='/empty')return [204,[],'must not escape'];
    if($path==='/cookies')return [200,[['Set-Cookie','first=1'],['Set-Cookie','second=2']],'ok'];
    return [200,[['Content-Type','application/json']],json_encode([
        'boot'=>$app->boot,'count'=>$app->count,'previous'=>$previous,'static'=>$prior,'global'=>$global,
        'identity'=>$app->previous,'method'=>$method,'uri'=>$uri,'body'=>$body,'headers'=>$headers,
        'server'=>$_SERVER,'get'=>$_GET,'post'=>$_POST,'cookie'=>$_COOKIE,'files'=>$_FILES,
        'registering'=>tensekai_probe_buffered_registration()
    ],JSON_THROW_ON_ERROR)];
}
