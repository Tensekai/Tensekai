#!/usr/bin/env python3
from pathlib import Path
import sys
framework=sys.argv[1];app=Path(sys.argv[2]);assert framework in ('laravel','symfony')
if framework=='laravel':
    from pathlib import Path
    import sys
    p=app/'bootstrap/app.php';s=p.read_text()
    anchor="        // Dedicated correctness probes; excluded from timed routing workload."
    assert s.count(anchor)==1
    route=r"""
            Route::get('/__native_path_cache',static function(){
                $path=dirname(__DIR__).'/storage/tensekai-path-canary.txt';
                $before=realpath_cache_get();
                $clean=!array_key_exists($path,$before);
                $loaded=realpath($path)!==false && array_key_exists($path,realpath_cache_get());
                return response()->json(['clean'=>$clean,'loaded'=>$loaded]);
            });
            Route::get('/__native_globals',static function(){
                $key='__tensekai_global_leak';
                $result=[
                    'clean'=>!isset($_SERVER[$key],$_GET[$key])&&!isset($_SERVER[$key])&&!isset($_GET[$key])&&!isset($_POST[$key])&&!isset($_COOKIE[$key])&&!isset($_FILES[$key])&&!isset($_REQUEST[$key]),
                    'query'=>$_GET['fresh']??null,'cookie'=>$_COOKIE['fresh']??null,
                    'actual'=>$_SERVER['HTTP_X_GLOBAL_PROBE']??null,'method'=>$_SERVER['REQUEST_METHOD']??null,'uri'=>$_SERVER['REQUEST_URI']??null
                ];
                $_SERVER[$key]=$_GET[$key]=$_POST[$key]=$_COOKIE[$key]=$_FILES[$key]=$_REQUEST[$key]='private';
                return response()->json($result);
            });
    """
    p.write_text(s.replace(anchor,route+anchor))
else:
    from pathlib import Path
    import sys
    p=app/'Kernel.php';s=p.read_text()
    marker="        $routes->add('jit','/__jit')->controller([$this,'jit'])->methods(['GET']);"
    assert s.count(marker)==1
    s=s.replace(marker,marker+"""
            $routes->add('native_globals','/__native_globals')->controller([$this,'nativeGlobals'])->methods(['GET']);
            $routes->add('native_path_cache','/__native_path_cache')->controller([$this,'nativePathCache'])->methods(['GET']);""")
    marker="    public function probe(Request $request):JsonResponse {"
    assert s.count(marker)==1
    methods=r"""
        public function nativeGlobals():JsonResponse{
            $key='__tensekai_global_leak';
            $result=[
                'clean'=>!isset($_SERVER[$key])&&!isset($_GET[$key])&&!isset($_POST[$key])&&!isset($_COOKIE[$key])&&!isset($_FILES[$key])&&!isset($_REQUEST[$key]),
                'query'=>$_GET['fresh']??null,'cookie'=>$_COOKIE['fresh']??null,
                'actual'=>$_SERVER['HTTP_X_GLOBAL_PROBE']??null,'method'=>$_SERVER['REQUEST_METHOD']??null,'uri'=>$_SERVER['REQUEST_URI']??null
            ];
            $_SERVER[$key]=$_GET[$key]=$_POST[$key]=$_COOKIE[$key]=$_FILES[$key]=$_REQUEST[$key]='private';
            return new JsonResponse($result);
        }
        public function nativePathCache():JsonResponse{
            $path=__DIR__.'/storage/tensekai-path-canary.txt';
            $before=realpath_cache_get();$clean=!array_key_exists($path,$before);
            $loaded=realpath($path)!==false && array_key_exists($path,realpath_cache_get());
            return new JsonResponse(['clean'=>$clean,'loaded'=>$loaded]);
        }
    """
    p.write_text(s.replace(marker,methods+marker))
(app/'storage').mkdir(exist_ok=True)
(app/'storage/tensekai-path-canary.txt').write_text('neutral\n')
