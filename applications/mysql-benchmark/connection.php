<?php
declare(strict_types=1);

// Dedicated disposable benchmark only. No real application dependencies.
function bench_db(): PDO
{
    $dsn = getenv('TENSEKAI_BENCH_DSN');
    $user = getenv('TENSEKAI_BENCH_USER');
    $password = getenv('TENSEKAI_BENCH_PASSWORD');
    if ($dsn === false || $user === false || $password === false) {
        throw new RuntimeException('Benchmark DB configuration missing');
    }
    $options = [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_EMULATE_PREPARES => false,
        PDO::ATTR_STRINGIFY_FETCHES => false,
        PDO::ATTR_PERSISTENT => getenv('TENSEKAI_BENCH_PERSISTENT') === '1',
    ];
    if (str_starts_with($dsn, 'pgsql:')) $options[PDO::ATTR_TIMEOUT] = 5;
    return new PDO($dsn, $user, $password, $options);
}
