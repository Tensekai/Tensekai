<?php
declare(strict_types=1);

/**
 * Portable fallback for normal PHP request lifecycles (FPM, Apache, Tensekai
 * classic). Keep this file in the application's private directory.
 * The callback contract is identical to the explicit persistent mode.
 */
if (!function_exists('tensekai_run_once')) {
    function tensekai_run_once(callable $callback): mixed
    {
        return $callback();
    }

    function tensekai_on_request(callable $callback, bool $native_http = false): void
    {
        if ($native_http) {
            $callback();
            return;
        }
        $server = $_SERVER;
        $input = [
            'method' => (string)($server['REQUEST_METHOD'] ?? 'GET'),
            'uri' => (string)($server['REQUEST_URI'] ?? '/'),
            'query' => (string)($server['QUERY_STRING'] ?? ''),
            'cookie' => (string)($server['HTTP_COOKIE'] ?? ''),
            'body' => (string)file_get_contents('php://input'),
            'server' => $server,
        ];
        $result = $callback($input);
        if (!is_array($result) || !is_int($result['status'] ?? null)
            || $result['status'] < 200 || $result['status'] > 599
            || !is_array($result['headers'] ?? null) || !is_string($result['body'] ?? null)) {
            throw new RuntimeException('Invalid Tensekai callback response');
        }
        foreach ($result['headers'] as $line) {
            if (!is_string($line) || !str_contains($line, ':') || strpbrk($line, "\r\n\0") !== false) {
                throw new RuntimeException('Invalid Tensekai response header');
            }
        }
        foreach ($result['headers'] as $line) {
            header($line, false);
        }
        http_response_code($result['status']);
        echo $result['body'];
    }
}
