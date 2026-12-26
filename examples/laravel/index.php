<?php
declare(strict_types=1);

// Experimental direct adapter for ordinary Laravel's public stateless benchmark.
// No Octane, no framework/vendor modifications, no substitute router or model.
// This is not a general-purpose worker adapter for arbitrary Laravel applications.
use Illuminate\Contracts\Http\Kernel;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\Facade;

require_once dirname(__DIR__).'/bootstrap/tensekai-runtime-compat.php';

[$app, $kernel, $router, $bootRequest, $boot, $baseServer, $baseEnv] = tensekai_run_once(static function (): array {
$_ENV['APP_RUNNING_IN_CONSOLE'] = false;
require_once dirname(__DIR__).'/vendor/autoload.php';
$app = require dirname(__DIR__).'/bootstrap/app.php';
$bootRequest = Request::create('http://localhost/');
$app->instance('request', $bootRequest);
$kernel = $app->make(Kernel::class);
$kernel->bootstrap();
$router = $app->make('router');
$boot = bin2hex(random_bytes(8));
$baseServer = $_SERVER;
$baseEnv = $_ENV;
return [$app, $kernel, $router, $bootRequest, $boot, $baseServer, $baseEnv];
});

tensekai_on_request(static function (array $input) use ($app, $kernel, $router, $bootRequest, $boot, $baseServer, $baseEnv): array {
    $server = $input['server'];
    $type = strtolower($server['CONTENT_TYPE'] ?? '');
    if ($input['cookie'] !== '' || str_starts_with($type, 'multipart/')) {
        return ['status'=>501,'headers'=>['Content-Type: application/json'],'body'=>'{"error":"unsupported experimental request"}'];
    }
    $form = [];
    if ($input['method'] === 'POST' && str_starts_with($type, 'application/x-www-form-urlencoded')) {
        parse_str($input['body'], $form);
    }
    $request = Request::create($input['uri'], $input['method'], $form, [], [], $server, $input['body']);
    $_SERVER = $server;
    $_GET = $request->query->all();
    $_POST = $form;
    $_COOKIE = $_FILES = $_SESSION = [];
    $_REQUEST = array_merge($_GET, $_POST);
    $level = ob_get_level();
    ob_start();
    try {
        // Use the genuine Laravel HTTP kernel and full configured middleware.
        // Bootstrap is already complete and the same kernel is resident.
        $response = $kernel->handle($request);
        $body = $response->getContent();
        if (!is_string($body) || $response->headers->getCookies() !== []) {
            throw new RuntimeException('Unsupported experimental response');
        }
        $headers = [];
        foreach ($response->headers->allPreserveCaseWithoutCookies() as $name => $values) {
            foreach ($values as $value) $headers[] = $name.': '.$value;
        }
        $headers[] = 'X-Tensekai-Boot: '.$boot;
        $kernel->terminate($request, $response);
        if (ob_get_level() !== $level+1 || ob_get_length() !== 0) {
            throw new RuntimeException('Unexpected output');
        }
        return ['status'=>$response->getStatusCode(),'headers'=>$headers,'body'=>$body];
    } finally {
        try {
            if ($app->resolved('db')) {
                foreach ($app->make('db')->getConnections() as $connection) {
                    try {
                        while ($connection->transactionLevel()>0) $connection->rollBack();
                        $pdo = $connection->getRawPdo();
                        if ($pdo instanceof PDO && $pdo->inTransaction()) $pdo->rollBack();
                        $connection->flushQueryLog();
                        $connection->forgetRecordModificationState();
                    } finally {
                        $connection->disconnect();
                    }
                }
            }
            if ($app->resolved('auth')) $app->make('auth')->forgetGuards();
            $app->forgetScopedInstances();
            $route = $router->current();
            if ($route !== null) {
                $route->flushController();
                foreach (array_keys($route->parameters()) as $parameter) $route->forgetParameter($parameter);
            }
            // Version-specific cleanup of request references, not router changes.
            (function () { $this->currentRequest = null; $this->current = null; })->call($router);
            $app->forgetInstance('route');
            $app->instance('request', $bootRequest);
            Facade::clearResolvedInstances();
            if (class_exists(\Illuminate\Support\Once::class, false)) \Illuminate\Support\Once::flush();
        } finally {
            while (ob_get_level()>$level) ob_end_clean();
            $_SERVER = $baseServer;
            $_ENV = $baseEnv;
            $_GET = $_POST = $_COOKIE = $_FILES = $_REQUEST = $_SESSION = [];
            header_remove();
        }
    }
});
