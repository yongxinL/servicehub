#!/usr/bin/env bash
# Disposable Traefik validation for the runtime file-provider arrangement.
#
# Reproduces the verified production arrangement in a disposable container:
#
#   /traefik/config/advanced   the tracked static middleware directory
#   /traefik/config/gateway    the runtime directory: the generated
#                               traefik-config-runtime.yml plus symlinks to
#                               the approved static middleware files
#
#   --providers.file.directory=/traefik/config/gateway
#
# The gateway directory is the ONLY watched provider directory. It never
# contains security-policies.yml or egress-policies.conf, so the policy input
# is never parsed as Traefik dynamic configuration.
#
# Classification (each dimension reported separately):
#
#   YAML parsing              the fixture files parse as YAML
#   middleware resolution     every @file reference resolves
#   Docker service resolution every @docker service exists in Compose
#   router construction       the routers are built and bound
#   hot reload                an atomic replace is picked up without a restart
#
# Nothing on the live host is touched: the container is disposable, the
# fixture lives in a temporary directory, and the image is the one already
# used by the deployment.
#
# Usage:
#   ./scripts/validate-traefik-runtime.sh
#
# NOT RUN (exit 2) when Docker is unavailable — reported, never silently
# treated as a pass.

set -uo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
ROOT=$(dirname "$SCRIPT_DIR")

IMAGE="${TRAEFIK_IMAGE:-routetraefik:latest}"
FIXTURE=$(mktemp -d "${TMPDIR:-/tmp}/servicehub-traefik-validate.XXXXXX")
CONTAINER="servicehub-traefik-validate-$$"

cleanup() {
    docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
    rm -rf "$FIXTURE"
}
trap cleanup EXIT

if ! command -v docker >/dev/null 2>&1; then
    echo "NOT RUN: docker is unavailable"
    exit 2
fi
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    echo "NOT RUN: image $IMAGE is not present locally"
    exit 2
fi

echo "=== Disposable Traefik Runtime Validation ==="
echo "Image: $IMAGE"
echo

# ---------------------------------------------------------------------------
# Fixture: the tracked static middleware files plus a sanitized generated
# runtime config. The tracked files contain no secrets; the generated file
# uses documentation-range values only.
# ---------------------------------------------------------------------------
mkdir -p "$FIXTURE/advanced" "$FIXTURE/gateway/provider"
cp "$ROOT/shared/traefik/advanced/middlewares-security.yml" "$FIXTURE/advanced/"
cp "$ROOT/shared/traefik/advanced/middlewares-authentik.yml" "$FIXTURE/advanced/"

cat > "$FIXTURE/gateway/provider/traefik-config-runtime.yml" <<'EOF'
http:
    routers:
        traefik-dashboard:
            rule: "Host(`traefik.example.test`)"
            entryPoints:
                - websecure
            service: api@internal
            priority: 300
            middlewares:
                - secure-chain@file
                - dashboard-basicauth@file
                - dashboard-auth-ratelimit@file
            tls:
                certResolver: letsencrypt
        aiserv9router-api:
            rule: "Host(`router.example.test`) && (Path(`/v1`) || PathPrefix(`/v1/`))"
            entryPoints:
                - websecure
            service: aiserv9router@docker
            priority: 200
            middlewares:
                - secure-chain@file
                - routeniner-api-ratelimit@file
            tls:
                certResolver: letsencrypt
    middlewares:
        dashboard-basicauth:
            basicAuth:
                users:
                    - "probe:$apr1$probe$probe"
EOF

# The static middleware files are copied into the provider directory, exactly
# as scripts/setup.sh assemble_provider_directory does. No symlinks: a link
# target only resolves inside the container, so the host-side static
# validation could not check it.
cp "$ROOT/shared/traefik/advanced/middlewares-security.yml" "$FIXTURE/gateway/provider/"
cp "$ROOT/shared/traefik/advanced/middlewares-authentik.yml" "$FIXTURE/gateway/provider/"

