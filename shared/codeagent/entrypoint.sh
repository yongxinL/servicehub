#!/bin/sh
# Container start: prepare the persisted home, keys and session env, then run sshd.
set -e

# Seed the mounted home with the image's default profile on first start.
# /home/skel is the pristine copy of the image home. No-clobber so the user's
# own .bashrc/.profile edits survive restarts.
cp -an /home/skel/. /home/agent/ 2>/dev/null || true

# Bind-mounted homes are root-owned (Linux hosts); give the user write access.
chown agent:agent /home/agent 2>/dev/null || true
chown agent:agent /home/agent/.bashrc /home/agent/.profile \
    /home/agent/.bash_logout 2>/dev/null || true

# Keys come from a read-only host mount; copy to a native path so sshd's
# StrictModes check passes (OrbStack mac mounts report viewer-dependent
# ownership). Mode 644: sshd's pre-auth child opens it unprivileged.
install -m 644 -o root -g root /mnt/authorized_keys /run/authorized_keys

# Compose env does not reach SSH sessions (sshd builds a fresh session env and
# only forwards LANG/LC_*), so publish the daemon env for pam_env to import.
env | grep -vE '^(PATH|HOME|USER|LOGNAME|SHELL|HOSTNAME|PWD|OLDPWD|SHLVL|TERM|container|_)=' \
    > /etc/environment || true

exec "$@"
