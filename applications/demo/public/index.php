<?php
declare(strict_types=1);

header('Content-Type: application/json; charset=utf-8');
$path = parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH);
if ($path === '/ping') {
    echo '{"ok":true}';
} elseif ($path === '/isolation') {
    static $counter = 0;
    $counter++;
    echo json_encode(['counter' => $counter, 'token' => $_GET['token'] ?? null, 'cookie' => $_COOKIE['test'] ?? null]);
} elseif ($path === '/slow') {
    // Exercise the bounded dispatch queue without an external database.
    usleep(5000);
    echo '{"ok":true}';
} elseif ($path === '/echo') {
    echo json_encode(['method' => $_SERVER['REQUEST_METHOD'], 'query' => $_GET, 'body' => file_get_contents('php://input'), 'post' => $_POST, 'cookie' => $_COOKIE['test'] ?? null, 'authorization' => $_SERVER['HTTP_AUTHORIZATION'] ?? null]);
} elseif ($path === '/headers') {
    http_response_code(201);
    header('X-Demo: Tensekai');
    setcookie('one','a'); setcookie('two','b');
    echo '{"ok":true}';
} elseif ($path === '/version') {
    echo json_encode(['php' => PHP_VERSION, 'zts' => (bool)PHP_ZTS, 'sapi' => PHP_SAPI, 'opcache' => function_exists('opcache_get_status') && (bool)opcache_get_status(false)]);
} else {
    echo json_encode(['app' => 'Tensekai demo', 'try' => ['/ping','/echo','/isolation','/headers','/version']]);
}
