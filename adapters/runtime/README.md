# Internal experimental runtime facade — not the public Maseki

For supported framework-free applications install [tensekai/adapter-php](https://packagist.org/packages/tensekai/adapter-php) v0.3.0 and follow its tested entrypoint recipe. The code below is historical integration/testing material, not a second public PHP adapter.

Framework-free optional Composer package, not published or production qualified. Same business handler in Classic or ISEKAI. In Classic no native functions or server-specific code required. Use trusted deployment configuration `TENSEKAI_RUNTIME_MODE=isekai` only with a qualified server registration context; otherwise omit it (Classic). Explicit ISEKAI fails closed if the native API is absent; never catch and replay a dispatched request. The transitional internal tensekai-runtime ABI is accepted, pending the coordinated native rename. Ordinary unmodified PHP does not require this package.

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

Buffered status/header/body subset only; no streaming, upload, arbitrary RSHUTDOWN or security guarantees implied. The experimental HTTP snapshot gateway exercises boot()/dispatch() directly; qualification of run() with the production native registration ABI is a distinct integration gate. All business logic stays outside the runtime. No PHP framework dependency.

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

Both operations select the same trusted deployment mode. Keep that mode consistent between files; register a single request handler per entrypoint. Explicit ISEKAI requires the native registration context and fails closed when unavailable; no request is retried in Classic. `run()` is the convenience composition of the two operations. Run `php adapters/runtime/tests/smoke.php` for portable Classic parity and unavailable-native rejection. Native split registration still requires the production integration gate.
