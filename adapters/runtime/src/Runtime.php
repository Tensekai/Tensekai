<?php
declare(strict_types=1);
namespace Tensekai;

/** Experimental, framework-free buffered HTTP lifecycle. */
final class Runtime
{
    private mixed $application;
    private \Closure $handler;

    private function __construct(callable $bootstrap, callable $handler)
    {
        $this->application = $bootstrap();
        $this->handler = \Closure::fromCallable($handler);
    }

    public static function boot(callable $bootstrap, callable $handler): self
    {
        return new self($bootstrap, $handler);
    }

    /** Return status, ordered header pairs and body. No fallback after dispatch. */
    public function dispatch(string $method, string $uri, string $body, array $headers): array
    {
        return self::validate(($this->handler)($this->application, $method, $uri, $body, $headers));
    }

    private static function validate(mixed $response): array
    {
        if (!is_array($response) || count($response) !== 3 ||
            !is_int($response[0] ?? null) || $response[0] < 200 || $response[0] > 599 ||
            !is_array($response[1] ?? null) || !is_string($response[2] ?? null)) {
            throw new \UnexpectedValueException('Invalid buffered HTTP response');
        }
        foreach ($response[1] as $pair) {
            if (!is_array($pair) || count($pair) !== 2 ||
                !is_string($pair[0] ?? null) || !is_string($pair[1] ?? null) ||
                !preg_match("/^[!#$%&'*+.^_~0-9A-Za-z\x60|-]+$/D", $pair[0]) ||
                strpbrk($pair[1], "\r\n\0") !== false ||
                in_array(strtolower($pair[0]), ['connection','transfer-encoding','content-length'], true)) {
                throw new \UnexpectedValueException('Invalid buffered HTTP header');
            }
        }
        return $response;
    }

    /** Native entrypoint availability is not equivalent to registration eligibility. */
    private static function nativeApi(): ?array
    {
        foreach ([['tensekai_once','tensekai_request'],['phrunner_run_once','phrunner_on_request']] as [$once,$request]) {
            if (function_exists($once) && function_exists($request) &&
                (new \ReflectionFunction($once))->isInternal() &&
                (new \ReflectionFunction($request))->isInternal()) {
                return [$once,$request];
            }
        }
        return null;
    }

    private static function mode(?string $mode): string
    {
        $configured = $mode ?? getenv('TENSEKAI_RUNTIME_MODE');
        if ($mode === null && ($configured === false || $configured === '')) {
            // The server alone admits a world. A native registration probe
            // selects callbacks only inside an already admitted bootstrap.
            // Classic discovery still executes the real request, not a snapshot.
            foreach (['tensekai_native_registration','tensekai_classic_discovery'] as $probe) {
                if (function_exists($probe) && (new \ReflectionFunction($probe))->isInternal()
                    && $probe() && self::nativeApi() !== null) {
                    return 'isekai';
                }
            }
            return 'classic';
        }
        $mode = $configured;
        if (!in_array($mode, ['classic','isekai'], true)) {
            throw new \InvalidArgumentException('Unknown runtime mode');
        }
        return $mode;
    }

    private static function requireNativeApi(): array
    {
        return self::nativeApi() ?? throw new \RuntimeException('ISEKAI registration API unavailable');
    }

    /**
     * Initialize and return application state, independently of request registration.
     * In Classic this is ordinary PHP execution; in ISEKAI use native bootstrap.
     * The mode must come from trusted deployment configuration, not HTTP headers.
     */
    public static function runOnce(callable $bootstrap, ?string $mode = null): mixed
    {
        if (self::mode($mode) === 'isekai') {
            [$once] = self::requireNativeApi();
            return $once($bootstrap);
        }
        return $bootstrap();
    }

    /**
     * Register/execute a buffered handler accepting method, URI, body and headers.
     * Capture the return value of runOnce() in a closure, even in a separate file.
     * A failure after native registration or dispatch is never retried in Classic.
     */
    public static function request(callable $handler, ?string $mode = null): void
    {
        if (self::mode($mode) === 'isekai') {
            [,$request] = self::requireNativeApi();
            $native = function_exists('tensekai_buffered_dispatch')
                && (new \ReflectionFunction('tensekai_buffered_dispatch'))->isInternal();
            $request(static fn()=>self::emit($handler, $native), true);
            return;
        }
        self::emit($handler);
    }

    /** Convenience form of the same two operations. */
    public static function run(callable $bootstrap, callable $handler, ?string $mode = null): void
    {
        $mode = self::mode($mode);
        $app = self::runOnce($bootstrap, $mode);
        self::request(static fn($method,$uri,$body,$headers)=>$handler($app,$method,$uri,$body,$headers), $mode);
    }

    private static function emit(callable $handler, bool $native = false): void
    {
        if ($native) {
            $response = \tensekai_buffered_dispatch($handler);
        } else {
        $headers = [];
        foreach ($_SERVER as $key=>$value) {
            if (is_string($value) && str_starts_with($key,'HTTP_')) {
                $headers[] = [str_replace('_','-',substr($key,5)),$value];
            } elseif (is_string($value) && in_array($key,['CONTENT_TYPE','CONTENT_LENGTH'],true)) {
                $headers[] = [str_replace('_','-',$key),$value];
            }
        }
        $response = $handler(
            (string)($_SERVER['REQUEST_METHOD'] ?? 'GET'),
            (string)($_SERVER['REQUEST_URI'] ?? '/'),
            (string)file_get_contents('php://input'), $headers
        );
        }
        [$status,$headers,$body] = self::validate($response);
        if (headers_sent()) throw new \RuntimeException('Headers already sent');
        http_response_code($status);
        foreach ($headers as [$name,$value]) header($name.': '.$value,false);
        if (($_SERVER['REQUEST_METHOD'] ?? 'GET') !== 'HEAD' && !in_array($status,[204,304],true)) echo $body;
    }
}
