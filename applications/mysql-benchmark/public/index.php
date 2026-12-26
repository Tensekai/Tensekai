<?php
declare(strict_types=1);
require __DIR__ . '/../connection.php';
header('Content-Type: application/json');
$path=parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH);
$stage='connect';
try {
    $db=bench_db();
    $stage='dispatch';
    switch ($path) {
        case '/health':
            $ok=(int)$db->query('SELECT 1')->fetchColumn()===1;
            break;
        case '/user':
            $stage='prepare'; $stmt=$db->prepare('SELECT id,name FROM tensekai_bench_authors WHERE id=?');
            $stage='execute'; $stmt->execute([42]);
            $stage='fetch'; $row=$stmt->fetch(PDO::FETCH_ASSOC);
            if ($row !== ['id'=>42,'name'=>'Author 42']) throw new RuntimeException('Unexpected user');
            echo json_encode($row, JSON_THROW_ON_ERROR);
            return;
        case '/search':
            $stage='prepare'; $stmt=$db->prepare('SELECT p.id,p.title,a.name AS author FROM tensekai_bench_posts p JOIN tensekai_bench_authors a ON a.id=p.author_id WHERE p.id>=? ORDER BY p.id LIMIT 25');
            $stage='execute'; $stmt->execute([100]);
            $stage='fetch'; $rows=$stmt->fetchAll(PDO::FETCH_ASSOC);
            if (count($rows)!==25 || $rows[0]['id']!==100 || $rows[24]['id']!==124) throw new RuntimeException('Unexpected search results');
            echo json_encode($rows, JSON_THROW_ON_ERROR);
            return;
        case '/crud':
            if ($_SERVER['REQUEST_METHOD']!=='POST') {http_response_code(405);echo '{"ok":false}';return;}
            $stage='begin'; $db->beginTransaction();
            $pg = $db->getAttribute(PDO::ATTR_DRIVER_NAME) === 'pgsql';
            $stage='prepare'; $stmt=$db->prepare('INSERT INTO tensekai_bench_writes (value) VALUES (?)'.($pg?' RETURNING id':''));
            $stage='execute'; $stmt->execute(['created']);
            $id=$pg ? $stmt->fetchColumn() : $db->lastInsertId();
            if ($pg) $stmt->closeCursor();
            $stage='prepare'; $stmt=$db->prepare('UPDATE tensekai_bench_writes SET value=? WHERE id=?');
            $stage='execute'; $stmt->execute(['updated',$id]);
            if ($stmt->rowCount()!==1) throw new RuntimeException('Unexpected update count');
            $stage='prepare'; $stmt=$db->prepare('SELECT value FROM tensekai_bench_writes WHERE id=?');
            $stage='execute'; $stmt->execute([$id]);
            if ($stmt->fetchColumn()!=='updated') throw new RuntimeException('Unexpected row');
            $stmt->closeCursor();
            $stage='prepare'; $stmt=$db->prepare('DELETE FROM tensekai_bench_writes WHERE id=?');
            $stage='execute'; $stmt->execute([$id]);
            if ($stmt->rowCount()!==1) throw new RuntimeException('Unexpected delete count');
            $stage='commit'; $db->commit();
            $ok=true;
            break;
        default:
            http_response_code(404);echo '{"ok":false}';return;
    }
    if (!$ok) throw new RuntimeException('Unexpected database result');
    echo '{"ok":true}';
} catch (Throwable $e) {
    if (isset($db) && $db->inTransaction()) {try {$db->rollBack();} catch (Throwable) {}}
    // Do not log DSN, credentials, query arguments or exception content.
    $state='unknown'; $vendor=0;
    if ($e instanceof PDOException) {
        $raw=(string)($e->errorInfo[0] ?? $e->getCode());
        if (preg_match('/^[A-Z0-9]{5}$/D',$raw)) $state=$raw;
        $code=$e->errorInfo[1] ?? 0;
        if (is_int($code) && $code>=0 && $code<=99999) $vendor=$code;
    }
    // Only allowlisted diagnostics. Never dump exception message or stack trace.
    error_log("PHRUNNER_DB_ERROR stage=$stage state=$state vendor=$vendor class=".($e instanceof PDOException?'PDOException':'other'));
    http_response_code(500);
    echo '{"ok":false}';
}
