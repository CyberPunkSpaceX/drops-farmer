#!/usr/bin/env bash
# First run creates a venv and installs deps. After that it just mines.
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi
[ -f config.toml ] || cp config.example.toml config.toml
exec .venv/bin/python -m dropsfarmer "$@"