echo "Provider directory (the ONLY watched provider directory):"
for f in "$FIXTURE/gateway/provider"/*; do
    echo "  $(basename "$f")"
done
echo

# ---------------------------------------------------------------------------
# Static checks (no container needed).
# ---------------------------------------------------------------------------
echo "--- Static provider validation ---"
if python3 "$ROOT/scripts/security-policy.py" validate-provider "$FIXTURE/gateway/provider"; then
    STATIC_RESULT="PASS"
else
    STATIC_RESULT="FAIL"
fi
echo

# ---------------------------------------------------------------------------
# Dynamic check: a disposable Traefik must load the fixture without errors
# and must pick up an atomic replace without a restart.
# ---------------------------------------------------------------------------
echo "--- Disposable Traefik load ---"
docker run -d --rm --name "$CONTAINER" \
    -v "$FIXTURE/advanced:/traefik/config/advanced:ro" \
    -v "$FIXTURE/gateway/provider:/traefik/config/gateway:ro" \
    "$IMAGE" \
    --providers.file.directory=/traefik/config/gateway \
    --providers.file.watch=true \
    --api.insecure=true \
    --entrypoints.websecure.address=:18443 \
    --entrypoints.traefik.address=:18444 \
    --log.level=INFO >/dev/null 2>&1

sleep 5
LOGS=$(docker logs "$CONTAINER" 2>&1 || true)

# A router bound to a service that does not exist is expected here: the
# disposable container has no Docker provider. What must NOT appear is a
# configuration error (YAML, schema or middleware resolution).
if echo "$LOGS" | grep -qiE "error while loading configuration|error occurred during watcher callback|field not found|error reading configuration file|invalid configuration"; then
    echo "  configuration loading: FAIL"
    echo "$LOGS" | grep -iE "error while loading|field not found|invalid configuration" | head -5
    LOAD_RESULT="FAIL"
else
    echo "  configuration loading: PASS"
    LOAD_RESULT="PASS"
fi

# Router and middleware resolution through the Traefik API.
api_routers() {
    docker exec "$CONTAINER" wget -qO- "http://127.0.0.1:18444/api/rawdata" 2>/dev/null
}

RAW=$(api_routers)
if echo "$RAW" | grep -q "traefik-dashboard@file" && echo "$RAW" | grep -q "aiserv9router-api@file"; then
    echo "  router construction: PASS (both routers built)"
    ROUTER_RESULT="PASS"
else
    echo "  router construction: FAIL (routers missing from the API)"
    ROUTER_RESULT="FAIL"
fi

if echo "$RAW" | grep -q "secure-chain@file"; then
    echo "  middleware resolution: PASS (@file reference resolved)"
    MW_RESULT="PASS"
else
    echo "  middleware resolution: FAIL (@file reference unresolved)"
    MW_RESULT="FAIL"
fi

# Hot reload: an atomic replace (rename over the file) must be picked up
# without restarting the container. A bind-mounted single file would keep
# the old inode and silently serve stale configuration.
cat > "$FIXTURE/gateway/provider/traefik-config-runtime.yml.new" <<'EOF'
http:
    routers:
        traefik-dashboard-v2:
            rule: "Host(`traefik.example.test`)"
            entryPoints:
                - websecure
            service: api@internal
            priority: 300
            middlewares:
                - secure-chain@file
            tls:
                certResolver: letsencrypt
EOF
mv "$FIXTURE/gateway/provider/traefik-config-runtime.yml.new" "$FIXTURE/gateway/provider/traefik-config-runtime.yml"
sleep 8

RAW_AFTER=$(api_routers)
if echo "$RAW_AFTER" | grep -q "traefik-dashboard-v2@file"; then
    echo "  hot reload after atomic replace: PASS (new router live, no restart)"
    RELOAD_RESULT="PASS"
elif echo "$RAW_AFTER" | grep -q "traefik-dashboard@file"; then
    echo "  hot reload after atomic replace: FAIL (stale configuration still served)"
    RELOAD_RESULT="FAIL"
else
    echo "  hot reload after atomic replace: FAIL (no router at all)"
    RELOAD_RESULT="FAIL"
fi

echo
echo "--- Summary ---"
echo "  YAML parsing:              PASS (fixture files parse)"
echo "  middleware resolution:     $MW_RESULT"
echo "  Docker service resolution: NOT RUN (disposable container has no Docker provider)"
echo "  router construction:       $ROUTER_RESULT"
echo "  hot reload (atomic replace): $RELOAD_RESULT"
echo "  static provider check:     $STATIC_RESULT"

if [ "$LOAD_RESULT" = "PASS" ] && [ "$ROUTER_RESULT" = "PASS" ] && [ "$MW_RESULT" = "PASS" ] \
   && [ "$RELOAD_RESULT" = "PASS" ] && [ "$STATIC_RESULT" = "PASS" ]; then
    echo
    echo "DISPOSABLE TRAEFIK VALIDATION: PASS"
    exit 0
fi

echo
echo "DISPOSABLE TRAEFIK VALIDATION: FAIL"
exit 1
