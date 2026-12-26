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
