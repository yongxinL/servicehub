# Code Agent — ServiceHub Development Environment

> `devopscodeagent` provides a containerised Claude Code environment accessible over SSH, routed through 9Router for AI inference.

## Overview

The `devopscodeagent` service in [`compose/devops.yml`](../../../compose/devops.yml) runs a persistent development container with SSH access, pre-configured to use the 9Router AI gateway (`aiserv9router`) for all Anthropic-compatible API calls. It is built from [`shared/codeagent/Dockerfile`](../../../shared/codeagent/Dockerfile).

This is **not** a production service — it is a development utility for running Claude Code agents that need access to the ServiceHub stack via 9Router.

## Service Details

| Detail | Value |
|---|---|
| Service name | `devopscodeagent` |
| Compose file | `compose/devops.yml` |
| Build context | `shared/codeagent/` |
| SSH port | 32399 (published on host) |
| Image | `devopscodeagent:latest` |
| Data persistence | `${APPS_DATA}/devops/codeagent` → `/home/agent` |
| SSH keys | `~/.ssh/authorized_keys` (read-only mount) |
| Health check | None (SSH daemon + authorized_keys) |
| Depends on | None (connects to 9Router via network) |

## Configuration in `.env`

| Variable | Description |
|---|---|
| `ANTHROPIC_BASE_URL` | 9Router API endpoint (`https://${ROUTE9_DOMAIN}/v1`) |
| `ANTHROPIC_API_KEY` | 9Router client API key (Bearer token) |
| `ROUTE9_DOMAIN` | 9Router hostname (`cerberus.${DOMAIN_NAME}`) |
| `API_TIMEOUT_MS` | Request timeout (default `600000`) |
| `ANTHROPIC_MODEL` | Default model alias (`athena` = Sonnet-equivalent) |
| `CLAUDE_CODE_SUBAGENT_MODEL` | Subagent model alias (`athena`) |
| `ANTHROPIC_DEFAULT_SONNET_MODEL` | Sonnet alias (`athena`) |
| `ANTHROPIC_DEFAULT_OPUS_MODEL` | Opus alias (`hyperion`) |
| `ANTHROPIC_DEFAULT_HAIKU_MODEL` | Haiku alias (`hermes`) |
| `ANTHROPIC_SMALL_FAST_MODEL` | Fast model alias (`hermes`) |
| `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` | Disable telemetry (`1`) |

## Access

Connect via SSH:
```bash
ssh -p 32399 agent@<host>
```

The container mounts your host `~/.ssh/authorized_keys` read-only, so the same keys that grant access to the host also grant access to the agent container. The persistent home directory at `${APPS_DATA}/devops/codeagent` preserves `~/.claude`, `~/.claude.json`, git config, and shell history across recreates.

## 9Router Integration

All Anthropic API calls from inside the container route through 9Router at `https://${ROUTE9_DOMAIN}/v1`. The three model aliases map to 9Router combos:

| Alias | 9Router Combo | Purpose |
|---|---|---|
| `hermes` | Haiku-equivalent | Fast/background tasks |
| `athena` | Sonnet-equivalent | Default daily coding |
| `hyperion` | Opus-equivalent | Complex reasoning, planning |

Configure the 9Router dashboard first (see [9Router guide](niner.md)) and generate a client API key for `claude-code`.

## Operations

```bash
# Start / restart
docker compose up -d devopscodeagent

# Rebuild after Dockerfile change
docker compose up -d --build devopscodeagent

# Follow logs
docker compose logs -f devopscodeagent

# SSH into the agent
ssh -p 32399 agent@<host>
```

## Security Notes

- SSH access uses host `authorized_keys` — only users with host SSH access can reach the agent.
- The 9Router API key is a Bearer token; store it securely in `.env` (never in Git).
- The container runs as a non-root user (`agent`).
- No Docker socket is mounted — the agent cannot manage other containers.
- Telemetry is disabled via `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`.

## Files

| Path | Purpose |
|---|---|
| [`shared/codeagent/Dockerfile`](../../../shared/codeagent/Dockerfile) | Image build |
| [`compose/devops.yml`](../../../compose/devops.yml) | Service definition |

## See Also

- [9Router (niner)](niner.md) — AI gateway configuration
- [Forgejo](forgejo.md) — source control and Actions runner
- [Root README — DevOps](../../../README.md#devops-source-control--ci-compose-devopsyml)