<?php
declare(strict_types=1);
use Symfony\Component\HttpFoundation\BinaryFileResponse;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpFoundation\StreamedResponse;

function snapshotStreamEvent(string $id,string $event):void {
    file_put_contents(getenv('TENSEI_STREAM_EVENTS'),"$id $event\n",FILE_APPEND|LOCK_EX);
}
function snapshotStreamResponse(string $id):Response {
    if($id==='state')return new JsonResponse(['previous'=>$GLOBALS['snapshotStreamCanary']??null]);
    $GLOBALS['snapshotStreamCanary']=$id;
    snapshotStreamEvent($id,'handle');
    if(in_array($id,['file','range','head'],true))return new BinaryFileResponse(getenv('TENSEI_STREAM_FILE'));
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
        'raw'=>$request->getContent(),'global_query'=>$_GET,'global_form'=>$_POST,'global_cookie'=>$_COOKIE,
    ]);
}
