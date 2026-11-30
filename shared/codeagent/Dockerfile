# Use the official Node 24 image based on Debian Trixie Slim
FROM node:24-trixie-slim

# Per-user npm prefix: `npm install -g` writes to ~/.local (inside the
# persisted home mount), so the agent user installs without sudo. Same
# directory as uv tool shims, so one PATH entry covers both.
ENV NPM_CONFIG_PREFIX=/home/agent/.local
ENV PATH=$NPM_CONFIG_PREFIX/bin:$PATH

# Install system utilities, build essentials, core developer tools, and sudo
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    wget \
    git \
    tmux \
    jq \
    zip \
    unzip \
    nano \
    htop \
    less \
    build-essential \
    ca-certificates \
    openssh-client \
    openssh-server \
    procps \
    sudo \
    python3 \
    python3-pip \
    python3-venv \
    && rm -rf /var/lib/apt/lists/*

# uv (replaces pipx): manages Python versions and tool installs.
# Official installer puts uv/uvx in /usr/local/bin (on PATH for every shell).
RUN curl -LsSf https://astral.sh/uv/install.sh | \
    env UV_INSTALL_DIR=/usr/local/bin UV_UNMANAGED_INSTALL=/usr/local/bin sh \
    && uv --version

# Set AFTER the apt layer: editing an ENV above it invalidates the cached
# apt layer and forces a full rebuild (which OOMs at OrbStack's 2GB limit).
# npm -g (NPM_CONFIG_PREFIX) and uv tools both land in ~/.local — inside the
# persisted home mount, so they survive container recreation.
# Absolute PATH (not $PATH-appended) to avoid duplicating entries.
ENV PATH=/home/agent/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

# Create the global directory and set up a clean sandbox system user
RUN mkdir -p /var/run/sshd \
    && mkdir -p /etc/ssh/sshd_config.d \
    && echo "PasswordAuthentication no" > /etc/ssh/sshd_config.d/security.conf \
    && echo "PubkeyAuthentication yes" >> /etc/ssh/sshd_config.d/security.conf \
    && echo "PermitRootLogin no" >> /etc/ssh/sshd_config.d/security.conf \
    && echo "ChallengeResponseAuthentication no" >> /etc/ssh/sshd_config \
    && echo "Subsystem sftp /usr/lib/openssh/sftp-server" >> /etc/ssh/sshd_config \
    # 1. Create the user account FIRST so it exists on the system
    && useradd -m -s /bin/bash agent \
    && echo "agent ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers \
    # 2. Initialize the directories
    && mkdir -p /home/agent/.ssh /home/agent/.local/bin \
    # 3. Securely set ownership now that the user definitely exists
    && chmod 700 /home/agent/.ssh \
    && chown -R agent:agent /home/agent/.ssh /home/agent/.local \
    # 4. Keep the default profile in the image: the entrypoint restores it into
    # the mounted home (which starts empty on first run).
    && mkdir -p /home/skel \
    && cp -a /home/agent/. /home/skel \
    # Login-shell PATH for SSH sessions: sshd resets PATH from /etc/profile, so
    # ~/.local/bin (npm -g prefix + uv shims) needs re-adding there.
    && echo 'export PATH="$PATH:$HOME/.local/bin"' > /etc/profile.d/agentpath.sh \
    && chmod 644 /etc/profile.d/agentpath.sh \
    # Bake the host key at build time so it survives restarts (a per-start key
    # makes clients fail with "REMOTE HOST IDENTIFICATION HAS CHANGED")
    && ssh-keygen -A

# Claude Code installed to the image's default prefix (/usr/local/bin), which is
# on sshd's login PATH, so `claude` works in SSH sessions without profile
# changes. --prefix overrides NPM_CONFIG_PREFIX, which points at the
# volume-mounted npm-global dir (that mount would hide the binary).
RUN npm install -g --prefix /usr/local --allow-scripts=@anthropic-ai/claude-code @anthropic-ai/claude-code@latest

# spec-kit (GitHub's spec-driven development toolkit), installed as a uv tool.
# Tool venvs live under /usr/local/share/uv so every user can execute them;
# the shims land in /usr/local/bin, which is on PATH for everyone.
RUN env UV_TOOL_DIR=/usr/local/share/uv/tools \
        UV_TOOL_BIN_DIR=/usr/local/bin \
        UV_PYTHON_INSTALL_DIR=/usr/local/share/uv/python \
    uv tool install --from git+https://github.com/github/spec-kit.git@v1.3.1 specify-cli \
    && specify version

# Git identity + plaintext credential store, applied system-wide so it holds
# for root and the agent user alike.
RUN git config --system user.name "yongxin.Li" \
    && git config --system user.email "yongxin.li@lifamy.com" \
    && git config --system credential.helper store

# /home/agent is a bind mount (compose): ~/.claude, ~/.claude.json, shell
# history and git config all survive container recreation. Keys come from
# /run/authorized_keys (copied from the ro host mount at start, see CMD) so a
# fresh/recreated home still authenticates.
RUN echo "AuthorizedKeysFile /run/authorized_keys" >> /etc/ssh/sshd_config.d/security.conf

USER root
EXPOSE 32399

# Run sshd as root: it must setuid to the authenticated user.
# Host keys are baked into the image at build time (ssh-keygen -A above).
# entrypoint.sh seeds the mounted home from /home/skel (default profile),
# copies authorized_keys to /run, and publishes the compose env to
# /etc/environment so SSH sessions inherit it via pam_env.
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 755 /usr/local/bin/entrypoint.sh
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["/usr/sbin/sshd", "-D", "-p", "32399", "-e"]
