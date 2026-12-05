---
project: ServiceHub
project_code: SVCHUB
document_type: PRODUCT-INDEX
document_id: PRODUCT-INDEX
title: ServiceHub Product Guides Index
version: "1.1"
status: Active
lifecycle_stage: Operations
owner: George Li
maintainer: George Li
created: 2026-10-09
updated: 2026-10-09
tags:
  - servicehub
  - products
  - index
related_documents:
  - HOME-001
  - OPS-INDEX
  - ARCHITECTURE
---

# ServiceHub Project-Specific Service Guides

Project-specific service guides cover build, configuration, and setup. Each guide covers the product's Compose service, environment variables, and product-specific operations. These guides were relocated from `shared/<product>/README.md` into the documentation set; the repository implementation remains the source of truth.

## Documents

- [9Router (niner)](niner.md) — experimental unified AI gateway (ADR-011).
- [Authentik](authentik.md) — IdP / SSO, LDAP directory, and OIDC provider.
- [Bulwark Webmail](../../archive/2026-10-mailsv-removal/docs/operations/services/bulwark.md) — JMAP webmail client (archived; OCI blocks port 25).
- [Confluence](confluence.md) — homepage / CMS (Data Center).
- [FastCRW](fastcrw.md) — optional web-search stack for Hermes Agent.
- [Forgejo](forgejo.md) — source control host and Actions runner.
- [Grafana](grafana.md) — dashboards for metrics and logs.
- [Hermes Agent](hermesagent.md) — single shared agent workspace and gateway.
- [LiteLLM Proxy](litellm.md) — unified LLM endpoint and complexity router.
- [llama.cpp Chat Inference](llamacpp.md) — local Gemma inference tier.
- [MariaDB](mariadb.md) — MySQL-compatible database.
- [oCIS](owncloud.md) — ownCloud Infinite Scale cloud drive.
- [Open WebUI](openwebui.md) — AI platform chat interface.
- [PostgreSQL](postgresql.md) — primary database.
- [Stalwart Mail Server](../../archive/2026-10-mailsv-removal/docs/operations/services/stalwart.md) — SMTP / IMAP / JMAP and web admin (archived; OCI blocks port 25).
- [Traefik](traefik.md) — edge router and TLS termination.
- [VictoriaLogs](victorialogs.md) — log aggregation.
- [VictoriaMetrics](victoriametrics.md) — time-series metrics store.
- [WordPress](wordpress.md) — default homepage and Keystone OIDC provider.

## Safe Use

- Read the relevant product guide before changing configuration.
- Validate Compose configuration before starting or rebuilding.
- Back up data before upgrades or destructive maintenance.
- Do not paste secret values into commands, issues, test evidence, or documentation.
- Escalate to the project owner when recovery, security, or data-loss decisions are required.
