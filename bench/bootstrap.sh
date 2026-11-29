#!/usr/bin/env bash
# Create the hermetic/verifier Python environment for bench/ from the hashed
# lock in bench/constraints.txt (Python >= 3.12; pytest, pyyaml and pexpect). Each run
# builds a fresh venv in bench/.venv-new.XXXXXX (same filesystem, gitignored),
# installs the lock and import-checks it there, and only then swaps it into
# bench/.venv; a run that fails before the swap leaves bench/.venv untouched.
# Run its tools as bench/.venv/bin/python -m <tool>: the moved venv's console
# scripts (bin/pytest, bin/pip) keep the temp dir in their shebang.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
venv="$here/.venv"

python3 - <<'PY'
import sys
if sys.version_info < (3, 12):
    sys.exit(f"bench needs python3 >= 3.12, found {sys.version.split()[0]}")
PY

tmp="$(mktemp -d "$here/.venv-new.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT
python3 -m venv "$tmp/venv"
"$tmp/venv/bin/python" -m pip install --only-binary=:all: --require-hashes -r "$here/constraints.txt"
"$tmp/venv/bin/python" - <<'PY'
import sys, pytest, yaml, pexpect
print("bench python", sys.version.split()[0])
print("bench pytest", pytest.__version__)
print("bench pyyaml", yaml.__version__)
print("bench pexpect", pexpect.__version__)
PY

# Same-filesystem renames: the old venv moves aside, and is moved back if the swap fails.
if [ -e "$venv" ]; then mv "$venv" "$tmp/old"; fi
if ! mv "$tmp/venv" "$venv"; then
    if [ -e "$tmp/old" ]; then mv "$tmp/old" "$venv"; fi
    exit 1
fi
