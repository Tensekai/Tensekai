<?php
declare(strict_types=1);
use Symfony\Component\HttpFoundation\BinaryFileResponse;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpFoundation\StreamedResponse;

function snapshotNeutralAppTrap(): never {
    snapshotStreamEvent('neutral-app','handle');
    throw new RuntimeException('Application route invoked by neutral warmup');
}
function snapshotStreamEvent(string $id,string $event):void {
    file_put_contents(getenv('BUFFERED_STREAM_EVENTS'),"$id $event\n",FILE_APPEND|LOCK_EX);
}
function snapshotStreamResponse(string $id):Response {
    if($id==='state')return new JsonResponse(['previous'=>$GLOBALS['snapshotStreamCanary']??null]);
    $GLOBALS['snapshotStreamCanary']=$id;
    snapshotStreamEvent($id,'handle');
    if($id==='db'){
        $mysql=getenv('BUFFERED_STREAM_DB_DRIVER')==='mysql';
        $dsn=$mysql?'mysql:host=127.0.0.1;port=3306;dbname=stream;charset=utf8mb4':'pgsql:host=127.0.0.1;port=5432;dbname=stream;sslmode=disable;client_encoding=UTF8';
        $pdo=new PDO($dsn,'stream','stream-ci-only',
            [PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>3]);
        $pdo->query($mysql?'SELECT SLEEP(1)':'SELECT pg_sleep(1)')->fetchColumn();
        return new JsonResponse(['value'=>(int)$pdo->query('SELECT 1')->fetchColumn()]);
    }
    if($id==='large')return new Response(str_repeat('L',128*1024));
    if(in_array($id,['file','range','head'],true))return new BinaryFileResponse(getenv('BUFFERED_STREAM_FILE'));
    $response=new StreamedResponse(static function()use($id):void {
        snapshotStreamEvent($id,'content');
        try {
            for($i=0;$i<256;$i++){
                echo str_repeat(chr(65+$i%26),65536);
            }
        }finally{
            snapshotStreamEvent($id,'content-end');
        }
    },201,['Content-Type'=>'application/octet-stream','X-Stream-Id'=>$id]);
    $response->headers->set('X-Multiple',['first','second']);
    return $response;
}

function snapshotStreamMetadata(\Symfony\Component\HttpFoundation\Request $request):Response {
    snapshotStreamEvent('metadata','handle');
    return new JsonResponse([
        'host'=>$request->getHost(),'port'=>$request->getPort(),'scheme'=>$request->getScheme(),
        'protocol'=>$request->server->get('SERVER_PROTOCOL'),'remote'=>$request->server->get('REMOTE_ADDR'),
        'uri'=>$request->getRequestUri(),'query'=>$request->query->all(),'form'=>$request->request->all(),
        'headers'=>$request->headers->all('x-multiple'),'cookies'=>$request->cookies->all(),
        'raw'=>$request->getContent(),'native_raw'=>file_get_contents('php://input'),'global_query'=>$_GET,'global_form'=>$_POST,'global_cookie'=>$_COOKIE,
    ]);
}


function snapshotStreamUpload(\Symfony\Component\HttpFoundation\Request $request,string $id):Response {
    $file=$request->files->get('upload');
    if(!$file instanceof \Symfony\Component\HttpFoundation\File\UploadedFile||!$file->isValid())
        throw new RuntimeException('Native uploaded file required');
    $path=$file->getPathname();
    if(!is_uploaded_file($path)||($_FILES['upload']['tmp_name']??null)!==$path)
        throw new RuntimeException('PHP upload registry missing');
    $digest=hash_file('sha256',$path);
    snapshotStreamEvent($id,'handle');
    file_put_contents(getenv('BUFFERED_STREAM_EVENTS').'.'.$id,$path);
    if($id==='move'){
        $to=dirname(getenv('BUFFERED_STREAM_EVENTS')).'/moved.bin';
        if(!move_uploaded_file($path,$to))throw new RuntimeException('Native upload move failed');
    }
    if($id==='upload-disconnect'){
        return new StreamedResponse(static function()use($path,$id):void {
            if(!is_uploaded_file($path))throw new RuntimeException('Upload retired before streaming');
            try {for($i=0;$i<256;$i++)echo str_repeat('U',65536);}
            finally {snapshotStreamEvent($id,'content-end');}
        },200,['Content-Type'=>'application/octet-stream']);
    }
    return new JsonResponse(['path'=>$path,'digest'=>$digest,'field'=>$request->request->get('field'),'name'=>$file->getClientOriginalName()]);
}

function snapshotLifecycleResponse(\Symfony\Component\HttpFoundation\Request $request,string $id):Response {
    snapshotStreamEvent($id,'handle');
    if($id==='lifecycle-state')return new JsonResponse([
        'id'=>session_id(),'status'=>session_status(),'name'=>session_name(),
        'secure'=>ini_get('session.cookie_secure'),'session'=>$_SESSION??null,
    ]);
    if($id==='shutdown'||$id==='shutdown-exit'){
        register_shutdown_function(static function()use($id):void {
            snapshotStreamEvent($id,'shutdown');
            echo '|shutdown:'.($_GET['lifecycle']??'missing');
            if($id==='shutdown-exit')exit('|exit');
            register_shutdown_function(static function()use($id):void {
                snapshotStreamEvent($id,'appended');echo '|appended';
            });
        });
        register_shutdown_function(static function()use($id):void {
            snapshotStreamEvent($id,'next');
            echo '|next';
        });
        return new Response('body');
    }
    if($id==='custom'){
        session_name('CUSTOM');
        session_set_cookie_params(['secure'=>true,'httponly'=>true]);
    }
    if(!session_start())throw new RuntimeException('Native session start failed');
    if($id==='regenerate'&&!session_regenerate_id(true))throw new RuntimeException('Native session regeneration failed');
    if($id==='session-stream-ok'){
        $_SESSION['identity']='streamed';
        register_shutdown_function(static function()use($id):void {
            snapshotStreamEvent($id,'shutdown');echo '|shutdown';
        });
        return new StreamedResponse(static function():void {echo 'first';},200,['Content-Type'=>'text/plain']);
    }
    if($id==='session-stream'){
        $_SESSION['identity']='cancelled';
        register_shutdown_function(static function()use($id):void {
            snapshotStreamEvent($id,'shutdown');
        });
        return new StreamedResponse(static function():void {
            for($i=0;$i<256;$i++)echo str_repeat('S',65536);
        },200,['Content-Type'=>'application/octet-stream']);
    }
    if($request->query->has('value'))$_SESSION['identity']=$request->query->getString('value');
    $row=['id'=>session_id(),'identity'=>$_SESSION['identity']??null,'name'=>session_name()];
    if($id==='close')session_write_close();
    if($id==='abort'){$_SESSION['identity']='aborted';session_abort();}
    if($id==='destroy')session_destroy();
    return new JsonResponse($row);
}
