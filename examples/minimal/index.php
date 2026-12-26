<?php
declare(strict_types=1);
require_once dirname(__DIR__).'/bootstrap/tensekai-runtime-compat.php';
$boot = tensekai_run_once(static fn () => bin2hex(random_bytes(8)));
tensekai_on_request(static function (array $request) use ($boot): array {
    return [
        'status' => 200,
        'headers' => ['Content-Type: application/json'],
        'body' => json_encode(['boot'=>$boot, 'path'=>$request['uri']], JSON_THROW_ON_ERROR),
    ];
});
