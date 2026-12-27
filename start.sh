#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
if [ ! -f .venv/.installed ]; then
    echo "First run: installing requirements..."
    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    touch .venv/.installed
fi
exec .venv/bin/python chathands.py
