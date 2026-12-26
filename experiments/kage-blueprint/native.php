<?php
declare(strict_types=1);
/* Controlled closure recipe deliberately independent of application boot.
 * Each consumer compiles only this recipe and materializes a private graph.
 * This is not an arbitrary framework-closure serializer. */
class BlueprintScope {
    public function __construct(private int $offset) {}
    public function recipe(object $context): Closure {
        return function(int $delta) use($context): array {
            static $calls=0;
            ++$calls;$context->count+=$delta;
            return [$this->offset,$calls,$context->count,$context===$context->self];
        };
    }
}
function insist(bool $ok,string $msg): void {if(!$ok)throw new RuntimeException($msg);}
$role=$argv[1]??'';
if($role==='master'){
    // This boot must occur exactly once, independently of the consumers.
    file_put_contents($argv[3],"bootstrap\n",FILE_APPEND|LOCK_EX);
    $model=['version'=>1,'offset'=>43,'count'=>7,'calls'=>0];
    file_put_contents($argv[2],json_encode($model,JSON_THROW_ON_ERROR),LOCK_EX);
    exit;
}
if($role!=='world')throw new LogicException('role');
$model=json_decode(file_get_contents($argv[2]),true,512,JSON_THROW_ON_ERROR);
insist($model['version']===1,'model version');
$placeholder=new stdClass();$placeholder->count=-100;$placeholder->self=$placeholder;
$dummy=new BlueprintScope(-1);
$template=$dummy->recipe($placeholder);
$world=new stdClass();$world->count=$model['count'];$world->self=$world;
$bound=new BlueprintScope($model['offset']);
$closure=kage_blueprint_rehydrate($template,['calls'=>$model['calls'],'context'=>$world],$bound);
unset($template,$dummy,$placeholder);
gc_collect_cycles();
insist($closure(5)===[43,1,12,true],'independent world first closure invocation');
insist($closure(2)===[43,2,14,true],'private static and capture');
$other=new stdClass();$other->count=7;$other->self=$other;
$template=(new BlueprintScope(-2))->recipe($other);
try{kage_blueprint_rehydrate($template,['calls'=>0,'wrong'=>$other],new BlueprintScope(43));throw new LogicException('accepted changed shape');}catch(ValueError){}
$ref=7;$refTemplate=static function()use(&$ref){return $ref;};
try{kage_blueprint_rehydrate($refTemplate,['ref'=>7]);throw new LogicException('accepted by-reference capture');}catch(ValueError){}
try{kage_blueprint_rehydrate(strlen(...),[]);throw new LogicException('accepted internal closure');}catch(ValueError){}
insist($world->count===14 && $other->count===7,'captures cross contamination');
echo "KAGE_BLUEPRINT_LOCAL_CODE_REHYDRATED world={$argv[3]}\n";
