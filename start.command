#!/bin/bash
# Double-click on macOS to start the dashboard.
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "First run: setting up Python environment…"
  python3 -m venv .venv && ./.venv/bin/pip install -q -r requirements.txt
fi
./.venv/bin/python app.py serve
