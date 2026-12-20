<?php
enum AccelDirection { case Ascending; case Descending; }
enum AccelSeverity: int { case Info = 200; case Error = 400; }
enum AccelLane: string { case First = 'first'; case Second = 'second'; }
final class AccelWorldState { public int $value=7; public static int $counter=11; }
function accel_check(bool $ok,string $reason):void {
    if(!$ok)throw new LogicException($reason);
}
$state=saker_run_once(static function():array {
    AccelWorldState::$counter=11;
    $before=opcache_get_status(false);
    accel_check(is_array($before)&&$before['opcache_enabled'],'actual accelerator startup');
    require_once dirname(__DIR__).'/work.php';
    $id=bin2hex(random_bytes(12));
    file_put_contents(dirname(__DIR__,2).'/boots/'.$id,'1');
    return ['id'=>$id,'object'=>new AccelWorldState(),'directions'=>AccelDirection::cases(),'levels'=>AccelSeverity::cases(),'lanes'=>AccelLane::cases(),'before'=>$before['jit']['buffer_free']??0];
});
saker_on_request(static function() use($state):void {
    $token=(int)($_GET['token']??0);
    $delay=(int)($_GET['delay']??0);
    $root=dirname(__DIR__,2);
    accel_check($token>0&&$state['object']->value===7&&AccelWorldState::$counter===11,'clean resident state');
    accel_check($_COOKIE===['probe'=>'c'.$token]&&$_POST===['value'=>'b'.$token]&&file_get_contents('php://input')==='value=b'.$token,'input ownership');
    accel_check($state['directions']===[AccelDirection::Ascending,AccelDirection::Descending]
        &&($token%2?AccelDirection::Ascending:AccelDirection::Descending)->name===($token%2?'Ascending':'Descending'),'canonical neutral enum');
    accel_check($state['levels']===[AccelSeverity::Info,AccelSeverity::Error]
        &&($token%2?$state['levels'][0]:$state['levels'][1])->value===($token%2?200:400),'canonical int-backed enum');
    accel_check($state['lanes']===[AccelLane::First,AccelLane::Second]
        &&($token%2?$state['lanes'][0]:$state['lanes'][1])->value===($token%2?'first':'second'),'canonical string-backed enum');
    $state['object']->value=$token;AccelWorldState::$counter=$token;
    ini_set('precision','9');
    $sum=0;
    for($i=0;$i<40;$i++)$sum+=isekai_accel_work($token+$i);
    if($delay){
        ob_start();echo 'private:'.$token;
        file_put_contents($root.'/signals/'.$token.'.ready',$state['id']);
        try{
            // The native scheduler admits timer waits of at most 2000 ms.
            // TLS waves need a longer total hold, not a longer single wait.
            for ($remaining=$delay; $remaining>0; $remaining-=$slice) {
                $slice=min($remaining,2000);
                accel_check(Fiber::suspend($slice)===true,'resume');
                accel_check($state['object']->value===$token&&AccelWorldState::$counter===$token&&ini_get('precision')==='9','suspended state');
                accel_check($_POST===['value'=>'b'.$token]&&ob_get_contents()==='private:'.$token,'resumed SAPI');
            }
            accel_check(Fiber::suspend(5)===true,'second resume');
            $sum+=isekai_accel_work($token);
        }finally{
            ob_end_clean();
            file_put_contents($root.'/signals/'.$token.'.done','1');
        }
    }
    $status=opcache_get_status(false);
    accel_check(is_array($status)&&$status['opcache_enabled']&&!$status['restart_pending']&&!$status['restart_in_progress'],'accelerator healthy');
    accel_check(opcache_is_script_cached(dirname(__DIR__).'/work.php'),'actual shared cached code');
    header('Content-Type: application/json');
    header('X-Isekai-Token: '.$token);
    setcookie('probe','r'.$token);
    echo json_encode(['token'=>$token,'boot'=>$state['id'],'sum'=>$sum,'jit'=>$status['jit'],'before'=>$state['before'],
        'hits'=>$status['opcache_statistics']['hits'],'scripts'=>$status['opcache_statistics']['num_cached_scripts']],JSON_THROW_ON_ERROR);
},true);
