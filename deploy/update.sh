#!/bin/sh
# Pull crockbot and restart the page when this folder is a git clone.
# config.yaml is gitignored, so a pull does not replace the answers from run me.py.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
cd "$ROOT"
if [ ! -d .git ]; then
  echo "This folder is not a git clone, so there is nothing to pull."
  echo "Clone the GitHub repo, then run: python \"run me.py\""
  exit 0
fi
git pull --ff-only
if [ -x .venv/bin/pip ]; then
  .venv/bin/pip install -r requirements.txt
fi
if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet crockbot; then
  systemctl restart crockbot || sudo -n systemctl restart crockbot
fi
