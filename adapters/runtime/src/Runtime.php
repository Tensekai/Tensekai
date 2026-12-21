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
                preg_match("/[\x00-\x08\x0a-\x1f\x7f]/", $pair[1]) ||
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

    /** Only the native owner opens registration, never a userland lookalike. */
    private static function bufferedRegistration(): bool
    {
        foreach (['tensekai_probe_buffered_registration','tensekai_probe_buffered_register'] as $fn) {
            if (!function_exists($fn) || !(new \ReflectionFunction($fn))->isInternal()) return false;
        }
        return \tensekai_probe_buffered_registration();
    }

    private static function mode(?string $mode): string
    {
        $configured = $mode ?? getenv('TENSEKAI_RUNTIME_MODE');
        if ($mode === null && ($configured === false || $configured === '')) {
            // The server alone admits a world. A native registration probe
            // selects callbacks only inside an already admitted bootstrap.
            // Classic discovery still executes the real request, not a snapshot.
            if (self::bufferedRegistration()) return 'isekai';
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
            if (self::bufferedRegistration()) return $bootstrap();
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
            if (self::bufferedRegistration()) {
                if (!\tensekai_probe_buffered_register(static fn($method,$uri,$body,$headers,$server)=>
                    self::buffered($handler,$method,$uri,$body,$headers,$server))) {
                    throw new \RuntimeException('Buffered owner registration failed');
                }
                return;
            }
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

    /** Generic buffered HTTP, not full SAPI. Metadata originates in Rust's
     * admitted ingress; the request body belongs to the four-argument API.
     * No second dispatch or fallback after a handler error. */
    private static function buffered(callable $handler, string $method, string $uri, string $body, array $headers, array $server): array
    {
        $_SERVER = $server;
        $_GET = [];
        parse_str($server['QUERY_STRING'] ?? '', $_GET);
        $_POST = $_COOKIE = $_FILES = [];
        $contentType = strtolower(trim(explode(';',$server['CONTENT_TYPE'] ?? '',2)[0]));
        if ($method === 'POST' && $contentType === 'application/x-www-form-urlencoded') {
            parse_str($body, $_POST);
        }
        // Normal Cookie pairs; first value wins as in the PHP cookie parser.
        foreach (explode(';', $server['HTTP_COOKIE'] ?? '') as $part) {
            $pair = explode('=', trim($part), 2);
            if (count($pair) !== 2 || $pair[0] === '') continue;
            parse_str(rawurlencode($pair[0]).'='.rawurlencode(rawurldecode($pair[1])),$parsed);
            $_COOKIE += $parsed;
        }
        $_REQUEST=[];
        foreach (str_split(strtoupper(ini_get('request_order') ?: ini_get('variables_order') ?: 'GP')) as $kind) {
            if ($kind === 'G') $_REQUEST = array_replace_recursive($_REQUEST,$_GET);
            elseif ($kind === 'P') $_REQUEST = array_replace_recursive($_REQUEST,$_POST);
            elseif ($kind === 'C') $_REQUEST = array_replace_recursive($_REQUEST,$_COOKIE);
        }
        $level = ob_get_level();
        if (!ob_start()) throw new \RuntimeException('Cannot isolate buffered handler output');
        $failure = [500,[['Content-Type','text/plain; charset=utf-8'],['Cache-Control','no-store']],'Internal Server Error'];
        try {
            $result = self::validate($handler($method,$uri,$body,$headers));
            $size = 0;
            foreach ($result[1] as [$name,$value]) $size += 4+strlen($name)+strlen($value);
            // Exact original owner ABI bounds, including length prefixes.
            if (strlen($result[2]) > 65536 || $size > 16384) $result = $failure;
        } catch (\Throwable $e) {
            // Log no request data or exception message, which may be sensitive.
            error_log('Tensekai buffered handler rejected: '.get_class($e));
            $result = $failure;
        } finally {
            // Destroyed/replaced or retained output buffers are unsupported.
            // A failure here is fail-closed at the native ownership boundary.
            if (ob_get_level() !== $level+1) throw new \RuntimeException('Unbalanced buffered handler output');
            $output = ob_get_clean();
            if ($output === false) throw new \RuntimeException('Cannot release buffered handler output');
        }
        return $output === '' ? $result : $failure;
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
