#!/usr/bin/env bash
# Run only the bench harness tests, from any cwd; extra arguments go to pytest.
# Uses bench/.venv (bench/bootstrap.sh) when it exists, and refuses a broken
# one; with no bench/.venv it uses python, else python3. CI builds bench/.venv first,
# so the bench tests there run on the hashed bench lock.
set -euo pipefail
cd "$(dirname "$0")/.."
py=bench/.venv/bin/python
if [ -e bench/.venv ] || [ -L bench/.venv ]; then
    if [ ! -x "$py" ]; then
        printf '%s\n' "bench/.venv exists but $py is not runnable; rerun bench/bootstrap.sh" >&2
        exit 1
    fi
else
    # A checkout with no bench/.venv uses `python`; a stock Linux host may have only python3.
    py=python
    command -v "$py" >/dev/null 2>&1 || py=python3
fi
exec "$py" -m pytest bench/tests -q "$@"
