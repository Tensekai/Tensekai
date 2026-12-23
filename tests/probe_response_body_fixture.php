<?php
declare(strict_types=1);

if (getenv('GITHUB_ACTIONS')!=='true' || getenv('TENSEKAI_CI_BODY_BENCH')!=='1') throw new RuntimeException('CI fixture only');

function tensei_http_dispatch(string $method,string $uri,string $body,array $headers):array {
    static $previous=null;
    if ($previous!==null) throw new RuntimeException('Request state escaped the world');
    $previous=$uri;
    $path=parse_url($uri,PHP_URL_PATH);
    if ($path==='/empty') return [204,[],''];
    if ($path==='/error') return [503,[['Content-Type','text/plain']],'fixture error'];
    if (!preg_match('~^/body/(256|65536|131072|262144)/([a-z])$~D',$path,$match)) return [404,[],''];
    $payload=str_repeat($match[2],(int)$match[1]-11);
    return [200,[['Content-Type','application/json']],json_encode(['body'=>$payload],JSON_THROW_ON_ERROR)];
}
