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
    if($id==='file')return new BinaryFileResponse(getenv('TENSEI_STREAM_FILE'));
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
