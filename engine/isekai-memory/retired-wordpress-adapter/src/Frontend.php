<?php
declare(strict_types=1);
namespace Tensekai\WordPress;

/**
 * Candidate for an explicitly qualified, read-only anonymous frontend.
 * This class never admits an installation or pretends to emulate all hooks.
 * The original WP template-loader must be included at global scope by the caller.
 */
final class Frontend
{
    public static function eligible(array $server,array $get,array $post,array $cookies,array $files): bool
    {
        // Conservative diagnostic subset. Real production admission must also
        // verify the exact qualified site generation before dispatch.
        if(($server['REQUEST_METHOD']??'')!=='GET'||$post!==[]||$cookies!==[]||$files!==[]
            ||isset($server['HTTP_X_WP_NONCE'])||isset($server['HTTP_RANGE']))return false;
        if(isset($server['HTTP_AUTHORIZATION'])||isset($server['PHP_AUTH_USER']))return false;
        $uri=$server['REQUEST_URI']??'';
        if(!is_string($uri)||parse_url($uri,PHP_URL_PATH)!=='/')return false;
        foreach($get as $key=>$value){
            if(!in_array($key,['s','p','paged'],true)||!is_string($value))return false;
            if($key!=='s' && !ctype_digit($value))return false;
        }
        return true;
    }


    /**
     * Build the root front controller's PHP request from the authenticated
     * gateway context. Host, TLS and client address are resolved at the
     * gateway; forwarding headers may not override this context.
     */
    public static function earlyRequest(array $context,string $query,array $headers): ?array
    {
        $host=$context['host']??null;
        $name=$context['server_name']??null;
        $port=$context['port']??null;
        $tls=$context['https']??null;
        $ip=$context['remote_addr']??null;
        $root=$context['document_root']??null;
        $protocol=$context['protocol']??null;
        if(!is_string($host)||strlen($host)>259||!preg_match('/\A(?:[a-z0-9.-]+|\[[0-9a-f:.]+\])(?::[0-9]{1,5})?\z/iD',$host)
            ||!is_string($name)||strlen($name)>253||!preg_match('/\A[a-z0-9.:\[\]-]+\z/iD',$name)
            ||!is_int($port)||$port<1||$port>65535||!is_bool($tls)
            ||!is_string($ip)||filter_var($ip,FILTER_VALIDATE_IP)===false
            ||!is_string($root)||$root===''||$root[0]!=='/'||str_contains($root,"\0")
            ||!in_array($protocol,['HTTP/1.0','HTTP/1.1','HTTP/2.0','HTTP/3.0'],true)
            ||strlen($query)>1024)return null;
        // An independent conservative check: a decoded duplicate or an
        // extension/query shape outside the qualified stock workload is Classic.
        if($query!==''){
            $seen=[];
            foreach(explode('&',$query) as $part){
                $pair=explode('=',$part,2);
                if(count($pair)!==2||!in_array($pair[0],['s','p','paged'],true)||isset($seen[$pair[0]]))return null;
                $seen[$pair[0]]=true;
                if($pair[0]!=='s'&&!preg_match('/\A[0-9]{1,10}\z/D',$pair[1]))return null;
                if($pair[0]==='s'&&!preg_match('/\A(?:[A-Za-z0-9._~+ *-]|%[0-9a-fA-F]{2})*\z/D',$pair[1]))return null;
            }
        }
        parse_str($query,$get);
        if(isset($get['s'])&&preg_match('/[\x00-\x1f\x7f]/',$get['s']))return null;
        $server=[
            'REQUEST_METHOD'=>'GET','REQUEST_URI'=>'/'.($query===''?'':'?'.$query),'QUERY_STRING'=>$query,
            'HTTP_HOST'=>$host,'SERVER_NAME'=>$name,'SERVER_PORT'=>$port,'REMOTE_ADDR'=>$ip,'SERVER_PROTOCOL'=>$protocol,
            'SCRIPT_NAME'=>'/index.php','PHP_SELF'=>'/index.php','SCRIPT_FILENAME'=>$root.'/index.php','DOCUMENT_ROOT'=>$root,
            'REQUEST_TIME'=>time(),'REQUEST_TIME_FLOAT'=>microtime(true),
        ];
        if($tls)$server['HTTPS']='on';
        foreach($headers as $pair){
            if(!is_array($pair)||count($pair)!==2||!is_string($pair[0]??null)||!is_string($pair[1]??null))return null;
            $key=strtolower($pair[0]);
            if(in_array($key,['cookie','authorization','proxy-authorization','x-wp-nonce','range',
                'if-range','if-match','if-none-match','if-modified-since','if-unmodified-since',
                'upgrade','expect','transfer-encoding'],true))return null;
        }
        return self::eligible($server,$get,[],[],[])?[$server,$get]:null;
    }

    public static function neutralServer(array $server): array
    {
        // Deployment host/scheme/script metadata is operator-owned and fixed
        // in the fixture; do not carry client headers, auth, query or identity.
        $out=[];
        foreach(['SERVER_NAME','SERVER_PORT','SERVER_PROTOCOL','DOCUMENT_ROOT','SCRIPT_FILENAME','SCRIPT_NAME','PHP_SELF','HTTP_HOST','HTTPS'] as $key)
            if(isset($server[$key]))$out[$key]=$server[$key];
        $out['REQUEST_METHOD']='GET';
        $out['REQUEST_URI']='/';
        $out['QUERY_STRING']='';
        $out['REQUEST_TIME']=time();
        $out['REQUEST_TIME_FLOAT']=microtime(true);
        return $out;
    }

    /** Call only after neutral stock wp-load has completed and the DB was sealed. */
    public static function begin(array $server,array $get,array $post,array $cookies,array $files): void
    {
        if(!self::eligible($server,$get,$post,$cookies,$files))throw new \RuntimeException('Request requires Classic before dispatch');
        $_SERVER=$server;$_GET=$get;$_POST=$post;$_COOKIE=$cookies;$_FILES=$files;
        $_REQUEST=[];
        wp_fix_server_vars();
        wp_magic_quotes();
        ResidentLifecycle::begin();
        unset($GLOBALS['current_user']);
        // Query, rewrite and request globals are independently reset by
        // ISEKAI. For the PHP-only differential we explicitly initialize
        // the request-dependent current user. Do NOT replay arbitrary init
        // hooks or pretend that neutral boot equals stock bootstrap.
        wp_get_current_user();
    }
}
