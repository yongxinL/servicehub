# https://pocket-id.org/docs/setup/installation
# https://github.com/pocket-id/pocket-id

ARG IMAGE_TAG=v3.1.0

FROM pocketid/pocket-id:${IMAGE_TAG}
LABEL org.opencontainers.image.authors="yongxinL@outlook.com"

# Pocket ID v3 runs as UID 65532 (non-root). No additional setup needed.
# The container provides /app/pocket-id binary with built-in healthcheck.