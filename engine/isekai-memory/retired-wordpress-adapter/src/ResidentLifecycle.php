<?php
declare(strict_types=1);
namespace Tensekai\WordPress;

/**
 * Experimental resident lifecycle boundary. No framework code in the server.
 * The caller loads wp-load.php at global scope in a neutral CI bootstrap.
 * This is NOT an admission decision for arbitrary WordPress installations.
 */
final class ResidentLifecycle
{
    private static bool $active = false;

    private static function database(): \wpdb
    {
        if (!defined('TENSEKAI_WORDPRESS_EXPERIMENT') || !TENSEKAI_WORDPRESS_EXPERIMENT
            || !defined('ABSPATH') || !isset($GLOBALS['wpdb'])
            || get_class($GLOBALS['wpdb']) !== \wpdb::class
            || is_multisite() || wp_using_ext_object_cache()
            || str_starts_with(DB_HOST, 'p:')
            || file_exists(WP_CONTENT_DIR.'/db.php')
            || session_status() === PHP_SESSION_ACTIVE) {
            throw new \RuntimeException('Unsupported resident WordPress lifecycle; use Classic');
        }
        return $GLOBALS['wpdb'];
    }

    /** Seal only after all external DB handles have been closed. */
    public static function seal(): void
    {
        $db=self::database();
        if(self::$active)throw new \LogicException('Cannot seal active request');
        wp_set_current_user(0);
        if(!wp_cache_flush())throw new \RuntimeException('Object cache flush failed');
        $db->flush();
        if(!$db->close() || $db->dbh !== null)throw new \RuntimeException('Live database at seal');
    }

    /** The native engine owns rollback; this class owns WordPress resources. */
    public static function begin(): void
    {
        $db=self::database();
        if(self::$active || $db->dbh !== null)throw new \LogicException('Dirty resident boundary');
        if(!$db->db_connect(false))throw new \RuntimeException('Database connect failed');
        self::$active=true;
        if(!wp_cache_flush())throw new \RuntimeException('Object cache flush failed');
    }

    /** No request replay. A thrown exception must retire the affected world. */
    public static function end(): void
    {
        if(!self::$active)throw new \LogicException('No active resident request');
        $db=$GLOBALS['wpdb'];
        try {
            if($db->query('ROLLBACK')===false)throw new \RuntimeException('Database rollback failed');
            $db->flush();
        } finally {
            if(!$db->close() || $db->dbh !== null)throw new \RuntimeException('Database close failed');
            self::$active=false;
        }
        if(session_status()===PHP_SESSION_ACTIVE)throw new \RuntimeException('Unsupported PHP session');
    }
}
