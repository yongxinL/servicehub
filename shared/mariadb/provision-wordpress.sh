#!/bin/bash
# One-shot WordPress MariaDB provisioner (ADR-012 Phase 3 corrections).
#
# Creates/updates, idempotently:
#   - the WordPress database   (${WORKSPACE_DBNAME})
#   - the WordPress user       (${WORDPRESS_DB_USER})
#   - the user's password      (${WORDPRESS_DB_PASSWORD})
#   - database-scoped grants   (${WORKSPACE_DBNAME}.*)
#
# Runs in the short-lived webappwpressdbinit Compose service; never in the
# long-running stack. Credentials arrive as runtime environment only and are
# passed to the client through a temporary defaults file (mode 0600) removed
# by a trap. No credential is printed, logged, or embedded in image layers.
#
# Exit codes: 0 = provisioned/verified; 1 = validation or SQL failure.

set -euo pipefail

fail() { echo "provision-wordpress: Error: $*" >&2; exit 1; }

# --- 1. Validate required variables -------------------------------------------
: "${DB_ADMIN_USER:?' must be set'}"
: "${DB_ADMIN_PASSWORD:?' must be set'}"
: "${MARIADB_HOST:?' must be set'}"
: "${MARIADB_PORT:=3306}"
: "${WORKSPACE_DBNAME:?' must be set'}"
: "${WORDPRESS_DB_USER:?' must be set'}"
: "${WORDPRESS_DB_PASSWORD:?' must be set'}"

# --- 2. Validate identifiers against a narrow safe pattern --------------------
# MariaDB unquoted identifiers: letters, digits, '_', '$' (we disallow '$');
# must not be empty and must not start with a digit.
validate_identifier() {
    local name=$1 label=$2
    [ -n "$name" ] || fail "$label is empty"
    [ "${#name}" -le 64 ] || fail "$label exceeds 64 characters"
    case "$name" in
        *[!A-Za-z0-9_]*) fail "$label contains unsupported characters (allowed: A-Z a-z 0-9 _)" ;;
    esac
    case "$name" in
        [0-9]*) fail "$label must not start with a digit" ;;
    esac
}
validate_identifier "$WORKSPACE_DBNAME" "WORKSPACE_DBNAME"
validate_identifier "$WORDPRESS_DB_USER" "WORDPRESS_DB_USER"

# Escaping helpers (defined before first use).
# Option-file (my.cnf) values: inside double quotes, escape backslash and
# double quotes.
esc_cnf() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
# MariaDB default sql_mode: backslash IS an escape char inside string
# literals — escape backslash first, then double single quotes.
esc_sql() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e "s/'/''/g"; }

# --- 3. Wait for MariaDB readiness (bounded) ----------------------------------
# Administrative client: temporary defaults file keeps the password out of
# argv, process lists, and logs. Removed by trap on success and failure.
ADMIN_DEFAULTS=$(mktemp)
trap 'rm -f "$ADMIN_DEFAULTS"' EXIT
chmod 600 "$ADMIN_DEFAULTS"
printf '[client]\nhost=%s\nport=%s\nuser=%s\npassword="%s"\n' \
    "$MARIADB_HOST" "$MARIADB_PORT" "$DB_ADMIN_USER" "$(esc_cnf "$DB_ADMIN_PASSWORD")" \
    > "$ADMIN_DEFAULTS"

READY=0
for _ in $(seq 1 30); do
    if mariadb --defaults-extra-file="$ADMIN_DEFAULTS" -e 'SELECT 1' >/dev/null 2>&1; then
        READY=1
        break
    fi
    sleep 2
done
[ "$READY" = 1 ] || fail "MariaDB at ${MARIADB_HOST}:${MARIADB_PORT} not ready within timeout"

# SQL values: identifiers are pre-validated against [A-Za-z0-9_], so they are
# safe unquoted/quoted as-is. Passwords may contain any character; esc_sql and
# esc_cnf are defined above.
DB_NAME="$WORKSPACE_DBNAME"
DB_USER="$WORDPRESS_DB_USER"
DB_PASS_SQL=$(esc_sql "$WORDPRESS_DB_PASSWORD")

# --- 4. Create database (utf8mb4 / utf8mb4_uca1400_ai_ci per MariaDB 11.8) ----
# MariaDB 11.x defaults new databases to utf8mb3; WordPress and Keystone OIDC
# require utf8mb4. uca1400_ai_ci is the 11.x default collation for utf8mb4.
mariadb --defaults-extra-file="$ADMIN_DEFAULTS" \
    -e "CREATE DATABASE IF NOT EXISTS \`${DB_NAME}\` CHARACTER SET utf8mb4 COLLATE utf8mb4_uca1400_ai_ci;"

# --- 5. Create/update user idempotently ---------------------------------------
# CREATE IF NOT EXISTS + SET PASSWORD covers both the fresh and rotation paths.
mariadb --defaults-extra-file="$ADMIN_DEFAULTS" \
    -e "CREATE USER IF NOT EXISTS '${DB_USER}'@'%';
        SET PASSWORD FOR '${DB_USER}'@'%' = PASSWORD('${DB_PASS_SQL}');"

# --- 6. Grant only database-scoped privileges ---------------------------------
# Minimum set for WordPress + Keystone OIDC + BuddyBoss + plugin update/schema
# workflows: SELECT/INSERT/UPDATE/DELETE (data), CREATE/DROP/ALTER/INDEX
# (schema), CREATE TEMPORARY TABLES/LOCK TABLES (WordPress core operations).
# Never granted: ALL ON *.*, CREATE USER, GRANT OPTION, SUPER, FILE, PROCESS,
# RELOAD, SHUTDOWN (and no other global privileges).
WP_GRANTS="SELECT,INSERT,UPDATE,DELETE,CREATE,DROP,ALTER,INDEX,CREATE TEMPORARY TABLES,LOCK TABLES"
mariadb --defaults-extra-file="$ADMIN_DEFAULTS" \
    -e "GRANT ${WP_GRANTS} ON \`${DB_NAME}\`.* TO '${DB_USER}'@'%';
        FLUSH PRIVILEGES;"

# --- 7. Verify effective grants and access ------------------------------------
GRANTS=$(mariadb --defaults-extra-file="$ADMIN_DEFAULTS" -N -B \
    -e "SHOW GRANTS FOR '${DB_USER}'@'%';")
echo "$GRANTS" | grep -q "ON \`${DB_NAME}\`.\*" \
    || fail "expected database-scoped grant on ${DB_NAME} missing"
# Prohibited global grants would appear as ON *.* with more than USAGE.
if echo "$GRANTS" | grep "ON \*.\*" | grep -Evq "USAGE ON \*.\*"; then
    fail "unexpected global grant detected for ${DB_USER}"
fi

# Test login + database access with the dedicated account (own defaults file).
WP_DEFAULTS=$(mktemp)
chmod 600 "$WP_DEFAULTS"
printf '[client]\nhost=%s\nport=%s\nuser=%s\npassword="%s"\n' \
    "$MARIADB_HOST" "$MARIADB_PORT" "$DB_USER" "$(esc_cnf "$WORDPRESS_DB_PASSWORD")" \
    > "$WP_DEFAULTS"
trap 'rm -f "$ADMIN_DEFAULTS" "$WP_DEFAULTS"' EXIT
mariadb --defaults-extra-file="$WP_DEFAULTS" -e "USE \`${DB_NAME}\`; SELECT 1;" >/dev/null \
    || fail "dedicated account cannot access ${DB_NAME}"

echo "provision-wordpress: database '${DB_NAME}' and user '${DB_USER}' provisioned and verified"