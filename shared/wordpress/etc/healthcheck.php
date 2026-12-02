<?php
/**
 * Container-local WordPress readiness health check.
 *
 * Verifies:
 *  - PHP execution (this script runs under PHP-FPM's CLI binary)
 *  - MariaDB connectivity and authentication (WordPress DB env vars)
 *  - WordPress core files present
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
    @mysqli_close($link);
}

// WordPress core present (wp-includes copied by the entrypoint on first run).
if ($ok && !is_file("/var/www/html/wp-includes/version.php")) {
    $ok = false;
}

echo $ok ? "healthy\n" : "unhealthy\n";
exit($ok ? 0 : 1);