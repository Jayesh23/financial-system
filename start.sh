#!/usr/bin/env bash
# Start Finance Tracer from the project directory
cd "$(dirname "$0")"
exec python3 start_app.py "$@"
