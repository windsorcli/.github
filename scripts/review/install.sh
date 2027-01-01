#!/usr/bin/env bash
# Installs the pinned Claude Code CLI for the next steps of the job.
# Required env: CLAUDE_VERSION, CLAUDE_SHA256, RUNNER_TEMP, GITHUB_PATH.
set -euo pipefail

archive="$RUNNER_TEMP/claude.tar.gz"
curl -fsSL --retry 3 -o "$archive" \
  "https://github.com/anthropics/claude-code/releases/download/$CLAUDE_VERSION/claude-linux-x64.tar.gz"
echo "$CLAUDE_SHA256  $archive" | sha256sum -c -
mkdir -p "$RUNNER_TEMP/claude-bin"
tar -xzf "$archive" -C "$RUNNER_TEMP/claude-bin" claude
echo "$RUNNER_TEMP/claude-bin" >> "$GITHUB_PATH"
