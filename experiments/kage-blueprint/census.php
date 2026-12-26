<?php
declare(strict_types=1);

/**
 * First Kage Blueprint qualification step: typed graph census + reconstruction
 * of an intentionally restricted pure-data graph. Never execute application
 * getters or __serialize/__unserialize, never print values or addresses. Real
 * framework graphs are inspected, not treated as safe clone inputs.
 */
final class Census
{
    private SplObjectStorage $seen;
    private array $counts=[];
    private array $objects=[];
    private array $blockers=[];
    private int $budget=200000;
    public function __construct(){ $this->seen=new SplObjectStorage(); }
    private function count(string $name):void { $this->counts[$name]=($this->counts[$name]??0)+1; }
    private function blocker(string $name):void { $this->blockers[$name]=($this->blockers[$name]??0)+1; }
    public function visit(mixed $v,int $depth=0):void{
        if(--$this->budget<0||$depth>96){$this->blocker('bounded traversal limit');return;}
        if(is_object($v)){
            if($this->seen->contains($v)){$this->count('object_reference');return;}
            $this->seen->attach($v);
            $class=get_class($v);$this->objects[$class]=($this->objects[$class]??0)+1;
            $r=new ReflectionObject($v);
            if($v instanceof Closure){
                $this->blocker('closure requires native code/capture reconstruction');
                $fn=new ReflectionFunction($v);
                $bound=$fn->getClosureThis();if($bound!==null)$this->visit($bound,$depth+1);
                foreach($fn->getStaticVariables() as $value)$this->visit($value,$depth+1);
                return;
            }
            if($r->isInternal()&&$class!==stdClass::class){
                $this->blocker('internal object '.$class);return;
            }
            // Cast reads stored instance properties, not getters/magic access.
            foreach((array)$v as $value)$this->visit($value,$depth+1);
            return;
        }
        if(is_array($v)){
            $this->count('array');
            foreach($v as $key=>$value){
                if(ReflectionReference::fromArrayElement($v,$key)!==null){
                    $this->count('array_reference');$this->blocker('reference identity needs typed relocation');
                }
                $this->visit($value,$depth+1);
            }
            return;
        }
        if(is_resource($v)||gettype($v)==='resource (closed)'){$this->blocker('native resource');return;}
        if(is_string($v)){$this->count('string');$this->counts['string_bytes']=($this->counts['string_bytes']??0)+strlen($v);return;}
        $this->count(gettype($v));
    }
    public function result():array{
        arsort($this->objects);arsort($this->blockers);ksort($this->counts);
        return ['counts'=>$this->counts,'total_unique_objects'=>$this->seen->count(),
            'top_object_types'=>array_slice($this->objects,0,20,true),
            'blockers'=>$this->blockers,'budget_remaining'=>$this->budget];
    }
}

/** Restricted graph model: scalars, PHP arrays without references, and
 * stdClass graphs including cycles. Explicitly reject everything else;
 * do not invoke arbitrary constructors, magic code or serialize methods.
 * Native Zend closure/object/allocator relocation is a separate task. */
