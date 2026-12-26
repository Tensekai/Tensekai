#!/usr/bin/env python3
"""Edit only disposable CI package copies; never publish a changed adapter."""
from pathlib import Path
import sys
framework=sys.argv[1]
order=Path('_optimized_adapter/src/SnapshotDispatcher.php')
source=order.read_text()
old="""            $_REQUEST=[];
            foreach(str_split(ini_get('request_order')?:ini_get('variables_order')) as $source){
                $values=match($source){'G'=>$_GET,'P'=>$_POST,'C'=>$_COOKIE,default=>[]};
                if($values!==[])$_REQUEST=$_REQUEST===[]?$values:array_replace_recursive($_REQUEST,$values);
            }"""
new="""            $order=ini_get('request_order')?:ini_get('variables_order');
            if($order==='GP'){
                $_REQUEST=$_POST===[]?$_GET:($_GET===[]?$_POST:array_replace_recursive($_GET,$_POST));
            } else {
                $_REQUEST=[];
                foreach(str_split($order) as $source){
                    $values=match($source){'G'=>$_GET,'P'=>$_POST,'C'=>$_COOKIE,default=>[]};
                    if($values!==[])$_REQUEST=$_REQUEST===[]?$values:array_replace_recursive($_REQUEST,$values);
                }
            }"""
assert source.count(old)==1
order.write_text(source.replace(old,new))
glob=Path('_globals_adapter/src/SnapshotDispatcher.php')
source=glob.read_text()
if framework=='laravel':
    serve=Path('_globals_adapter/src/Laravel.php');s=serve.read_text()
    needle='$server,$nativeLifecycle,$canonical,false,$nativeShutdown)'
    assert s.count(needle)==1
    # Existing adapter's native-global-restoration API and guard, originally
    # disabled in Serve. Keep the existing guard intact.
    serve.write_text(s.replace(needle,'$server,$nativeLifecycle,$canonical,true,$nativeShutdown)'))
else:
    # CI-only, closed register path: request world plus existing native
    # callback and canonical ABI are both established during registration.
    needle='bool $canonicalHeaders=false,bool $nativeShutdown=false):array{'
    assert source.count(needle)==1
    source=source.replace(needle,'bool $canonicalHeaders=false,bool $nativeShutdown=false,bool $nativeGlobalRestore=false):array{\n        if($nativeGlobalRestore&&(!$canonicalHeaders||!$nativeShutdown||!function_exists(\'tensekai_snapshot_registration\')||!(new \\ReflectionFunction(\'tensekai_snapshot_registration\'))->isInternal()||\\tensekai_snapshot_registration()))throw new \\RuntimeException(\'Native world restoration required\');')
    needle='$previous=[$_SERVER,$_GET,$_POST,$_COOKIE,$_FILES,$_REQUEST];'
    assert source.count(needle)==1
    glob.write_text(source.replace(needle,'if(!$nativeGlobalRestore)'+needle))
    serve=Path('_globals_adapter/src/Symfony.php');s=serve.read_text()
    needle='$server,$canonical,$nativeShutdown)'
    assert s.count(needle)==1
    serve.write_text(s.replace(needle,'$server,$canonical,$nativeShutdown,true)'))

import os
app=Path(os.environ['RUNNER_TEMP'])/'framework-app'
if framework=='laravel':
    f=app/'bootstrap/app.php';s=f.read_text()
    needle="        // Dedicated correctness probes; excluded from timed routing workload."
    assert s.count(needle)==1
    s=s.replace(needle,"        Route::post('/__request_order',static fn()=>response()->json(['get'=>$_GET,'post'=>$_POST,'request'=>$_REQUEST]));\n"+needle)
    f.write_text(s)
else:
    f=app/'Kernel.php';s=f.read_text()
    needle="        $routes->add('jit','/__jit')->controller([$this,'jit'])->methods(['GET']);"
    assert s.count(needle)==1
    s=s.replace(needle,needle+"\n        $routes->add('request_order','/__request_order')->controller([$this,'requestOrder'])->methods(['POST']);")
    needle="    public function probe(Request $request):JsonResponse {"
    assert s.count(needle)==1
    f.write_text(s.replace(needle,"    public function requestOrder():JsonResponse{return new JsonResponse(['get'=>$_GET,'post'=>$_POST,'request'=>$_REQUEST]);}\n"+needle))
