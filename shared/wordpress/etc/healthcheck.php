<?php
/**
 * Container-local WordPress readiness health check.
 *
 * Verifies:
 *  - PHP execution (this script runs under the image PHP binary)
 *  - MariaDB connectivity and authentication (dedicated WordPress env vars)
 *  - correct WordPress database (a stable core table exists and is readable)
 *
 * The table query uses the configured table prefix and the wp_users table,
 * which exists in every completed WordPress installation. During first boot
 * (before the installer has created the schema) the check reports unhealthy
 * until installation completes; the start_period covers that window.
 *
 * Output: single line "healthy\n" or "unhealthy\n"
 * Exit:   0 on healthy, 1 on unhealthy.
 * No credentials, configuration, or stack traces are exposed.
 */

// mysqli throws exceptions on connect failure (PHP 8.1+); report off returns
// false from mysqli_connect instead so the check stays silent on failure.
mysqli_report(MYSQLI_REPORT_OFF);

$db_host = getenv("WORDPRESS_DB_HOST") ?: "mysql";
$db_user = getenv("WORDPRESS_DB_USER") ?: "root";
$db_pass = getenv("WORDPRESS_DB_PASSWORD") ?: "";
$db_name = getenv("WORDPRESS_DB_NAME") ?: "wordpress";

$ok = false;
$link = @mysqli_connect($db_host, $db_user, $db_pass, $db_name);
if ($link) {
    // Ping proves the connection is alive and authenticated.
    $ok = @mysqli_ping($link);

    // Prove the WordPress schema is usable: read a stable core table through
    // the configured prefix. table_prefix is defined in wp-config.php, which
    // is present in the volume; fall back to the default prefix.
    if ($ok) {
        $prefix = "wp_";
        $wpConfig = "/var/www/html/wp-config.php";
        if (is_readable($wpConfig)) {
            $config = (string) file_get_contents($wpConfig);
            if (preg_match('/\$table_prefix\s*=\s*[\'"]([^\'"]+)[\'"]/', $config, $m)) {
                $prefix = $m[1];
            }
        }
        $table = $prefix . "users";
        $result = @mysqli_query($link, "SELECT 1 FROM `{$table}` LIMIT 1");
        if ($result === false) {
            $ok = false;
        } else {
            @mysqli_free_result($result);
        }
    }
    @mysqli_close($link);
}

echo $ok ? "healthy\n" : "unhealthy\n";
exit($ok ? 0 : 1);