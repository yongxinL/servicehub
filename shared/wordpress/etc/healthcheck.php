<?php
/**
 * ServiceHub WordPress health check.
 *
 * Before installation:
 *   Verify Nginx port 80.
 *
 * After installation:
 *   Verify Nginx, MariaDB and WordPress schema.
 *
 * Exit 0 = healthy
 * Exit 1 = unhealthy
 */

function result(bool $healthy): never
{
    echo $healthy ? "healthy\n" : "unhealthy\n";
    exit($healthy ? 0 : 1);
}

// 1. Always verify Nginx.
$socket = @stream_socket_client(
    'tcp://127.0.0.1:80',
    $errno,
    $errstr,
    3
);

if ($socket === false) {
    result(false);
}

fclose($socket);

// 2. Allow access during initial WordPress installation.
$installedMarker =
    '/var/www/html/.servicehub-wordpress-installed';

if (!is_file($installedMarker)) {
    result(true);
}

// 3. After installation, verify MariaDB.
mysqli_report(MYSQLI_REPORT_OFF);

$dbHost = getenv('WORDPRESS_DB_HOST');
$dbUser = getenv('WORDPRESS_DB_USER');
$dbPass = getenv('WORDPRESS_DB_PASSWORD');
$dbName = getenv('WORDPRESS_DB_NAME');

if (
    !$dbHost ||
    !$dbUser ||
    $dbPass === false ||
    !$dbName
) {
    result(false);
}

$link = @mysqli_connect(
    $dbHost,
    $dbUser,
    $dbPass,
    $dbName
);

if (!$link) {
    result(false);
}

// 4. Verify a core WordPress table.
// The prefix must match the installed WordPress configuration.
$prefix = getenv('WORDPRESS_TABLE_PREFIX') ?: 'wp_';

if (!preg_match('/^[A-Za-z0-9_]+$/', $prefix)) {
    mysqli_close($link);
    result(false);
}

$table = $prefix . 'users';

$query = @mysqli_query(
    $link,
    "SELECT 1 FROM `{$table}` LIMIT 1"
);

$healthy = $query !== false;

if ($query !== false) {
    mysqli_free_result($query);
}

mysqli_close($link);

result($healthy);