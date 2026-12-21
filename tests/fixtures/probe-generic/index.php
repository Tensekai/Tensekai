<?php
declare(strict_types=1);
require dirname(__DIR__,3).'/adapters/runtime/src/Runtime.php';
require __DIR__.'/handler.php';
if (getenv('GENERIC_SPLIT')==='1') {
    $app=Tensekai\Runtime::runOnce('generic_boot');
    Tensekai\Runtime::request(static fn($method,$uri,$body,$headers)=>generic_handler($app,$method,$uri,$body,$headers));
} else {
    Tensekai\Runtime::run('generic_boot','generic_handler');
}
