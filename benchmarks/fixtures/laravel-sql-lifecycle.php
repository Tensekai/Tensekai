<?php
declare(strict_types=1);

namespace Tensekai\Adapters\Laravel;

use Illuminate\Contracts\Http\Kernel;
use Illuminate\Database\MySqlConnection;
use Illuminate\Database\PostgresConnection;
use Illuminate\Foundation\Application;
use Illuminate\Http\Request;
use Symfony\Component\HttpFoundation\Response;

/** @internal Shared framework lifecycle for the managed SAPI and benchmark transports. */
final class Lifecycle
{
    public static function bootstrap(Application $app, Request $neutralRequest): Kernel
    {
        $app->instance('request', $neutralRequest);
        $kernel = $app->make(Kernel::class);
        $kernel->bootstrap();
        return $kernel;
    }

    /** @return array{0:Response,1:int,2:int} */
    public static function dispatch(Kernel $kernel, Request $request, bool $profile = false): array
    {
        if ($profile) $start = hrtime(true);
        $response = $kernel->handle($request);
        if ($profile) $handled = hrtime(true);
        $kernel->terminate($request, $response);
        return [$response, $profile ? $handled - $start : 0, $profile ? hrtime(true) - $handled : 0];
    }

    public static function materializeNeutralServices(Application $app): void
    {
        // Laravel 13 declares the canonical SortDirection enum in its
        // query builder defaults. Materialize it before neutral capture.
        if (enum_exists(\SortDirection::class) &&
            !(new \ReflectionEnum(\SortDirection::class))->isBacked()) {
            \SortDirection::cases();
        }
        foreach (['auth', 'view', 'events', 'router'] as $id) {
            if ($app->bound($id)) $app->make($id);
        }
        foreach ([
            \Carbon\Carbon::class, \Carbon\CarbonImmutable::class, \Illuminate\Support\Carbon::class,
            \Illuminate\Database\Connection::class, MySqlConnection::class, PostgresConnection::class,
            \Illuminate\Http\JsonResponse::class, \Symfony\Component\HttpFoundation\JsonResponse::class,
        ] as $class) {
            (new \ReflectionClass($class))->getStaticProperties();
        }
    }

    /** Release all materialized PDOs without resolving lazy connections. */
    public static function releaseDatabase(Application $app, array $bootConnections = []): void
    {
        if (!$app->resolved('db')) return;
        $failure = null;
        $manager = $app->make('db');
        foreach ($manager->getConnections() as $name => $db) {
            $write = $read = $direct = null;
            try {
                // Preserve Laravel's nested rollback events and callbacks.
                while (($level = $db->transactionLevel()) > 0) {
                    $db->rollBack();
                    if ($db->transactionLevel() >= $level) {
                        throw new \RuntimeException('Database rollback made no progress');
                    }
                }
                // Raw getters deliberately do not instantiate lazy PDOs.
                // Laravel 13 also has a separate direct connection.
                $write = $db->getRawPdo();
                $read = $db->getRawReadPdo();
                $direct = method_exists($db, 'getRawDirectPdo') ? $db->getRawDirectPdo() : null;
                if ($write instanceof \PDO && $write->inTransaction()) $write->rollBack();
                if ($read instanceof \PDO && $read !== $write && $read->inTransaction()) $read->rollBack();
                if ($direct instanceof \PDO && $direct !== $write && $direct !== $read && $direct->inTransaction()) $direct->rollBack();
                $db->flushQueryLog();
                $db->forgetRecordModificationState();
            } catch (\Throwable $e) {
                $failure ??= $e;
            } finally {
                // A failed cleanup on one connection must not prevent release
                // of other connections. The native boundary recycles on error.
                // Remove the manager's reference as well as its PDOs. The
                // wrapper has a callback bound to the manager; leaving it in
                // the cache survives request cleanup. The native pool keeps
                // ownership of the underlying physical connection.
                try {
                    $manager->purge($name);
                    // Only dispose of stock wrappers created after bootstrap.
                    // Laravel's grammar points back to its owning connection.
                    if (in_array($db::class, [MySqlConnection::class, PostgresConnection::class], true)
                        && !in_array($db, $bootConnections, true)) {
                        $db->unsetTransactionManager();
                        $db->unsetEventDispatcher();
                        (function (): void {
                            $this->queryGrammar = null;
                            $this->schemaGrammar = null;
                            $this->reconnector = null;
                        })->call($db);
                    }
                }
                catch (\Throwable $e) { $failure ??= $e; }
                unset($write, $read, $direct);
            }
        }
        if ($failure !== null) throw $failure;
    }

}