final class PureBlueprint
{
    private SplObjectStorage $ids;
    private array $nodes=[];
    private int $limit=4096;
    public function __construct(){ $this->ids=new SplObjectStorage(); }
    private function encode(mixed $v,int $depth=0):array{
        if(--$this->limit<0||$depth>64)throw new LogicException('graph bound');
        if(is_object($v)&&get_class($v)===stdClass::class){
            if($this->ids->contains($v))return ['ref',$this->ids[$v]];
            $id=count($this->nodes);$this->ids[$v]=$id;$this->nodes[$id]=[];
            foreach((array)$v as $k=>$value)$this->nodes[$id][$k]=$this->encode($value,$depth+1);
            return ['ref',$id];
        }
        if(is_array($v)){
            $out=[];foreach($v as $k=>$value){
                if(ReflectionReference::fromArrayElement($v,$k)!==null)throw new LogicException('reference unsupported');
                $out[$k]=$this->encode($value,$depth+1);
            }return ['array',$out];
        }
        if(is_null($v)||is_scalar($v))return ['value',$v];
        throw new LogicException('unsupported graph type');
    }
    public function capture(mixed $root):array{
        return ['root'=>$this->encode($root),'nodes'=>$this->nodes];
    }
    public static function materialize(array $blueprint):mixed{
        $objects=array_map(static fn()=>new stdClass(),$blueprint['nodes']);
        $decode=static function(array $encoded)use(&$decode,$objects):mixed{
            [$tag,$v]=$encoded;
            if($tag==='ref')return $objects[$v];
            if($tag==='value')return $v;
            if($tag==='array')return array_map($decode,$v);
            throw new LogicException('invalid blueprint tag');
        };
        foreach($blueprint['nodes'] as $id=>$properties)foreach($properties as $key=>$value)$objects[$id]->{$key}=$decode($value);
        return $decode($blueprint['root']);
    }
}
function pureProof():void{
    $master=new stdClass();$child=new stdClass();$master->first=$child;$master->second=$child;
    $master->map=['data'=>42,'child'=>$child];$child->owner=$master;$child->secret='neutral';
    $model=(new PureBlueprint())->capture($master);
    $a=PureBlueprint::materialize($model);$b=PureBlueprint::materialize($model);
    if($a===$b||$a->first!==$a->second||$a->first!==$a->map['child']||$a->first->owner!==$a)throw new LogicException('graph identity');
    $a->first->secret='private-A';$a->map['data']=99;
    if($b->first->secret!=='neutral'||$master->first->secret!=='neutral'||$b->map['data']!==42)throw new LogicException('world mutation leak');
    try{(new PureBlueprint())->capture(static fn()=>1);throw new RuntimeException('unsupported graph accepted');}
    catch(LogicException){}
    echo "KAGE_BLUEPRINT_PURE_PROOF_OK cycles identities isolated mutation, unsupported closure rejected\n";
}
pureProof();
$framework=$argv[1]??'pure';
if($framework==='pure')exit(0);
$appRoot=realpath($argv[2]??'')?:throw new RuntimeException('app root missing');
chdir($appRoot);require $appRoot.'/vendor/autoload.php';
if($framework==='laravel'){
    $start=hrtime(true);
    $app=require $appRoot.'/bootstrap/app.php';
    $app->instance('fixture.boot',bin2hex(random_bytes(8)));
    $app->instance('fixture.autoload',bin2hex(random_bytes(8)));
    $app->scoped('fixture.scope',static fn()=>request()->header('X-Fixture-Identity'));
    Illuminate\Foundation\Application::setInstance($app);
    Illuminate\Support\Facades\Facade::clearResolvedInstances();
    Illuminate\Support\Facades\Facade::setFacadeApplication($app);
    $kernel=Tensekai\Adapters\Laravel\Lifecycle::bootstrap($app, Illuminate\Http\Request::create('http://localhost/'));
    Tensekai\Adapters\Laravel\Lifecycle::materializeNeutralServices($app);
    $warmup=static function($app,$kernel){
    for($i=0;$i<64;$i++){
        [$status,$headers,$body]=\Tensekai\Adapters\Laravel\SnapshotDispatcher::dispatch($app,$kernel,'GET','/probe?bench=1','',[]);
        if($status!==200||$body!=='{"identity":null,"scope":null,"cookie":null,"header":null,"boot":null,"autoload":null}')throw new RuntimeException('neutral prewarm mismatch');
    }
    [$status,$headers,$body]=\Tensekai\Adapters\Laravel\SnapshotDispatcher::dispatch($app,$kernel,'GET','/__sandbox/prewarm','',[]);
    $row=json_decode($body,true,512,JSON_THROW_ON_ERROR);
    if($status!==200||$row['previous_config']!==null||$row['previous_binding']!==null||$row['identity']!==null||!$row['request_binding']||!$row['application_binding'])throw new RuntimeException('neutral sandbox prewarm mismatch');
    \Tensekai\Adapters\Laravel\SnapshotDispatcher::dispatch($app,$kernel,'GET','/__jit','',[]);
    error_log("TENSEKAI_FIXTURE_NEUTRAL_WARMUP_OK");
};
    $warmup($app,$kernel);
    $app->forgetScopedInstances();gc_collect_cycles();
    $boot=[$app,$kernel];
}elseif($framework==='symfony'){
    $start=hrtime(true);
    require_once $appRoot.'/Kernel.php';
    $kernel=new FixtureKernel('blueprint-census');
    $kernel->boot();
    $warmup=static function($kernel){
    $container=$kernel->getContainer();
    $container->get('fixture.unreset');$container->get('fixture.state');
    for($i=0;$i<64;$i++){
        [$status,$headers,$body]=\Tensekai\Adapters\Symfony\SnapshotDispatcher::dispatch($kernel,'GET','/probe?bench=1','',[]);
        if($status!==200||$body!=='{"identity":null,"header":null,"cookie":null,"boot":null,"autoload":null}')throw new RuntimeException('neutral prewarm mismatch');
    }
    foreach(['GET','POST'] as $method){
        [$status,$headers,$body]=\Tensekai\Adapters\Symfony\SnapshotDispatcher::dispatch($kernel,$method,'/probe',$method==='POST'?'{}':'',$method==='POST'?[['content-type','application/json']]:[]);
        $row=json_decode($body,true,512,JSON_THROW_ON_ERROR);
        if($status!==200||$row['identity']!==null||$row['header']!==null||$row['cookie']!==null)throw new RuntimeException('neutral input prewarm mismatch');
    }
    [$status,$headers,$body]=\Tensekai\Adapters\Symfony\SnapshotDispatcher::dispatch($kernel,'GET','/__sandbox/prewarm','',[]);
    $row=json_decode($body,true,512,JSON_THROW_ON_ERROR);
    if($status!==200||$row['previous']!==null||$row['identity']!==null||!$row['kernel_binding'])throw new RuntimeException('neutral sandbox prewarm mismatch');
    \Tensekai\Adapters\Symfony\SnapshotDispatcher::dispatch($kernel,'GET','/__jit','',[]);
    $kernel->boot();
    if($container->get('fixture.state')->identity!==null||$container->get('fixture.unreset')->identity!==null||$container->get('request_stack')->getCurrentRequest()!==null)
        throw new RuntimeException('non-neutral baseline');
    error_log("TENSEKAI_FIXTURE_NEUTRAL_WARMUP_OK");
};
    $warmup($kernel);gc_collect_cycles();
    $boot=[$kernel,$kernel->getContainer()];
}else throw new RuntimeException('unknown framework');
$elapsed=(hrtime(true)-$start)/1e6;
$c=new Census();$c->visit($boot);
echo "KAGE_BLUEPRINT_FRAMEWORK_CENSUS ".json_encode(['framework'=>$framework,'boot_ms'=>$elapsed,'php_peak_bytes'=>memory_get_peak_usage(true)]+$c->result(),JSON_THROW_ON_ERROR)."\n";
