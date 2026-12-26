<?php
declare(strict_types=1);

use Tensekai\Tooling\EntrypointInspector as Inspector;

require __DIR__.'/../tools/EntrypointInspector.php';
if (!function_exists('token_get_all')) {
    throw new RuntimeException('Tokenizer extension is required for this gate');
}

$marker = tempnam(sys_get_temp_dir(), 'tensekai-observer-');
unlink($marker);
$file = var_export($marker, true);
$combined = '<?php declare(strict_types=1); \Tensekai\Runtime::run('
    .'static function () {file_put_contents('.$file.', "unwanted");},'
    .'static function ($app) {return [200, [], "text } \x7b {$app}"];});';
$split = '<?php $app = \Tensekai\Runtime::runOnce(static function () {return new stdClass;});'
    .'\Tensekai\Runtime::request(static function () use ($app): array {return [200, [], "ok"];});';
$cases = [
    'combined declaration' => [$combined, 'combined-candidate'],
    'split declaration' => [$split, 'split-candidate'],
    'plain script' => ['<?php echo "classic";', 'classic'],
    'comment lookalike' => ['<?php /* '.substr($combined, 6).' */', 'classic'],
    'string lookalike' => ['<?php $data='.var_export($combined,true).';', 'classic'],
    'conditional registration' => ['<?php if (false) { '.substr($split,6).' }','classic'],
    'unqualified class' => [str_replace('\Tensekai\Runtime', 'Runtime', $split), 'classic'],
    'foreign class' => [str_replace('\Tensekai\Runtime', '\Foreign\Runtime', $split), 'classic'],
    'capture mismatch' => [str_replace('use ($app)', 'use ($other)', $split), 'classic'],
    'trailing side effect' => [$combined.'file_put_contents('.$file.', "unwanted");', 'classic'],
    'top-level include' => [str_replace('<?php ', '<?php require "other.php"; ', $split), 'classic'],
    'missing request registration' => [explode(';\Tensekai\Runtime::request', $split, 2)[0].';', 'classic'],
    'invalid syntax' => [substr($split, 0, -5), 'classic'],
    'oversized source' => [$combined.str_repeat(' ',Inspector::MAX_BYTES), 'classic'],
];
try {
    foreach ($cases as $name => [$source,$expected]) {
        $actual = Inspector::inspect($source);
        if ($actual !== $expected) {
            throw new RuntimeException("$name: expected $expected, got $actual");
        }
        clearstatcache(true,$marker);
        if (file_exists($marker)) {
            throw new RuntimeException("$name: application code ran during inspection");
        }
    }
} finally {
    if (file_exists($marker)) {
        unlink($marker);
    }
}
echo 'TENSEKAI_STATIC_ENTRYPOINT_INSPECTION_OK cases='.count($cases)."\n";

