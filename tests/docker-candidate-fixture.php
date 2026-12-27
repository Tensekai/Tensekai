<?php
declare(strict_types=1);
use Tensekai\Adapters\Php\Php;
use Tensekai\Adapters\Php\Request;
use Tensekai\Adapters\Php\Response;
require_once dirname(__DIR__).'/vendor/autoload.php';
$bootstrap=static fn()=>(object)['identity'=>null,'count'=>0];
$handler=static function($state, Request $r):Response{
    $prior=$state->identity;
    $state->identity=$r->header('x-identity');
    return Response::json(['version'=>PHP_VERSION,'previous'=>$prior,'identity'=>$state->identity,'count'=>++$state->count]);
};
if(Php::serve($bootstrap,$handler))return;
