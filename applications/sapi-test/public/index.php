<?php
declare(strict_types=1);
header('Content-Type: application/json');
$path=parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH);
function result(array $data):void { echo json_encode($data,JSON_THROW_ON_ERROR); }
switch($path){
    case '/meta':
        result([
            'method'=>$_SERVER['REQUEST_METHOD'],
            'uri'=>$_SERVER['REQUEST_URI'],
            'query'=>$_GET,
            'protocol'=>$_SERVER['SERVER_PROTOCOL'],
            'name'=>$_SERVER['SERVER_NAME'],
            'port'=>$_SERVER['SERVER_PORT'],
            'remote'=>$_SERVER['REMOTE_ADDR'],
            'scheme'=>$_SERVER['REQUEST_SCHEME'],
            'host'=>$_SERVER['HTTP_HOST'],
            'length'=>$_SERVER['CONTENT_LENGTH'],
            'repeat'=>$_SERVER['HTTP_X_REPEAT']??null,
            'dash'=>$_SERVER['HTTP_X_TEST']??null,
            'hop'=>$_SERVER['HTTP_X_HOP']??null,
            'user'=>$_SERVER['PHP_AUTH_USER']??null,
            'password'=>$_SERVER['PHP_AUTH_PW']??null,
            'authorization'=>$_SERVER['HTTP_AUTHORIZATION']??null,
            'cookie'=>$_COOKIE,
            'body'=>base64_encode(file_get_contents('php://input')),
            'post'=>$_POST,
        ]);break;
    case '/upload':
        $file=$_FILES['file']??null;
        if(!$file||$file['error']!==UPLOAD_ERR_OK||!is_uploaded_file($file['tmp_name'])){
            http_response_code(422);result(['ok'=>false]);break;
        }
        $dest=dirname(__DIR__).'/uploads/'.bin2hex(random_bytes(12));
        if(!move_uploaded_file($file['tmp_name'],$dest)){throw new RuntimeException('move failed');}
        $hash=hash_file('sha256',$dest);$size=filesize($dest);unlink($dest);
        result(['name'=>$file['name'],'size'=>$size,'hash'=>$hash,'field'=>$_POST['field']??null]);break;
    case '/upload-cleanup':
        $file=$_FILES['file']??null;
        if(!$file||$file['error']!==UPLOAD_ERR_OK||!is_uploaded_file($file['tmp_name'])){throw new RuntimeException('upload missing');}
        // Store only a test fixture path, verify automatic request cleanup later.
        file_put_contents(dirname(__DIR__).'/last-upload', $file['tmp_name']);
        result(['ok'=>true]);break;
    case '/cleanup-check':
        $file=file_get_contents(dirname(__DIR__).'/last-upload');
        result(['removed'=>!file_exists($file)]);break;
    case '/parse':
        [$post,$files]=request_parse_body();
        result(['post'=>$post,'files'=>$files]);break;
    case '/session':
        session_save_path(dirname(__DIR__).'/sessions');
        session_name('TENSEKAITEST');
        if(!session_start()){throw new RuntimeException('session start failed');}
        $_SESSION['counter']=($_SESSION['counter']??0)+1;
        $counter=$_SESSION['counter'];
        session_write_close();
        result(['counter'=>$counter]);break;
    case '/response':
        header('X-Multi: first',false);header('X-Multi: second',false);
        header('Connection: X-Internal');header('X-Internal: hidden');
        header('Content-Type: application/octet-stream');
        echo "a\0b\xff";break;
    case '/head':
        header('X-Head: yes');
        echo 'hello';break;
    case '/no-content':
        http_response_code(204);echo 'must not be sent';break;
    case '/not-modified':
        http_response_code(304);echo 'must not be sent';break;
    case '/redirect':
        header('Location: /meta',true,303);break;
    case '/body-guard':
        file_put_contents(dirname(__DIR__).'/body-dispatched','yes');
        result(['ok'=>true]);break;
    case '/body-guard-check':
        result(['dispatched'=>file_exists(dirname(__DIR__).'/body-dispatched')]);break;
    case '/response-limit':
        for($i=0;$i<17;$i++){echo str_repeat('x',1024*1024);}break;
    case '/fatal':
        throw new RuntimeException('fixture fatal');
    case '/exit':
        echo '{"ok":true}';exit;
    default:
        result(['ok'=>true]);
}
