<?php
declare(strict_types=1);
if(getenv('GITHUB_ACTIONS')!=='true')throw new RuntimeException('CI only');
// Snapshot only generic PHP adapter definitions, before WordPress loads any
// site config, plugins, themes, user data, options, or external resources.
require __DIR__.'/../../engine/isekai-memory/retired-wordpress-adapter/src/Frontend.php';
$GLOBALS['tensekai_early_boot']=bin2hex(random_bytes(12));
function tensei_http_dispatch():array{throw new LogicException('Use script dispatch');}
function tensei_script_finalize():void{
    if(empty($GLOBALS['tensekai_early_admitted']))return;
    if(($GLOBALS['tensekai_shutdown_sentinel']??false)!==true)throw new RuntimeException('Shutdown callbacks did not complete');
    $db=$GLOBALS['wpdb']??null;
    if(!$db instanceof wpdb || get_class($db)!==wpdb::class || wp_using_ext_object_cache() || is_multisite() || str_starts_with(DB_HOST,'p:') || session_status()===PHP_SESSION_ACTIVE)throw new RuntimeException('Unsupported fresh WordPress resource boundary');
    try{
        if($db->query('ROLLBACK')===false)throw new RuntimeException('Database rollback failed');
        $db->flush();
    }finally{
        if(!$db->close()||$db->dbh!==null)throw new RuntimeException('Database close failed');
    }
}
