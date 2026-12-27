<?php
declare(strict_types=1);
require __DIR__.'/../src/Frontend.php';
use Tensekai\WordPress\Frontend;
function check(bool $passed):void{
    if(!$passed)throw new RuntimeException('WordPress request context test failed');
}
$context=[
    'host'=>'demo.example:8443','server_name'=>'demo.example','port'=>8443,'https'=>true,
    'remote_addr'=>'2001:db8::42','protocol'=>'HTTP/2.0','document_root'=>'/srv/site/public',
];
$row=Frontend::earlyRequest($context,'s=Kaze+pizza&paged=2',[
    ['Forwarded','host=unwanted.invalid'],
    ['X-Forwarded-Proto','http'],['Host','unwanted.invalid'],['User-Agent','fixture'],
]);
check($row!==null);
[$server,$get]=$row;
check($server['HTTP_HOST']==='demo.example:8443'&&$server['HTTPS']==='on');
check($server['SERVER_PORT']===8443&&$server['REMOTE_ADDR']==='2001:db8::42');
check($server['SERVER_PROTOCOL']==='HTTP/2.0'&&$server['SCRIPT_FILENAME']==='/srv/site/public/index.php');
check($server['REQUEST_URI']==='/?s=Kaze+pizza&paged=2'&&$get===['s'=>'Kaze pizza','paged'=>'2']);
check(!isset($server['HTTP_X_FORWARDED_PROTO'])&&!isset($server['HTTP_FORWARDED']));
foreach(['Cookie','Authorization','X-WP-Nonce','Range','If-None-Match','Expect'] as $name)
    check(Frontend::earlyRequest($context,'',[[$name,'fixture']])===null);
foreach(['s=a&s=b','p=','preview=true','s=%00','s=%ZZ','p=2&s=a&p=3','s[]=x','s=one;two'] as $query)
    check(Frontend::earlyRequest($context,$query,[])===null);
check(Frontend::earlyRequest(array_replace($context,['port'=>0]),'',[])===null);
check(Frontend::earlyRequest(array_replace($context,['remote_addr'=>'unknown']),'',[])===null);
check(Frontend::earlyRequest(array_replace($context,['host'=>"name\r\nbad"]),'',[])===null);
$plain=Frontend::earlyRequest(array_replace($context,['https'=>false]),'',[]);
check($plain!==null&&!isset($plain[0]['HTTPS']));
echo "TENSEKAI_WORDPRESS_EARLY_REQUEST_CONTEXT_OK\n";
