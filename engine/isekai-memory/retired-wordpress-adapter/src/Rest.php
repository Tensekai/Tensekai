<?php
declare(strict_types=1);
namespace Tensekai\WordPress;

/** Restricted anonymous read-only REST experiment, never production admission. */
final class Rest
{
    public static function eligible(array $server,array $get,array $cookies,string $body): bool
    {
        if(($server['REQUEST_METHOD']??'')!=='GET'||$cookies!==[]||$body!=='')return false;
        foreach(['HTTP_AUTHORIZATION','PHP_AUTH_USER','HTTP_X_WP_NONCE','HTTP_X_HTTP_METHOD_OVERRIDE','HTTP_RANGE','HTTP_ORIGIN'] as $key)
            if(isset($server[$key]))return false;
        $route=$get['rest_route']??null;
        if(!is_string($route)||!preg_match('~\A/wp/v2/(?:posts(?:/[0-9]+)?|tensekai-missing)\z~D',$route))return false;
        foreach($get as $key=>$value)
            if(!in_array($key,['rest_route','per_page','_fields','context','page'],true)||!is_string($value))return false;
        return true;
    }
    public static function serve(array $server,array $get): void
    {
        if(!self::eligible($server,$get,[],'')||defined('REST_REQUEST'))throw new \RuntimeException('Unsupported REST lifecycle');
        $_SERVER=$server;$_GET=$get;$_POST=$_COOKIE=$_FILES=$_REQUEST=[];
        wp_fix_server_vars();
        wp_magic_quotes();
        ResidentLifecycle::begin();
        try {
            unset($GLOBALS['current_user']);
            define('REST_REQUEST',true);
            $GLOBALS['wp']->query_vars=['rest_route'=>$get['rest_route']];
            // Same HTTP REST implementation as stock rest_api_loaded(),
            // including authentication, permissions, error and header hooks.
            // Do not call its trailing die() in a persistent PHP context.
            rest_get_server()->serve_request($get['rest_route']);
        }finally{ResidentLifecycle::end();}
    }
}
