#!/usr/bin/env bash
# Start the Claude4Dive thinker (background Claude Code) on this machine. Options: ./run.sh --help
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"
exec python3 server.py "$@"
