<?php
declare(strict_types=1);
use Tensekai\Runtime;
require __DIR__.'/../src/Runtime.php';
// Spoofed userland native names must not enable ISEKAI.
function tensekai_once(callable $callback): mixed { throw new LogicException('spoofed bootstrap invoked'); }
function tensekai_request(callable $callback, bool $native = false): void { throw new LogicException('spoofed request invoked'); }
function check(bool $ok,string $message):void{if(!$ok)throw new RuntimeException($message);}
function tensekai_probe_buffered_registration(): bool { throw new LogicException('spoofed buffered registration invoked'); }
function tensekai_probe_buffered_register(Closure $callback): bool { throw new LogicException('spoofed buffered callback invoked'); }
function tensekai_native_registration(): bool { throw new LogicException('spoofed native registration invoked'); }
function tensekai_classic_discovery(): bool { throw new LogicException('spoofed discovery invoked'); }
putenv('TENSEKAI_RUNTIME_MODE');
$_SERVER=['REQUEST_METHOD'=>'POST','REQUEST_URI'=>'/users','HTTP_X_FIXTURE'=>'test'];
$GLOBALS['bootstrap_count']=$GLOBALS['dispatch_count']=0;
ob_start();
$app=require __DIR__.'/bootstrap.php';
require __DIR__.'/request.php';
$split=ob_get_clean();
check(json_decode($split,true,512,JSON_THROW_ON_ERROR)===['fixture','POST','/users']&&http_response_code()===201,'split response');
check($GLOBALS['bootstrap_count']===1&&$GLOBALS['dispatch_count']===1,'split counts');
ob_start();
Runtime::run(static function(){++$GLOBALS['bootstrap_count'];return (object)['value'=>'fixture'];},
    static function($app,$method,$uri,$body,$headers){
        ++$GLOBALS['dispatch_count'];
        check(in_array(['X-FIXTURE','test'],$headers,true),'header forwarding');
        return [201,[['Content-Type','application/json']],json_encode([$app->value,$method,$uri],JSON_THROW_ON_ERROR)];
    });
$combined=ob_get_clean();
check($split===$combined&&$GLOBALS['bootstrap_count']===2&&$GLOBALS['dispatch_count']===2,'combined parity');
foreach(['runOnce','request','run'] as $api){
    try{
        $callback=static function(){throw new LogicException('application executed despite unavailable native API');};
        if($api==='run')Runtime::run($callback,$callback,'isekai');
        else Runtime::$api($callback,'isekai');
        throw new LogicException('unexpected success');
    }catch(RuntimeException $e){check($e->getMessage()==='ISEKAI registration API unavailable','wrong failure');}
}
try{Runtime::request(static function(){throw new DomainException('handler failure');});throw new LogicException('unexpected success');}
catch(DomainException $e){check($e->getMessage()==='handler failure','exception changed');}
try{Runtime::request(static fn()=>[200,[['X-Test',"value\r\nInjected: yes"]],'bad']);throw new LogicException('accepted invalid header');}
catch(UnexpectedValueException $e){}
echo "TENSEKAI_RUNTIME_SPLIT_SMOKE_OK\n";
