<?php
declare(strict_types=1);
require __DIR__.'/../src/Generation.php';
use Tensekai\WordPress\Generation;
function check(bool $ok,string $message):void{if(!$ok)throw new RuntimeException($message);}
$root=sys_get_temp_dir().'/tensekai-wp-generation-'.bin2hex(random_bytes(8));
mkdir($root,0700);
try{
    foreach(['wp-admin','wp-includes','wp-content/plugins/sample','wp-content/themes/sample','wp-content/mu-plugins','wp-content/uploads'] as $d)mkdir($root.'/'.$d,0700,true);
    foreach(['wp-load.php','wp-config.php','wp-admin/index.php','wp-includes/version.php','wp-content/plugins/sample/plugin.php','wp-content/themes/sample/functions.php','wp-content/mu-plugins/test.php'] as $p)file_put_contents($root.'/'.$p,'<?php // fixture');
    $original=Generation::fingerprint($root);
    check(Generation::verify($root,$original),'identical generation rejected');
    foreach(['wp-includes/version.php','wp-content/plugins/sample/plugin.php','wp-content/themes/sample/functions.php','wp-content/mu-plugins/test.php','wp-config.php'] as $p){
        $old=file_get_contents($root.'/'.$p);
        file_put_contents($root.'/'.$p,$old."\n// update");
        check(!Generation::verify($root,$original),'missed update '.$p);
        file_put_contents($root.'/'.$p,$old);
        check(Generation::verify($root,$original),'restored source mismatch');
    }
    file_put_contents($root.'/wp-content/uploads/image.txt','upload');
    check(Generation::verify($root,$original),'data upload invalidated code generation');
    file_put_contents($root.'/wp-content/db.php','<?php // drop-in');
    check(!Generation::verify($root,$original),'drop-in not tracked');
    unlink($root.'/wp-content/db.php');
    symlink('/etc/passwd',$root.'/wp-content/plugins/sample/symlink.php');
    $rejected=false;
    try{Generation::fingerprint($root);}catch(RuntimeException){$rejected=true;}
    check($rejected,'symlink not rejected');
    unlink($root.'/wp-content/plugins/sample/symlink.php');
    // MU plugin notifies only; no core files, installation state or server mode changed.
    define('ABSPATH',$root.'/');
    $GLOBALS['actions']=[];$GLOBALS['invalidations']=0;
    function add_action($hook,$fn,$priority=10,$args=1){$GLOBALS['actions'][$hook][]=$fn;}
    function do_action($hook){if($hook==='tensekai_wordpress_generation_invalidated')$GLOBALS['invalidations']++;foreach($GLOBALS['actions'][$hook]??[] as $fn)$fn();}
    require __DIR__.'/../mu-plugin/tensekai-wordpress.php';
    foreach(['upgrader_process_complete','activated_plugin','deactivated_plugin','switch_theme','deleted_plugin','deleted_theme','update_option_active_plugins','update_option_template','update_option_stylesheet'] as $hook)do_action($hook);
    check($GLOBALS['invalidations']===9,'missing lifecycle notification');
    check(Generation::verify($root,$original),'plugin mutated staged release');
    echo "TENSEKAI_WP_GENERATION_OK\n";
}finally{
    $it=new RecursiveIteratorIterator(new RecursiveDirectoryIterator($root,FilesystemIterator::SKIP_DOTS),RecursiveIteratorIterator::CHILD_FIRST);
    foreach($it as $f){if($f->isLink()||$f->isFile())unlink($f->getPathname());else rmdir($f->getPathname());}
    rmdir($root);
}
