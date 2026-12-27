<?php
declare(strict_types=1);
use Tensekai\WordPress\Frontend;
if(getenv('GITHUB_ACTIONS')!=='true'||!isset($tensei_script_input))throw new RuntimeException('CI only');
// Keep adapter transport locals out of the application's global symbol table.
// The actual WordPress entrypoint must still execute at global scope.
if(!(static function(array $input):bool{
    [$method,$uri,$body,$headers]=$input;
    $query=parse_url($uri,PHP_URL_QUERY)??'';
    $path=parse_url($uri,PHP_URL_PATH);
    $root=getenv('TENSEI_APP');
    if($method!=='GET'||$body!==''||!in_array($path,['/probe','/__sandbox/frontend'],true))return false;
    // CI still supplies its explicit loopback context. The managed worker
    // must populate these fields from the authenticated gateway handoff.
    $request=Frontend::earlyRequest([
        'host'=>'127.0.0.1:18080','server_name'=>'127.0.0.1','port'=>18080,
        'https'=>false,'remote_addr'=>'127.0.0.1','protocol'=>'HTTP/1.1','document_root'=>$root,
    ],$query,$headers);
    if($request===null)return false;
    [$_SERVER,$_GET]=$request;
    $_POST=$_FILES=$_COOKIE=$_REQUEST=[];
    return true;
})($tensei_script_input)){
    http_response_code(501);header('Content-Type: text/plain');echo 'Classic required before dispatch';return true;
}
$GLOBALS['tensekai_early_admitted']=true;
header('X-Tensekai-Boot: '.$GLOBALS['tensekai_early_boot']);
// Run the unmodified front controller and complete WordPress bootstrap
// with the real request already installed. No hook replay or source edits.
require getenv('TENSEI_APP').'/index.php';
(static function(array $input):void{
    $query=parse_url($input[1],PHP_URL_QUERY)??'';
    $expected='/'.($query!==''?'?'.$query:'');
    if(($_SERVER['REQUEST_URI']??null)!==$expected)throw new RuntimeException('Early request URI changed during application dispatch');
    if(($GLOBALS['tensekai_init_request']??null)!==$expected)throw new RuntimeException('Early init marker changed during application dispatch');
})($tensei_script_input);
register_shutdown_function(static function(){ $GLOBALS['tensekai_shutdown_sentinel']=true; });
return true;
