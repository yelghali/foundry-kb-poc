#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd -- "$script_dir/.."

if [[ -n "${PYTHON:-}" ]]; then
    python_command="$PYTHON"
elif [[ -x .venv/bin/python ]]; then
    python_command=.venv/bin/python
elif [[ -x .venv/Scripts/python.exe ]]; then
    python_command=.venv/Scripts/python.exe
elif command -v python3 >/dev/null; then
    python_command=python3
elif command -v python >/dev/null; then
    python_command=python
else
    printf 'Python is required. Create a virtual environment and install requirements.txt first.\n' >&2
    exit 1
fi

# Share the Python probe engine so JSON-RPC parsing and exit codes stay identical.
exec "$python_command" scripts/test-foundry-iq.py "$@"
