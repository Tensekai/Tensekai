# Tensekai PHP runtime facade (experimental)

Framework-free optional Composer package, not published or production qualified. Same business handler in Classic or ISEKAI. In Classic no native functions or server-specific code required. Use trusted deployment configuration `TENSEKAI_RUNTIME_MODE=isekai` only with a qualified server registration context; otherwise omit it (Classic). Explicit ISEKAI fails closed if the native API is absent; never catch and replay a dispatched request. The transitional internal phrunner ABI is accepted, pending the coordinated native rename. Ordinary unmodified PHP does not require this package.

```php
require __DIR__.'/vendor/autoload.php';
\Tensekai\Runtime::run(
    static fn()=>['service'=>'example'],
    static fn($app,$method,$uri,$body,$headers)=>[
        200,[['Content-Type','application/json']],
        json_encode(['service'=>$app['service']],JSON_THROW_ON_ERROR)
    ]
);
```

Buffered status/header/body subset only; no streaming, upload, arbitrary RSHUTDOWN or security guarantees implied. The probe-derived complete HTTP server can exercise the public run()/runOnce()/request() contract in its CI-only buffered registration mode, without a benchmark worker script. The native registration is opened solely in an admitted owner bootstrap; both the bootstrap and captured closure are inside the original K128 world. The callback sees the exact admitted request method, URI, body and canonical headers, with ingress-derived `$_SERVER` and buffered query/form/cookie arrays. Multipart, `php://input`, SAPI header/streaming APIs, arbitrary extension and session lifecycles are not qualified by this adapter. Unsupported retained Fibers, resources, opaque objects, shutdown callbacks or unbalanced output state fail closed; ordinary handler exceptions and out-of-bound buffered responses return 500 without replay. The normal full SAPI path remains necessary for applications requiring those unsupported features. All business logic stays outside the runtime. No PHP framework dependency.

### Separate bootstrap and request files

```php
// bootstrap.php
use Tensekai\Runtime;
$app = Runtime::runOnce(static fn() => new Application());

```

```php
// index.php
use Tensekai\Runtime;
require __DIR__.'/bootstrap.php';
Runtime::request(
    static fn($method,$uri,$body,$headers) =>
        $app->handle($method,$uri,$body,$headers)
);

```

Both operations select the same trusted deployment mode. Keep that mode consistent between files; register a single request handler per entrypoint. Explicit ISEKAI requires the native registration context and fails closed when unavailable; no request is retried in Classic. `run()` is the convenience composition of the two operations. Run `php adapters/runtime/tests/smoke.php` for portable Classic parity and unavailable-native rejection. Native split and combined registration are exercised by `python3 tests/probe_owner_generic.py PATH_TO_PHRUNNER RESULTS_DIR` with the CI-built probe-owner integration binary. This is a restricted capability gate, not universal production qualification.
