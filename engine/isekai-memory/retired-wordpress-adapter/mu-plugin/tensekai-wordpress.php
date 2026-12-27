<?php
/**
 * Plugin Name: Tensekai WordPress Integration (experimental)
 * Description: Deployment lifecycle notifications only. Does not enable ISEKAI or edit WordPress core.
 * Version: 0.1.0-alpha
 */
defined('ABSPATH') || exit;

// Optional mu-plugin. A deployment coordinator may subscribe to this hook.
// Notification after an update is not an admission fence; the coordinator
// MUST disable/drain ISEKAI before a mutation and verify a new generation.
function tensekai_wp_generation_changed(): void {
    do_action('tensekai_wordpress_generation_invalidated');
}
foreach (['upgrader_process_complete','activated_plugin','deactivated_plugin','switch_theme','deleted_plugin','deleted_theme','update_option_active_plugins','update_option_template','update_option_stylesheet'] as $event) {
    add_action($event,'tensekai_wp_generation_changed',10,0);
}