$snapshotPrefix='<?php require_once dirname(__DIR__).\'/vendor/autoload.php\'; ';
$official=$snapshotPrefix.'if (\Tensekai\Adapters\Laravel\Laravel::serve(fn()=>require dirname(__DIR__).\'/bootstrap/app.php\')) return; echo "classic fallback";';
$withVariables=$snapshotPrefix.'$factory=static function(){return new stdClass;}; $warmup=null; if (\Tensekai\Adapters\Laravel\Laravel::serve($factory,$warmup)) return;';
$officialCases=[
    'documented Laravel'=>[$official,'laravel'],
    'explicit neutral closure'=>[$withVariables,'laravel'],
    'Symfony import'=>['<?php use Tensekai\Adapters\Symfony\Symfony as Adapter; require __DIR__.\'/../vendor/autoload.php\'; if(Adapter::serve(static fn()=>new Kernel())){return;}','symfony'],
    'Symfony explicit third callback'=>[$snapshotPrefix.'$warmup=static function($kernel){}; if(\Tensekai\Adapters\Symfony\Symfony::serve(static fn()=>new Kernel(),null,$warmup))return;','symfony'],
    'root variable'=>['<?php $appRoot=dirname(__DIR__); require $appRoot.\'/vendor/autoload.php\'; if(\Tensekai\Adapters\Laravel\Laravel::serve(fn()=>require $appRoot.\'/bootstrap/app.php\'))return;','laravel'],
    'PHP factory and independent handler'=>[$snapshotPrefix.'$bootstrap=static fn()=>["a"=>1]; $handler=static function($state,$request){return "ok";}; if(\Tensekai\Adapters\Php\Php::serve($bootstrap,$handler))return;','php'],
    'PHP neutral warmup'=>[$snapshotPrefix.'if(\Tensekai\Adapters\Php\Php::serve(static fn()=>null,static fn($state,$request)=>"ok",static function($state){}))return;','php'],
    'PHP typed handler'=>[$snapshotPrefix.'$bootstrap=static fn()=>null; $handler=static function($state,$request): \Tensekai\Adapters\Php\Response {return new \Tensekai\Adapters\Php\Response;}; if(\Tensekai\Adapters\Php\Php::serve($bootstrap,$handler))return;','php'],
    'PHP typed arrow handler'=>[$snapshotPrefix.'if(\Tensekai\Adapters\Php\Php::serve(static fn():array=>[],static fn($state,$request):string=>"ok"))return;','php'],
    'PHP missing handler'=>[$snapshotPrefix.'if(\Tensekai\Adapters\Php\Php::serve(static fn()=>null))return;','classic'],
    'PHP eager handler call'=>[$snapshotPrefix.'if(\Tensekai\Adapters\Php\Php::serve(static fn()=>null,makeHandler()))return;','classic'],
    'PHP null required handler'=>[$snapshotPrefix.'if(\Tensekai\Adapters\Php\Php::serve(static fn()=>null,null))return;','classic'],
    'PHP surplus argument'=>[$snapshotPrefix.'if(\Tensekai\Adapters\Php\Php::serve(static fn()=>null,static fn($app,$request)=>"ok",null,null))return;','classic'],
    'PHP unguarded registration'=>[$snapshotPrefix.'\Tensekai\Adapters\Php\Php::serve(static fn()=>null,static fn($state,$request)=>"ok");','classic'],
    'adapter not invoked'=>[$snapshotPrefix.'echo "classic";','classic'],
    'global side effect'=>[$snapshotPrefix.'file_put_contents('.$file.', "unwanted");'.substr($official,strlen($snapshotPrefix)),'classic'],
    'eager factory argument'=>[$snapshotPrefix.'if(\Tensekai\Adapters\Laravel\Laravel::serve(makeApp()))return;','classic'],
    'comment spoof'=>[$snapshotPrefix.'/* if(\Tensekai\Adapters\Laravel\Laravel::serve(fn()=>null))return; */ echo "classic";','classic'],
    'unguarded registration'=>[$snapshotPrefix.'\Tensekai\Adapters\Laravel\Laravel::serve(fn()=>null);','classic'],
    'foreign adapter'=>[str_replace('\Tensekai\Adapters\Laravel\Laravel','\Other\Laravel',$official),'classic'],
    'non-composer include'=>[str_replace('/vendor/autoload.php','/other.php',$official),'classic'],
    'no return guard'=>[str_replace('return;','echo "x";',$official),'classic'],
];
foreach($officialCases as $name=>[$source,$expected]){
    $actual=Inspector::inspectSnapshot($source);
    if($actual!==$expected)throw new RuntimeException("$name: expected $expected, got $actual");
    if(Inspector::neutralPlan($source)!==null)throw new RuntimeException("$name: official adapter became literal plan");
    clearstatcache(true,$marker);
    if(file_exists($marker)){unlink($marker);throw new RuntimeException("$name: app code executed");}
}
echo 'TENSEKAI_OFFICIAL_SNAPSHOT_DISCOVERY_OK cases='.count($officialCases)."\n";
